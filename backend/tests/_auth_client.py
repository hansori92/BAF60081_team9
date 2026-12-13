"""테스트용 TestClient: POST /users 응답의 본인 확인 열쇠를 기억했다가,
그 사람으로 보내는 요청(본문의 user_id·host_id, 주소의 /users/{id}·/participants/{id})에 자동으로 붙인다.

예전 테스트가 열쇠를 일일이 챙기지 않아도 그대로 돌게 하려는 것. 열쇠를 일부러 빼거나 바꾸는 검사는
headers={"X-User-Token": ...}를 직접 넘기면 그 값을 그대로 쓴다.
"""

import re

from fastapi.testclient import TestClient

from app.auth import TOKEN_HEADER

_PATH_USER = re.compile(r"/(?:users|participants)/(\d+)(?:$|[/?])")


class AuthTestClient(TestClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tokens: dict[int, str] = {}

    def _who(self, url: str, body) -> int | None:
        if isinstance(body, dict):
            for key in ("user_id", "host_id"):
                if isinstance(body.get(key), int):
                    return body[key]
        m = _PATH_USER.search(str(url))
        return int(m.group(1)) if m else None

    def request(self, method, url, *args, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        if TOKEN_HEADER not in headers:
            who = self._who(url, kwargs.get("json"))
            if who in self.tokens:
                headers[TOKEN_HEADER] = self.tokens[who]
        res = super().request(method, url, *args, headers=headers or None, **kwargs)
        if str(method).upper() == "POST" and str(url).rstrip("/").endswith("/users") and res.status_code == 201:
            data = res.json()
            if data.get("token"):
                self.tokens[data["user_id"]] = data["token"]
        return res
