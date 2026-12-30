# Changelog

## v0.2.2 — 2026-12-30

CKLC Account 登录接入（OIDC 授权码 + PKCE）+ 站点 HTTPS 域名 `ai.hanyangzhao.com`。

### 变更

- 新增 `app/cklc_auth.py`：`/auth/cklc/login` → 302 到 CKLC 授权页（state / nonce / PKCE S256）；
  `/auth/cklc/callback` 核对 state、换令牌、验 RS256 ID Token（iss/aud/exp/nonce）、
  userinfo 核对 sub，签发本站 HMAC 签名会话 cookie（`cklc_session`，默认 12 小时）；`/auth/logout` 退出。
- `app/auth.py`：`get_current_user` 优先认 CKLC 会话（`source="cklc"`，按 iss+sub 认人），
  其次仍认开发用 `X-Student-Id`；`User` 增加 `sub` / `email` 字段。
- `app/main.py`：挂载 `cklc_auth.router`；`/api/me` 多回 `cklc_enabled`（及 cklc 用户的 sub/email）；
  额度主键增加 `sub:<sub>`（CKLC 用户按账号计额度）。
- `app/static/index.html`：启用登录时顶栏出现「使用 CKLC Account 登录」；登录后显示「姓名 · 登出」。
  未配置 `CKLC_CLIENT_ID` 时界面与行为完全不变（按钮隐藏、登录路由 503）。
- `tests/test_cklc_login.py`：31 条离线测试（假 IdP）+ `PyJWT`/`cryptography` 进 requirements。
- 环境变量见 `.env.example` 的 CKLC 段；**审批通过拿到 Client ID/Secret 后**在服务器 `.env` 填 `CKLC_CLIENT_ID` / `CKLC_CLIENT_SECRET` 才会启用。

### 验证

- `tests/test_cklc_login.py` 31 passed, 0 failed（本地假 IdP）
- `scripts/selftest.py` 12/12；`tests/test_versions.py` 12 pass
- 线上：`https://ai.hanyangzhao.com/ai/api/me` → `cklc_enabled:false`；`/ai/auth/cklc/login` → 503；`/ai/api/library` 200

## v0.2.1 — 2026-11-29

条款检索简繁互通 + MCP 报错不再泄露内网地址。

### 变更

- `app/db.py` `_bigrams()` 改为先过 `_norm()`（OpenCC t2s）再切二元组；索引端与查询端同源，简体提问可命中繁体条款
  - 实测（本地 368 条）：`访客` 与 `訪客` 均为 3 条；`洗衣房开放时间` 与 `洗衣房開放時間` 均为 3 条
  - **部署后必须 `rebuild_chunk_fts()`**，否则旧繁体索引对不上新简体查询
- `mcp_server.py` / `mcp_files_server.py`：`_get()` 区分 `HTTPError`，404 返回接口自己的中文 `detail`；报错与 `url` 字段统一换成 `MCP_PUBLIC_BASE`（不再出现 `127.0.0.1:8091`）
- 内部调用放行反扒令牌桶：`.env` 加 `SCRAPE_BYPASS`，MCP 服务的请求带 `x-scrape-token`，不再共用 `127.0.0.1` 那一个桶
  - 实测：不带 token 连打 `/api/search` 30 次 → 24 次 429；带 token → 0 次
- `tests/test_mcp_files.py`：跑完归档自造的 fixture（原来会留一条 published 测试条目在线上）

### 验证

- `/api/clauses?q=访客` 与 `q=訪客` 均 5 条；MCP `search_clauses("访客")` 同样 5 条
- MCP `get_file(999999)` 返回「404 没有这个文件」，URL 为公网地址
- `scripts/selftest.py` 12/12；`tests/test_fts.py` 7/7；`tests/test_mcp.py` 9/9；`tests/test_mcp_files.py` 6/6

## v0.2.0 — 2026-11-24

学生端界面改版（方案 D「玻璃暖光」）。仅动 `app/static/index.html`，回答链路、检索、限流、审批后台均未改。

### 变更

- 底色改暖白 `#FAF8F5` + 单层酒红径向渐变（5%）；移除网格纹理与双渐变（影响正文可读性）
- 顶栏两行：头像 + 标题 + 语言切换 / 学号 + 状态；毛玻璃只用于顶栏与底栏
- 消息气泡改**实底**：AI 白卡 `#FFFFFF` + `#E7E0DA` 边框；用户 `#E9D6DD` + `#BE8B9D` 边框（原半透明酒红 11%，对比仅 1.2:1）
- 依据卡改实底 + 12px 圆角；展开后文案由「點開看原文」切为「收起原文」（i18n 新增 `citeHintOpen`，三语）
- 顶栏不再重复「AI 生成 · 僅供參考」：`#badge2` 保留元素、改 `display:none`（JS 有 `textContent` 写入，删 DOM 会抛错）
- 字号下限：正文 16 / 界面 15.5 / 辅助 12 / 元信息 10.5；触控目标 ≥40px；补 `:focus-visible`
- `#log` 底部留白改为 `196px + env(safe-area-inset-bottom)`

### 验证

- 16 个 JS 依赖的 id 全部保留
- 420 / 360 宽无横向溢出，标题不截断
- 真实问答、引用展开、反馈按钮、语言切换、学号弹窗均正常
- `scripts/selftest.py` 12/12；`tests/test_review.py` 13/13；`tests/regress_personas.py` 15/16
  - 未过一条：wifi 名称/密码题，模型用自身知识作答（`mode=llm`）而非按预期走 `fallback_gap`。可复现 2/2，与本次改动无关（`git diff` 仅 `index.html`，回答链路不读该文件），属知识库缺 wifi 条目。
