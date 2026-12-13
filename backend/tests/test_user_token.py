"""본인 확인 열쇠(토큰)와 모임장 내보내기 테스트.

실행: cd backend && python -m unittest discover tests -v
"""

import os
import unittest
import uuid

os.environ["USE_MEMORY"] = "1"

from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.auth import TOKEN_HEADER, hash_token  # noqa: E402
from app.database import SessionLocal, ensure_schema  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from _auth_client import AuthTestClient  # noqa: E402


def nick(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:6]}"


class _TokenBase(unittest.TestCase):
    """공통 도구: 이용자·모임 만들기, 열쇠를 자동으로 붙이지 않고 보내기."""

    @classmethod
    def setUpClass(cls):
        cls.client_cm = AuthTestClient(app)
        cls.client = cls.client_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_cm.__exit__(None, None, None)

    def user(self, prefix="사람"):
        res = self.client.post("/users", json={"nickname": nick(prefix)})
        self.assertEqual(res.status_code, 201)
        return res.json()

    def meetup(self, host):
        act = self.client.post("/activities", json={"activity_type": "러닝", "title": "토큰 시험 러닝", "region": "유성구"}).json()
        res = self.client.post(
            "/meetups",
            json={"activity_id": act["activity_id"], "host_id": host["user_id"], "name": "토큰 시험 모임", "capacity": 6},
        )
        self.assertEqual(res.status_code, 201)
        return res.json()

    def raw(self, method, url, token=None, **kwargs):
        """열쇠를 자동으로 붙이지 않고 보낸다 (token을 준 경우 그 값만)."""
        return self.client.request(method, url, headers={TOKEN_HEADER: token or ""}, **kwargs)


class UserTokenTests(_TokenBase):
    def test_token_only_on_join_and_stored_as_hash(self):
        u = self.user()
        self.assertTrue(u["token"])
        self.assertNotIn("token", self.client.get(f"/users/{u['user_id']}").json())
        listed = [x for x in self.client.get("/users").json() if x["user_id"] == u["user_id"]][0]
        self.assertNotIn("token", listed)
        self.assertNotIn("token_hash", listed)
        with SessionLocal() as db:
            stored = db.get(User, u["user_id"]).token_hash
        self.assertEqual(stored, hash_token(u["token"]))
        self.assertNotEqual(stored, u["token"])

    def test_message_needs_own_token(self):
        host = self.user("모임장")
        m = self.meetup(host)
        url = f"/meetups/{m['meetup_id']}/messages"
        body = {"user_id": host["user_id"], "body": "안녕하세요"}
        self.assertEqual(self.raw("POST", url, json=body).status_code, 401)
        other = self.user("남")
        self.assertEqual(self.raw("POST", url, token=other["token"], json=body).status_code, 401)
        self.assertEqual(self.raw("POST", url, token=host["token"], json=body).status_code, 201)

    def test_join_and_leave_need_own_token(self):
        host = self.user("모임장")
        m = self.meetup(host)
        guest = self.user("손님")
        join = f"/meetups/{m['meetup_id']}/participants"
        self.assertEqual(self.raw("POST", join, token=host["token"], json={"user_id": guest["user_id"]}).status_code, 401)
        self.assertEqual(self.raw("POST", join, token=guest["token"], json={"user_id": guest["user_id"]}).status_code, 201)
        stranger = self.user("남")
        leave = f"/meetups/{m['meetup_id']}/participants/{guest['user_id']}"
        self.assertEqual(self.raw("DELETE", leave, token=stranger["token"]).status_code, 401)
        self.assertEqual(self.raw("DELETE", leave).status_code, 401)
        res = self.raw("DELETE", leave, token=guest["token"])
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["kicked"])
        # 스스로 나간 사람은 다시 들어올 수 있다
        self.assertEqual(self.raw("POST", join, token=guest["token"], json={"user_id": guest["user_id"]}).status_code, 201)

    def test_host_can_kick_and_kicked_cannot_return(self):
        host = self.user("모임장")
        m = self.meetup(host)
        mid = m["meetup_id"]
        bad = self.user("말썽")
        self.client.post(f"/meetups/{mid}/participants", json={"user_id": bad["user_id"]})
        res = self.raw("DELETE", f"/meetups/{mid}/participants/{bad['user_id']}", token=host["token"])
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["kicked"])
        ids = [p["user_id"] for p in self.client.get(f"/meetups/{mid}/participants").json()]
        self.assertNotIn(bad["user_id"], ids)
        again = self.client.post(f"/meetups/{mid}/participants", json={"user_id": bad["user_id"]})
        self.assertEqual(again.status_code, 403)
        msg = self.client.post(f"/meetups/{mid}/messages", json={"user_id": bad["user_id"], "body": "다시 왔어요"})
        self.assertEqual(msg.status_code, 403)

    def test_member_cannot_kick_and_host_cannot_leave(self):
        host = self.user("모임장")
        m = self.meetup(host)
        mid = m["meetup_id"]
        a, b = self.user("가"), self.user("나")
        for u in (a, b):
            self.client.post(f"/meetups/{mid}/participants", json={"user_id": u["user_id"]})
        # 참여자 a가 자기 열쇠로 b를 내보내려 하면 본인 확인 실패
        self.assertEqual(self.raw("DELETE", f"/meetups/{mid}/participants/{b['user_id']}", token=a["token"]).status_code, 401)
        # 모임장 자신은 나갈 수 없다
        self.assertEqual(self.raw("DELETE", f"/meetups/{mid}/participants/{host['user_id']}", token=host["token"]).status_code, 400)

    def test_host_actions_need_host_token(self):
        host = self.user("모임장")
        m = self.meetup(host)
        url = f"/meetups/{m['meetup_id']}"
        self.assertEqual(self.raw("PATCH", url, json={"host_id": host["user_id"], "name": "바꾼 이름"}).status_code, 401)
        self.assertEqual(self.raw("PATCH", url, token=host["token"], json={"host_id": host["user_id"], "name": "바꾼 이름"}).status_code, 200)
        other = self.user("남")
        act = self.client.post("/activities", json={"activity_type": "러닝", "title": "남의 이름으로", "region": "유성구"}).json()
        res = self.raw(
            "POST", "/meetups", token=other["token"],
            json={"activity_id": act["activity_id"], "host_id": host["user_id"], "name": "사칭 모임"},
        )
        self.assertEqual(res.status_code, 401)

    def test_profile_edit_needs_own_token(self):
        u = self.user()
        self.assertEqual(self.raw("PATCH", f"/users/{u['user_id']}", json={"age_group": "20대"}).status_code, 401)
        self.assertEqual(self.raw("PATCH", f"/users/{u['user_id']}", token=u["token"], json={"age_group": "20대"}).status_code, 200)

    def test_old_users_without_token_still_work(self):
        """열쇠가 생기기 전에 합류한 사람(발표 전 화면·시드 이용자)은 지금처럼 쓸 수 있다."""
        host = self.user("모임장")
        m = self.meetup(host)
        with SessionLocal() as db:
            old = User(nickname=nick("예전"))
            db.add(old)
            db.commit()
            old_id = old.user_id
        mid = m["meetup_id"]
        self.assertEqual(self.raw("POST", f"/meetups/{mid}/participants", json={"user_id": old_id}).status_code, 201)
        self.assertEqual(self.raw("POST", f"/meetups/{mid}/messages", json={"user_id": old_id, "body": "예전 계정이에요"}).status_code, 201)
        self.assertEqual(self.raw("DELETE", f"/meetups/{mid}/participants/{old_id}").status_code, 200)


class WhoAmITests(_TokenBase):
    """다른 기기로 옮기기: 열쇠로 내 정보·내 모임을 찾는다."""

    def test_me_by_token(self):
        u = self.user()
        res = self.raw("GET", "/users/me", token=u["token"])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["user_id"], u["user_id"])
        self.assertNotIn("token", res.json())
        self.assertEqual(self.raw("GET", "/users/me").status_code, 401)
        self.assertEqual(self.raw("GET", "/users/me", token="wrong-token").status_code, 401)

    def test_my_meetups(self):
        host = self.user("모임장")
        m1, m2 = self.meetup(host), self.meetup(host)
        guest = self.user("손님")
        self.client.post(f"/meetups/{m1['meetup_id']}/participants", json={"user_id": guest["user_id"]})
        self.client.post(f"/meetups/{m2['meetup_id']}/participants", json={"user_id": guest["user_id"]})
        # 하나에서는 내보내진다 → 목록에서 빠진다
        self.raw("DELETE", f"/meetups/{m2['meetup_id']}/participants/{guest['user_id']}", token=host["token"])
        mine = self.raw("GET", "/users/me/meetups", token=guest["token"]).json()
        self.assertEqual([m["meetup_id"] for m in mine], [m1["meetup_id"]])
        self.assertEqual(mine[0]["participant_count"], 2)
        hosted = {m["meetup_id"] for m in self.raw("GET", "/users/me/meetups", token=host["token"]).json()}
        self.assertTrue({m1["meetup_id"], m2["meetup_id"]} <= hosted)
        self.assertEqual(self.raw("GET", "/users/me/meetups").status_code, 401)


class TokenSchemaTests(unittest.TestCase):
    def test_old_users_table_gets_token_column(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:  # 예전 db_schema.sql 그대로의 users
            conn.execute(text(
                "create table users (user_id integer primary key, nickname varchar(64) not null, gender varchar(16), "
                "age_group varchar(32), preferred_types varchar(128), preferred_regions varchar(128), created_at timestamp)"
            ))
            conn.execute(text("insert into users (nickname) values ('예전 이용자')"))
        self.assertIn("users.token_hash", ensure_schema(engine))
        self.assertIn("token_hash", {c["name"] for c in inspect(engine).get_columns("users")})
        with engine.connect() as conn:
            row = conn.execute(text("select nickname, token_hash from users")).one()
        self.assertEqual(tuple(row), ("예전 이용자", None))


if __name__ == "__main__":
    unittest.main()
