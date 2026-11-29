"""MCP：cklc-files —— 查书院资料库里的文件（只读）。

    python mcp_files_server.py
    RC_AI_BASE=http://159.75.225.125/ai python mcp_files_server.py

工具：
- search_files(query, kind?)   按关键词找文件
- get_file(file_id)            取一个文件的详情与下载地址
- list_files(kind?, limit)     最近上架的文件

只返回已上架（published）条目里的文件。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver import MCPServer

BASE = os.environ.get("RC_AI_BASE", "http://127.0.0.1:8001").rstrip("/")
# 给用户看的下载地址要用公网前缀；调接口仍走 BASE
PUBLIC = os.environ.get("MCP_PUBLIC_BASE", BASE).rstrip("/")
mcp = MCPServer("cklc-files")


def _public(url: str) -> str:
    return url.replace(BASE, PUBLIC) if PUBLIC and PUBLIC != BASE else url


# 内部服务调自己的 API，不该占反扒令牌桶（不设就照常受限）
SCRAPE_TOKEN = os.environ.get("SCRAPE_BYPASS", "")


def _open(url: str):
    req = urllib.request.Request(url)
    if SCRAPE_TOKEN:
        req.add_header("x-scrape-token", SCRAPE_TOKEN)
    return urllib.request.urlopen(req, timeout=30)


def _get(path: str) -> dict:
    try:
        with _open(BASE + path) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:        # 404/422：转成接口自己的中文提示
        detail = ""
        try:
            detail = json.loads(e.read()).get("detail", "")
        except Exception:                      # noqa: BLE001
            pass
        return {"error": f"{e.code} {detail or e.reason}".strip(), "url": _public(BASE + path)}
    except Exception as e:                      # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}", "url": _public(BASE + path)}


@mcp.tool(description="按关键词搜书院资料库里的文件（文件名、所属条目标题或说明）。")
def search_files(query: str, kind: str = "", limit: int = 10) -> dict:
    q = urllib.parse.quote(query or "")
    k = urllib.parse.quote(kind or "")
    d = _get(f"/api/files?q={q}&kind={k}&limit={max(1, min(limit, 50))}")
    if "items" in d:
        for it in d["items"]:
            it["url"] = PUBLIC + it["url"]
    return d


@mcp.tool(description="按编号取一个文件：文件名、大小、所属条目、下载地址。")
def get_file(file_id: int) -> dict:
    d = _get(f"/api/files/{int(file_id)}")
    if "item" in d:
        d["item"]["url"] = PUBLIC + d["item"]["url"]
    return d


@mcp.tool(description="列出最近上架的文件，可按 kind=work|link|doc 过滤。")
def list_files(kind: str = "", limit: int = 20) -> dict:
    return search_files("", kind=kind, limit=limit)


if __name__ == "__main__":
    mcp.run("stdio")
