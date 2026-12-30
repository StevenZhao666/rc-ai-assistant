"""CKLC Account 登录（OIDC 授权码 + PKCE S256）。

接入指南：https://account-staging.cklc-n8r3a7.cfd/connect →「接入指南」

流程：
  1. /auth/cklc/login     生成 state / nonce / PKCE，跳去 CKLC 授权页
  2. /auth/cklc/callback  核对 state；90 秒内用 code + client_secret 换令牌
  3. 验 ID Token（RS256 签名、iss、aud、exp、nonce），再用 userinfo 核对 sub
  4. 以 iss + sub 认人，签发本站自己的会话 cookie（HMAC 签名，不落库）
  5. /auth/logout         清掉会话 cookie

环境变量（.env）：
  CKLC_CLIENT_ID       留空 = 登录关闭（路由 503，页面上不出现按钮）
  CKLC_CLIENT_SECRET
  CKLC_REDIRECT_URI    必须与登记的回调地址完全一致
  CKLC_ISSUER          默认 https://account-staging.cklc-n8r3a7.cfd/connect
  CKLC_SCOPES          默认 "openid profile email"
  CKLC_SESSION_HOURS   登录态有效小时数，默认 12
  CKLC_SESSION_SECRET  会话签名密钥；留空则每次启动随机（重启后要重新登录）

安全约定：不记录授权码 / 令牌；不按邮箱合并账号；不授予任何管理权限。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import jwt
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

router = APIRouter()

SESSION_COOKIE = "cklc_session"
PENDING_COOKIE = "cklc_pending"
DEFAULT_ISSUER = "https://account-staging.cklc-n8r3a7.cfd/connect"
_SESSION_SECRET_FALLBACK = secrets.token_urlsafe(48)   # 没配密钥时用，代价是重启掉登录
_lock = threading.Lock()
_cache: dict = {"discovery": None, "discovery_ts": 0.0, "jwks": None, "jwks_ts": 0.0}


# ── 配置（每次现读环境变量，方便测试改 env）──────────────────────────
def _cfg() -> dict:
    issuer = (os.environ.get("CKLC_ISSUER") or DEFAULT_ISSUER).rstrip("/")
    hours = 12
    try:
        hours = max(1, int(os.environ.get("CKLC_SESSION_HOURS") or "12"))
    except ValueError:
        pass
    return {
        "issuer": issuer,
        "client_id": (os.environ.get("CKLC_CLIENT_ID") or "").strip(),
        "client_secret": (os.environ.get("CKLC_CLIENT_SECRET") or "").strip(),
        "redirect_uri": (os.environ.get("CKLC_REDIRECT_URI") or "").strip(),
        "scopes": (os.environ.get("CKLC_SCOPES") or "openid profile email").strip(),
        "hours": hours,
        "secret": os.environ.get("CKLC_SESSION_SECRET") or _SESSION_SECRET_FALLBACK,
    }


def enabled() -> bool:
    c = _cfg()
    return bool(c["client_id"] and c["client_secret"] and c["redirect_uri"])


# ── 小工具 ────────────────────────────────────────────────────────────
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: dict, secret: str) -> str:
    body = _b64e(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    sig = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + _b64e(sig)


def _unsign(token: str | None, secret: str) -> dict | None:
    """验签并检查 exp；不合法一律返回 None。"""
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    want = _b64e(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return None
    try:
        data = json.loads(_b64d(body))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def _safe_next(raw: str | None) -> str:
    """只允许站内相对路径，防止开放重定向。"""
    s = (raw or "").strip()
    if not s.startswith("/") or s.startswith("//") or "\\" in s:
        return "/"
    if any(ch in s for ch in "\r\n"):
        return "/"
    return s


def _secure_cookie(request: Request) -> bool:
    host = (request.headers.get("host") or "").split(":")[0].lower()
    return not (host in ("localhost", "127.0.0.1") or host.startswith("127."))


def _set_cookie(resp, request: Request, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(name, value, max_age=max_age, path="/", httponly=True,
                    samesite="lax", secure=_secure_cookie(request))


def _clear_cookie(resp, request: Request, name: str) -> None:
    resp.delete_cookie(name, path="/", httponly=True, samesite="lax",
                       secure=_secure_cookie(request))


def _http_json(url: str, data: dict | None = None, headers: dict | None = None,
               timeout: float = 15.0) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ── OIDC 端点 / 密钥 ──────────────────────────────────────────────────
def _discovery(issuer: str) -> dict:
    now = time.time()
    with _lock:
        if _cache["discovery"] and _cache["discovery"]["issuer"] == issuer and now - _cache["discovery_ts"] < 3600:
            return _cache["discovery"]
    doc = {
        "issuer": issuer,
        "authorization_endpoint": issuer + "/authorize",
        "token_endpoint": issuer + "/token",
        "jwks_uri": issuer + "/jwks",
        "userinfo_endpoint": issuer + "/userinfo",
    }
    try:
        got = _http_json(issuer + "/.well-known/openid-configuration", timeout=8)
        if got.get("issuer") == issuer and got.get("authorization_endpoint") and got.get("token_endpoint"):
            doc.update({k: got[k] for k in doc if got.get(k)})
    except Exception:
        pass     # 拿不到发现文档就用上面按 issuer 拼出来的默认路径
    with _lock:
        _cache["discovery"], _cache["discovery_ts"] = doc, now
    return doc


def _jwks(jwks_uri: str) -> dict:
    now = time.time()
    with _lock:
        cached = _cache["jwks"]
        if cached and cached.get("uri") == jwks_uri and now - _cache["jwks_ts"] < 3600:
            return cached
    got = _http_json(jwks_uri, timeout=10)
    keyed = {k.get("kid"): k for k in (got.get("keys") or []) if isinstance(k, dict)}
    out = {"uri": jwks_uri, "keys": keyed}
    with _lock:
        _cache["jwks"], _cache["jwks_ts"] = out, now
    return out


def verify_id_token(id_token: str, cfg: dict, nonce: str, jwks_uri: str) -> dict:
    """校验 ID Token 的签名与声明，返回 claims；任何一步不对都抛异常。"""
    header = jwt.get_unverified_header(id_token)
    if header.get("alg") != "RS256":
        raise ValueError("unexpected alg")
    keys = _jwks(jwks_uri)["keys"]
    kid = header.get("kid")
    jwk = keys.get(kid) if kid else (next(iter(keys.values())) if len(keys) == 1 else None)
    if not jwk:
        raise ValueError("signing key not found")
    key = jwt.PyJWK(jwk).key
    claims = jwt.decode(
        id_token, key=key, algorithms=["RS256"],
        audience=cfg["client_id"], issuer=cfg["issuer"],
        options={"require": ["exp", "iat", "iss", "aud", "sub"]},
    )
    got_nonce = claims.get("nonce") or ""
    if not nonce or not hmac.compare_digest(str(got_nonce), nonce):
        raise ValueError("nonce mismatch")
    return claims


# ── 会话 ──────────────────────────────────────────────────────────────
def read_session(request: Request) -> dict | None:
    """从 cookie 读出已登录用户 {sub, iss, name, email}；无效返回 None。"""
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        return None
    data = _unsign(raw, _cfg()["secret"])
    if not data or not data.get("sub"):
        return None
    return data


# ── 路由 ──────────────────────────────────────────────────────────────
def _error_page(msg: str, status: int = 400) -> HTMLResponse:
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>CKLC 登入</title></head>"
        "<body style='font-family:system-ui,sans-serif;max-width:520px;margin:60px auto;padding:0 20px;line-height:1.7'>"
        f"<h2>无法完成登入</h2><p>{msg}</p>"
        "<p><a href='../'>回到书院助手首页</a></p></body></html>"
    )
    return HTMLResponse(html, status_code=status)


@router.get("/auth/cklc/login")
def cklc_login(request: Request, next: str = "/"):
    cfg = _cfg()
    if not enabled():
        return _error_page("本网站尚未启用 CKLC Account 登录。", 503)
    doc = _discovery(cfg["issuer"])
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = _b64e(hashlib.sha256(verifier.encode()).digest())
    pending = {"state": state, "nonce": nonce, "verifier": verifier,
               "next": _safe_next(next), "exp": int(time.time()) + 600}
    q = urllib.parse.urlencode({
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "response_type": "code",
        "scope": cfg["scopes"],
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    resp = RedirectResponse(doc["authorization_endpoint"] + "?" + q, status_code=302)
    _set_cookie(resp, request, PENDING_COOKIE, _sign(pending, cfg["secret"]), 600)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/auth/cklc/callback")
def cklc_callback(request: Request, code: str = "", state: str = "",
                  error: str = "", error_description: str = ""):
    cfg = _cfg()
    if not enabled():
        return _error_page("本网站尚未启用 CKLC Account 登录。", 503)
    pending = _unsign(request.cookies.get(PENDING_COOKIE), cfg["secret"])
    if not pending or not state or not hmac.compare_digest(str(pending.get("state") or ""), state):
        return _error_page("登录请求已过期或无效（state 不匹配），请重新登录。", 400)
    back = _safe_next(pending.get("next"))
    if error or not code:
        # 用户点了拒绝授权（access_denied）或没带 code：直接结束，不建会话
        sep = "&" if "?" in back else "?"
        out = RedirectResponse(back + sep + "login=denied", status_code=302)
        _clear_cookie(out, request, PENDING_COOKIE)
        out.headers["Cache-Control"] = "no-store"
        return out
    doc = _discovery(cfg["issuer"])
    # 1) 换令牌：HTTP Basic 验证客户端；要在授权码发出后 90 秒内完成
    basic = base64.b64encode(f'{cfg["client_id"]}:{cfg["client_secret"]}'.encode()).decode()
    try:
        tok = _http_json(
            doc["token_endpoint"],
            data={"grant_type": "authorization_code", "code": code,
                  "redirect_uri": cfg["redirect_uri"], "code_verifier": pending["verifier"]},
            headers={"Authorization": "Basic " + basic,
                     "Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"},
            timeout=20,
        )
    except Exception:
        return _error_page("登录失败：换取令牌没有成功，请稍后重试。", 502)
    id_token = tok.get("id_token") or ""
    if not id_token:
        return _error_page("登录失败：平台没有返回身份凭证。", 502)
    # 2) 验 ID Token
    try:
        claims = verify_id_token(id_token, cfg, str(pending.get("nonce") or ""), doc["jwks_uri"])
    except Exception:
        return _error_page("登录凭证校验失败，请重新登录。", 400)
    # 3) 用 userinfo 核对 sub，顺便拿姓名/邮箱
    info: dict = {}
    access_token = tok.get("access_token") or ""
    if access_token:
        try:
            info = _http_json(doc["userinfo_endpoint"],
                              headers={"Authorization": "Bearer " + access_token,
                                       "Accept": "application/json"}, timeout=15)
        except Exception:
            return _error_page("登录失败：读取会员资料没有成功，请重试。", 502)
        if info.get("sub") and info.get("sub") != claims.get("sub"):
            return _error_page("登录凭证不一致，请重新登录。", 400)
    now = int(time.time())
    sess = {
        "iss": claims["iss"], "sub": claims["sub"],
        "name": str(info.get("name") or claims.get("name") or "")[:80],
        "email": str(info.get("email") or claims.get("email") or "")[:120],
        "iat": now, "exp": now + cfg["hours"] * 3600,
    }
    out = RedirectResponse(back, status_code=302)
    _set_cookie(out, request, SESSION_COOKIE, _sign(sess, cfg["secret"]), cfg["hours"] * 3600)
    _clear_cookie(out, request, PENDING_COOKIE)
    out.headers["Cache-Control"] = "no-store"
    return out


@router.get("/auth/logout")
def cklc_logout(request: Request, next: str = "/"):
    out = RedirectResponse(_safe_next(next), status_code=302)
    _clear_cookie(out, request, SESSION_COOKIE)
    out.headers["Cache-Control"] = "no-store"
    return out
