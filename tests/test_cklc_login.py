"""CKLC Account 登录（OIDC + PKCE）离线自测：用假 IdP，不碰外网。

    ./.venv/Scripts/python.exe tests/test_cklc_login.py
"""
import asyncio
import base64
import hashlib
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ISSUER = "https://idp.example/connect"
REDIRECT = "https://ai.hanyangzhao.com/ai/auth/cklc/callback"
os.environ["CKLC_ISSUER"] = ISSUER
os.environ["CKLC_CLIENT_ID"] = "test-client"
os.environ["CKLC_CLIENT_SECRET"] = "test-secret"
os.environ["CKLC_REDIRECT_URI"] = REDIRECT
os.environ["CKLC_SESSION_SECRET"] = "unit-test-session-secret"
os.environ.setdefault("DATA_DIR", str(ROOT / "data"))
# 用临时库避免碰真实 data/
import tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="cklc-test-")

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx2 import ASGITransport, AsyncClient

from app import cklc_auth
from app.main import app

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}")
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {detail}")


# ── 假 IdP ────────────────────────────────────────────────────────────
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
JWK.update({"kid": "k1", "use": "sig", "alg": "RS256"})

tok_state = {"nonce": None, "code": "the-code", "token_requests": []}


def make_id_token(nonce=None, aud="test-client", iss=ISSUER, sub="u-123"):
    now = int(time.time())
    claims = {"iss": iss, "aud": aud, "sub": sub, "iat": now, "exp": now + 300,
              "nonce": nonce if nonce is not None else tok_state["nonce"],
              "name": "测试用户", "email": "x@example.com"}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def fake_http_json(url, data=None, headers=None, timeout=15.0):
    if url.endswith("/.well-known/openid-configuration"):
        return {"issuer": ISSUER,
                "authorization_endpoint": ISSUER + "/authorize",
                "token_endpoint": ISSUER + "/token",
                "jwks_uri": ISSUER + "/jwks",
                "userinfo_endpoint": ISSUER + "/userinfo"}
    if url.endswith("/jwks"):
        return {"keys": [JWK]}
    if url.endswith("/token"):
        tok_state["token_requests"].append((dict(data or {}), dict(headers or {})))
        assert (headers or {}).get("Authorization", "").startswith("Basic ")
        assert (data or {}).get("code") == tok_state["code"]
        return {"id_token": make_id_token(), "access_token": "at-123",
                "token_type": "Bearer", "expires_in": 300}
    if url.endswith("/userinfo"):
        assert (headers or {}).get("Authorization") == "Bearer at-123"
        return {"sub": "u-123", "name": "测试用户", "email": "x@example.com"}
    raise AssertionError("unexpected url " + url)


cklc_auth._http_json = fake_http_json
cklc_auth._cache.update({"discovery": None, "jwks": None})

BASE = "https://ai.hanyangzhao.com"


def new_client():
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE, follow_redirects=False)


async def main():
    # ── 1. 未配置 → 503 ──────────────────────────────────────────────────
    os.environ["CKLC_CLIENT_ID"] = ""
    async with new_client() as c:
        r = await c.get("/auth/cklc/login")
        check("未配置时 login 返回 503", r.status_code == 503, r.status_code)
    os.environ["CKLC_CLIENT_ID"] = "test-client"

    # ── 2. 登录跳转 + PKCE / state / nonce ──────────────────────────────
    async with new_client() as c:
        r = await c.get("/auth/cklc/login", params={"next": "/ai/"})
        check("login 302 到授权端点", r.status_code == 302 and r.headers["location"].startswith(ISSUER + "/authorize?"))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.headers["location"]).query, keep_blank_values=True)
        flat = {k: v[0] for k, v in q.items()}
        check("client_id / redirect_uri 正确", flat.get("client_id") == "test-client" and flat.get("redirect_uri") == REDIRECT)
        check("response_type=code 且 scope 含 openid", flat.get("response_type") == "code" and "openid" in flat.get("scope", "").split())
        check("PKCE S256 参数齐全", bool(flat.get("code_challenge")) and flat.get("code_challenge_method") == "S256")
        check("state / nonce 非空", bool(flat.get("state")) and bool(flat.get("nonce")))
        pending = cklc_auth._unsign(c.cookies.get("cklc_pending"), "unit-test-session-secret")
        check("pending cookie 可解出 verifier", bool(pending) and len(pending.get("verifier", "")) >= 43)
        want = base64.urlsafe_b64encode(hashlib.sha256(pending["verifier"].encode()).digest()).rstrip(b"=").decode()
        check("code_challenge = S256(verifier)", want == flat.get("code_challenge"))
        check("next 保留为 /ai/", pending.get("next") == "/ai/")

        # ── 3. state 不对 → 400，不发 token ─────────────────────────────
        tok_state["nonce"] = flat["nonce"]
        before = len(tok_state["token_requests"])
        r2 = await c.get("/auth/cklc/callback", params={"code": "the-code", "state": "wrong-state"})
        check("state 不匹配 → 400", r2.status_code == 400, r2.status_code)
        check("state 不匹配时不请求 token", len(tok_state["token_requests"]) == before)

        # ── 4. 回调成功 ────────────────────────────────────────────────
        r3 = await c.get("/auth/cklc/callback", params={"code": "the-code", "state": flat["state"]})
        check("callback 302 回到 next=/ai/", r3.status_code == 302 and r3.headers["location"] == "/ai/", (r3.status_code, r3.headers.get("location")))
        tr = tok_state["token_requests"][-1]
        check("token 请求带 code + redirect_uri + code_verifier", tr[0].get("grant_type") == "authorization_code"
              and tr[0].get("code") == "the-code" and tr[0].get("redirect_uri") == REDIRECT
              and len(tr[0].get("code_verifier", "")) >= 43)
        sess = cklc_auth._unsign(c.cookies.get("cklc_session"), "unit-test-session-secret")
        check("会话 cookie 已签发（sub/name/email）", bool(sess) and sess.get("sub") == "u-123"
              and sess.get("name") == "测试用户" and sess.get("email") == "x@example.com")
        check("pending cookie 已清掉", not c.cookies.get("cklc_pending"))

        # ── 5. /api/me 认出 CKLC 用户 ─────────────────────────────────
        me = (await c.get("/api/me")).json()
        check("/api/me 显示 cklc 来源", me.get("source") == "cklc" and me.get("name") == "测试用户"
              and me.get("cklc_enabled") is True, me)
        check("/api/me 不泄露超出范围的字段", "token" not in json.dumps(me).lower(), me)

        # ── 6. 退出 ─────────────────────────────────────────────────────
        r4 = await c.get("/auth/logout", params={"next": "/ai/"})
        check("logout 302 回 next", r4.status_code == 302 and r4.headers["location"] == "/ai/")
        me2 = (await c.get("/api/me")).json()
        check("logout 后回到非 cklc 身份", me2.get("source") != "cklc", me2)

    # ── 7. 拒绝授权（access_denied）────────────────────────────────────
    async with new_client() as c:
        r = await c.get("/auth/cklc/login")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.headers["location"]).query)
        st = q["state"][0]
        r2 = await c.get("/auth/cklc/callback", params={"state": st, "error": "access_denied"})
        check("access_denied → 跳回并带 login=denied", r2.status_code == 302 and "login=denied" in r2.headers["location"])
        check("access_denied 不签发会话", not c.cookies.get("cklc_session"))

    # ── 8. nonce 不对 → 400 ───────────────────────────────────────────
    async with new_client() as c:
        r = await c.get("/auth/cklc/login")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.headers["location"]).query)
        tok_state["nonce"] = "some-other-nonce"
        r2 = await c.get("/auth/cklc/callback", params={"code": "the-code", "state": q["state"][0]})
        check("nonce 不匹配 → 400", r2.status_code == 400, r2.status_code)
        check("nonce 不匹配不签发会话", not c.cookies.get("cklc_session"))
        tok_state["nonce"] = q["nonce"][0]

    # ── 9. 没 pending cookie 直接打回调 → 400 ──────────────────────────
    async with new_client() as c:
        r = await c.get("/auth/cklc/callback", params={"code": "the-code", "state": "x"})
        check("无 pending cookie 的回调 → 400", r.status_code == 400)

    # ── 10. 篡改签名 / 过期 / 开放重定向 ───────────────────────────────
    check("篡改的会话 cookie 无效", cklc_auth._unsign("xxx.yyy", "s") is None)
    past = cklc_auth._sign({"sub": "u", "exp": int(time.time()) - 10}, "s")
    check("过期的会话 cookie 无效", cklc_auth._unsign(past, "s") is None)
    check("next 不允许外站", cklc_auth._safe_next("https://evil.example/") == "/"
          and cklc_auth._safe_next("//evil.example") == "/" and cklc_auth._safe_next("/ai/") == "/ai/")

    # ── 11. ID Token 校验（错 aud / 错 iss / 错签名）──────────────────
    good_nonce = "n1"
    good = make_id_token(nonce=good_nonce)
    cfg = {"issuer": ISSUER, "client_id": "test-client", "client_secret": "test-secret"}
    claims = cklc_auth.verify_id_token(good, cfg, good_nonce, ISSUER + "/jwks")
    check("合法 ID Token 通过校验", claims.get("sub") == "u-123")
    for label, tok in (("错 aud", make_id_token(nonce=good_nonce, aud="other")),
                       ("错 iss", make_id_token(nonce=good_nonce, iss="https://evil.example/connect")),
                       ("错 nonce", make_id_token(nonce="other"))):
        try:
            cklc_auth.verify_id_token(tok, cfg, good_nonce, ISSUER + "/jwks")
            ok = False
        except Exception:
            ok = True
        check(f"{label} 的 ID Token 被拒", ok)



asyncio.run(main())
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
