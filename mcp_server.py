"""MCP 服务器：把书院资料库的四个只读接口包成 MCP 工具。

    python mcp_server.py                 # stdio（给 Claude Desktop / Cursor 用）
    RC_AI_BASE=http://159.75.225.125/ai python mcp_server.py

工具：
- search_kb(query, type?, limit)   搜问答与资料库
- get_item(id, type)               取一条（qa 或 work/link/doc）
- get_clause(anchor, version?)     取规章条款原文
- list_updates(since?)             最近改了什么

只读。服务端地址用环境变量 RC_AI_BASE，默认本机 8001。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver import MCPServer

BASE = os.environ.get("RC_AI_BASE", "http://127.0.0.1:8001").rstrip("/")
# 给外部看/报错里显示的地址用公网前缀，别把内网 127.0.0.1 漏给学生和老师
PUBLIC = os.environ.get("MCP_PUBLIC_BASE", "").rstrip("/")
mcp = MCPServer("cklc")


def _public(url: str) -> str:
    return url.replace(BASE, PUBLIC) if PUBLIC else url


# 内部服务调自己的 API，不该占反扒令牌桶（不设就照常受限）
SCRAPE_TOKEN = os.environ.get("SCRAPE_BYPASS", "")


def _open(url: str):
    req = urllib.request.Request(url)
    if SCRAPE_TOKEN:
        req.add_header("x-scrape-token", SCRAPE_TOKEN)
    return urllib.request.urlopen(req, timeout=30)


def _get(path: str) -> dict:
    url = BASE + path
    try:
        with _open(url) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:        # 404/422：转成接口自己的中文提示
        detail = ""
        try:
            detail = json.loads(e.read()).get("detail", "")
        except Exception:                      # noqa: BLE001
            pass
        return {"error": f"{e.code} {detail or e.reason}".strip(), "url": _public(url)}
    except Exception as e:                     # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}", "url": _public(url)}


@mcp.tool(description="搜索书院资料：问答条目与院生作品/网站资源。返回带 type 的结果列表。")
def search_kb(query: str, kind: str = "", limit: int = 8) -> dict:
    q = urllib.parse.quote(query or "")
    d = _get(f"/api/search?q={q}&limit={max(1, min(limit, 20))}")
    if "items" not in d:
        return d
    items = d["items"]
    if kind:
        items = [x for x in items if x.get("type") == kind]
    return {"query": query, "count": len(items), "items": items}


@mcp.tool(description="按编号取一条内容。type=qa 取问答条目；type=work/link/doc 取资料库条目。")
def get_item(item_id: int, type: str = "qa") -> dict:
    if type == "qa":
        return _get(f"/api/qa/{int(item_id)}")
    return _get(f"/api/library/{int(item_id)}")


@mcp.tool(description="按关键词搜规章条款原文（全文检索，返回条款号与原文）。")
def search_clauses(query: str, limit: int = 5) -> dict:
    q = urllib.parse.quote(query or "")
    return _get(f"/api/clauses?q={q}&limit={max(1, min(limit, 20))}")


@mcp.tool(description="按条款号取规章原文，例如 anchor=3.2。可带 version=AY2026-2027。")
def get_clause(anchor: str, version: str = "") -> dict:
    q = urllib.parse.quote(anchor)
    v = urllib.parse.quote(version)
    return _get(f"/api/clause?anchor={q}&version={v}")


@mcp.tool(description="自某日起新增或更新的内容（问答 + 资料库），日期格式 2026-11-01。")
def list_updates(since: str = "") -> dict:
    q = urllib.parse.quote(since)
    return _get(f"/api/updates?since={q}")


if __name__ == "__main__":
    mcp.run("stdio")
