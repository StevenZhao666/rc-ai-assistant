"""身份认证：CKLC Account 会话优先，其次本地开发用的 X-Student-Id 请求头。

业务代码只认 User（学号 / 姓名 / 来源），不关心这张票是 cookie 还是 header。

- 线上：浏览器带着 CKLC 登录后的会话 cookie（见 app/cklc_auth.py）
- 本地 / 测试：请求头 X-Student-Id 直接给学号（不要密码，随意伪造，只适合开发）
"""
from dataclasses import dataclass

from fastapi import Header, Request

from . import cklc_auth


@dataclass
class User:
    student_id: str
    name: str = ""
    college: str = "CKLC"
    source: str = "mock"
    sub: str = ""          # CKLC Account 的 sub（与 iss 一起标识用户）
    email: str = ""


def get_current_user(request: Request, x_student_id: str | None = Header(default=None)) -> User:
    """CKLC 会话优先；没有就看 X-Student-Id；都没有给默认占位账号。"""
    sess = cklc_auth.read_session(request)
    if sess:
        return User(student_id="", name=sess.get("name") or "",
                    source="cklc", sub=str(sess.get("sub") or ""),
                    email=sess.get("email") or "")
    return User(student_id=x_student_id or "UC000000", name="本地测试用户", source="mock")
