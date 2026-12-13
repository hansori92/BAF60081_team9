"""AI 공통 모듈 테스트. 인증키와 인터넷 없이 가짜 클라이언트로 확인한다."""

import json
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

os.environ["USE_MEMORY"] = "1"

import httpx  # noqa: E402
import openai  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.ai import guard, llm  # noqa: E402
from app.ai.prompts import PROMPTS, get_prompt, get_prompt_version  # noqa: E402
from app.ai.schemas import ParseLLMOut  # noqa: E402
from app.config import Settings  # noqa: E402


def parse_output(**changes):
    data = dict(
        city=None, region=None, activity_type=None, date_preset=None,
        max_cost=None, free_only=False, age_months=None, max_runtime=None,
        unsupported_preferences=[],
    )
    data.update(changes)
    return data


def response(data, finish_reason="stop", *, fenced=False):
    content = json.dumps(data, ensure_ascii=False)
    if fenced:
        content = f"```json\n{content}\n```"
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)],
        usage=SimpleNamespace(prompt_tokens=30, completion_tokens=12),
    )


def fake_client(*outcomes):
    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=mock.Mock(side_effect=outcomes))),
        close=mock.Mock(),
    )


def rate_limit(retry_after=None):
    headers = {} if retry_after is None else {"retry-after": str(retry_after)}
    return openai.RateLimitError(
        "요청 제한", response=httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://primary.invalid")), body=None,
    )


class AiCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 테스트를 모두 읽은 뒤 앱을 불러, 기존 테스트의 환경변수가 먼저 적용되게 한다.
        global KST, suggest_time, Base, get_db, app, Activity, AiLog
        from app.ai.draft import KST, suggest_time
        from app.database import Base, get_db
        from app.main import app
        from app.models import Activity, AiLog

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.previous_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = lambda: self.db
        # lifespan이 기존 시연 자료를 만지지 않도록, 각 테스트 전용 DB만 주입한다.
        self.client = TestClient(app)
        self.settings = Settings(
            _env_file=None, llm_base_url="https://primary.invalid/v1", llm_api_key="primary-secret",
            llm_model="primary-model", llm_fallback_base_url="", llm_fallback_api_key="",
            llm_fallback_model="", prompt_version="v3",
        )
        self.settings_patches = [
            mock.patch(f"{module}.get_settings", return_value=self.settings)
            for module in ("app.ai.llm", "app.ai.prompts", "app.routers.ai")
        ]
        for patch in self.settings_patches:
            patch.start()
        self.network = mock.patch("app.ai.llm.openai.OpenAI", side_effect=AssertionError("테스트에서 실제 LLM을 부르면 안 돼요."))
        self.network.start()
        llm.cache_clear()
        guard.limiter.reset()  # 분당 한도는 테스트마다 새로 센다

    def tearDown(self):
        llm.cache_clear()
        self.network.stop()
        for patch in reversed(self.settings_patches):
            patch.stop()
        self.client.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self.previous_overrides)
        self.db.close()
        self.engine.dispose()

    def enable_fallback(self):
        self.settings.llm_fallback_base_url = "https://fallback.invalid/v1"
        self.settings.llm_fallback_api_key = "fallback-secret"
        self.settings.llm_fallback_model = "fallback-model"

    def parse(self, data, text="검색 조건 테스트"):
        client = fake_client(response(data))
        with mock.patch.object(llm, "make_client", return_value=client):
            result = self.client.post("/ai/parse", json={"text": text})
        return result, client

    def test_parse_conditions_confidence_and_log(self):
        result, client = self.parse(parse_output(city="대전", activity_type="전시", date_preset="weekend", free_only=True))
        self.assertEqual(result.status_code, 200)
        body = result.json()
        self.assertEqual(body["conditions"]["max_cost"], 0)
        self.assertEqual((body["recognized"], body["confidence"]), (4, 0.92))
        self.assertIn("무료", body["server_fixes"][0])
        log = self.db.get(AiLog, body["log_id"])
        self.assertTrue(log.ok)
        self.assertEqual((log.endpoint, log.prompt_version, log.prompt_tokens), ("/ai/parse", "v3", 30))
        options = client.chat.completions.create.call_args.kwargs
        self.assertEqual(options["reasoning_effort"], "low")
        self.assertEqual(options["temperature"], 0.0)
        self.assertEqual(options["response_format"]["json_schema"]["name"], "ParseLLMOut")

    def test_parse_bad_district_and_unique_city(self):
        result, _ = self.parse(parse_output(region="강남동"))
        self.assertIsNone(result.json()["conditions"]["region"])
        self.assertIn("강남동", result.json()["server_fixes"][0])
        self.assertEqual(self.db.get(AiLog, result.json()["log_id"]).dropped_count, 1)
        result, _ = self.parse(parse_output(region="유성구"), "유성구")
        self.assertEqual(result.json()["conditions"]["city"], "대전")
        result, _ = self.parse(parse_output(region="중구"), "중구")
        self.assertIsNone(result.json()["conditions"]["city"])
        result, _ = self.parse(parse_output(city="서울", region="유성구"), "도시와 구가 다름")
        self.assertEqual(result.json()["conditions"]["city"], "대전")

    def test_confidence_groups_and_unsupported(self):
        for index, (data, recognized, confidence) in enumerate([
            (parse_output(), 0, 0.35),
            (parse_output(unsupported_preferences=["실내"]), 0, 0.25),
            (parse_output(city="서울", region="마포구"), 1, 0.7),
            (parse_output(city="서울", unsupported_preferences=["데이트"]), 1, 0.6),
            (parse_output(max_cost=0, age_months=0, max_runtime=90, unsupported_preferences=["주차"]), 3, 0.82),
        ]):
            with self.subTest(index=index):
                result, _ = self.parse(data, f"신뢰도 {index}")
                self.assertEqual((result.json()["recognized"], result.json()["confidence"]), (recognized, confidence))

    def test_rate_limit_fallback(self):
        self.enable_fallback()
        primary = fake_client(rate_limit(10))
        fallback = fake_client(response(parse_output(city="서울")))
        with mock.patch.object(llm, "make_client", side_effect=[primary, fallback]):
            result = self.client.post("/ai/parse", json={"text": "서울"})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["meta"]["fallback_used"])
        self.assertEqual(result.json()["meta"]["provider"], "fallback")
        self.assertEqual(primary.chat.completions.create.call_count, 1)
        self.assertTrue(self.db.get(AiLog, result.json()["log_id"]).fallback_used)

    def test_fallback_false_uses_only_first_provider(self):
        self.enable_fallback()
        for outcome in (rate_limit(60), response({})):
            with self.subTest(outcome=type(outcome).__name__):
                primary = fake_client(outcome)
                with mock.patch.object(llm, "make_client", return_value=primary) as factory, \
                     mock.patch.object(llm, "sleep") as sleep:
                    with self.assertRaises(llm.LLMError) as error:
                        llm.call_structured(ParseLLMOut, "지시", "입력", temperature=0, fallback=False)
                factory.assert_called_once_with(llm.get_providers()[0])
                self.assertFalse(error.exception.meta["fallback_used"])
                self.assertEqual(primary.chat.completions.create.call_count, 1)
                primary.close.assert_called_once()
                sleep.assert_not_called()

    def test_small_retry_after_retries_same_model_once(self):
        client = fake_client(rate_limit(0.25), response(parse_output()))
        with mock.patch.object(llm, "make_client", return_value=client), mock.patch.object(llm, "sleep") as sleep:
            result = self.client.post("/ai/parse", json={"text": "재시도"})
        sleep.assert_called_once_with(0.25)
        self.assertEqual(client.chat.completions.create.call_count, 2)
        self.assertTrue(result.json()["meta"]["retried"])
        self.assertFalse(result.json()["meta"]["fallback_used"])

    def test_rate_limit_stops_after_one_retry_and_returns_header(self):
        client = fake_client(rate_limit(1), rate_limit(2))
        with mock.patch.object(llm, "make_client", return_value=client), mock.patch.object(llm, "sleep") as sleep:
            result = self.client.post("/ai/parse", json={"text": "요청 제한"})
        self.assertEqual(result.status_code, 429)
        self.assertEqual(result.headers["Retry-After"], "2")
        self.assertEqual(result.json()["detail"]["code"], "rate_limit")
        sleep.assert_called_once_with(1)
        self.assertEqual(client.chat.completions.create.call_count, 2)
        log = self.db.query(AiLog).one()
        self.assertFalse(log.ok)
        self.assertEqual(log.error_code, "rate_limit")

    def test_bad_retry_headers_do_not_sleep(self):
        for value in (None, "invalid", "NaN", "inf", "-1", "6"):
            with self.subTest(value=value):
                client = fake_client(rate_limit(value))
                with mock.patch.object(llm, "make_client", return_value=client), mock.patch.object(llm, "sleep") as sleep:
                    result = self.client.post("/ai/parse", json={"text": f"재시도 헤더 {value}"})
                self.assertEqual(result.status_code, 429)
                sleep.assert_not_called()

    def test_length_empty_and_invalid_output_are_503(self):
        bad_responses = [
            response(parse_output(), "length"),
            SimpleNamespace(choices=[], usage=None),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=" "), finish_reason="stop")], usage=None),
            response({}),
            response(parse_output(max_cost=-1)),
            response("JSON 객체가 아닌 문자열"),
        ]
        for index, bad in enumerate(bad_responses):
            with self.subTest(index=index), mock.patch.object(llm, "make_client", return_value=fake_client(bad)):
                result = self.client.post("/ai/parse", json={"text": f"잘못된 응답 {index}"})
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json()["detail"]["code"], "bad_output")
        self.assertTrue(all(log.error_code == "bad_output" for log in self.db.query(AiLog)))

    def test_code_fence_is_removed_and_invalid_fence_is_rejected(self):
        for index, data in enumerate((parse_output(city="서울"), parse_output(age_months=301))):
            with mock.patch.object(llm, "make_client", return_value=fake_client(response(data, fenced=True))):
                result = self.client.post("/ai/parse", json={"text": f"코드블록 {index}"})
            self.assertEqual(result.status_code, 200 if index == 0 else 503)

    def test_upstream_error_types_and_last_error(self):
        request = httpx.Request("POST", "https://primary.invalid")
        cases = [
            (openai.APITimeoutError(request=request), "timeout"),
            (openai.APIConnectionError(request=request), "upstream"),
            (openai.APIStatusError("server", response=httpx.Response(503, request=request), body=None), "upstream"),
            (openai.APIStatusError("unauthorized", response=httpx.Response(401, request=request), body=None), "upstream"),
        ]
        for index, (error, code) in enumerate(cases):
            with self.subTest(index=index), mock.patch.object(llm, "make_client", return_value=fake_client(error)):
                result = self.client.post("/ai/parse", json={"text": f"상위 서버 오류 {index}"})
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json()["detail"]["code"], code)
            if index == 3:
                self.assertIn("401", result.json()["detail"]["message"])
        self.enable_fallback()
        with mock.patch.object(llm, "make_client", side_effect=[fake_client(cases[0][0]), fake_client(cases[1][0])]):
            result = self.client.post("/ai/parse", json={"text": "두 모델 모두 실패"})
        self.assertEqual(result.json()["detail"]["code"], "upstream")
        log = self.db.query(AiLog).order_by(AiLog.id.desc()).first()
        self.assertEqual(log.model, "fallback-model")
        self.assertTrue(log.fallback_used)

    def test_missing_key_is_not_configured(self):
        self.settings.llm_api_key = ""
        result = self.client.post("/ai/parse", json={"text": "대전"})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()["detail"]["code"], "not_configured")
        self.assertEqual(self.db.query(AiLog).one().error_code, "not_configured")

    def test_parse_cache_and_separate_logs(self):
        client = fake_client(response(parse_output(city="대전")), response(parse_output(city="서울")))
        with mock.patch.object(llm, "make_client", return_value=client):
            first = self.client.post("/ai/parse", json={"text": "대전 무료"}).json()
            second = self.client.post("/ai/parse", json={"text": "  대전   무료  "}).json()
            self.settings.prompt_version = "v2"
            third = self.client.post("/ai/parse", json={"text": "대전 무료"}).json()
        self.assertEqual(client.chat.completions.create.call_count, 2)
        self.assertFalse(first["meta"]["cache_hit"])
        self.assertTrue(second["meta"]["cache_hit"])
        self.assertEqual(second["meta"]["prompt_tokens"], 0)
        self.assertNotEqual(first["log_id"], second["log_id"])
        self.assertTrue(self.db.get(AiLog, second["log_id"]).cache_hit)
        self.assertEqual(third["meta"]["prompt_version"], "v2")

    def test_lru_limit_and_copy_isolation(self):
        for index in range(256):
            llm.cache_put(index, {"value": [index]})
        llm.cache_get(0)
        llm.cache_put(256, {"value": [256]})
        self.assertIsNone(llm.cache_get(1))
        self.assertEqual(llm.cache_size(), 256)
        value = llm.cache_get(0)
        value["value"].append(99)
        self.assertEqual(llm.cache_get(0), {"value": [0]})

    def add_activity(self):
        # 사용자가 올린 형태의 러닝만 쓴다. 공연·전시·축제는 지어내지 않는다.
        activity = Activity(
            activity_type="러닝", title="사용자 러닝 테스트", place="집결 장소",
            starts_at=datetime(2026, 12, 7), ends_at=datetime(2026, 12, 20, 23, 59, 59), cost="무료", source="user",
        )
        self.db.add(activity)
        self.db.commit()
        return activity

    def test_draft_time_place_name_and_invented_price_warning(self):
        activity = self.add_activity()
        client = fake_client(response({"name": "가" * 50, "intro": "참가비는 99999원입니다. 함께 달려요."}))
        with mock.patch.object(llm, "make_client", return_value=client), mock.patch("app.ai.draft.suggest_time", wraps=lambda item: suggest_time(item, datetime(2026, 12, 6, 10, tzinfo=KST))):
            result = self.client.post("/ai/draft", json={"activity_id": activity.activity_id, "tone": "polite"})
        self.assertEqual(result.status_code, 200)
        body = result.json()
        self.assertEqual(body["draft"]["meetAt"], "2026-12-12T14:00:00+09:00")
        self.assertEqual((body["draft"]["place"], body["draft"]["capacity"]), ("집결 장소 입구", 4))
        self.assertEqual(len(body["draft"]["name"]), 40)
        self.assertEqual(body["ai_fields"], ["name", "intro"])
        self.assertTrue(any("99999" in warning for warning in body["warnings"]))
        self.assertFalse(self.db.get(AiLog, body["log_id"]).grounded)
        options = client.chat.completions.create.call_args.kwargs
        self.assertEqual(options["temperature"], 0.7)
        self.assertIn("polite", options["messages"][1]["content"])

    def test_suggest_time_matches_screen_rules(self):
        cases = [
            # 오늘은 건너뛰되, 앞으로 시작할 행사는 시작일 당일부터 본다.
            (None, None, datetime(2026, 12, 5, 10), datetime(2026, 12, 12, 14, tzinfo=KST)),
            (datetime(2026, 12, 15, 19), datetime(2026, 12, 15, 21), datetime(2026, 12, 7), datetime(2026, 12, 15, 14, tzinfo=KST)),
            (datetime(2026, 12, 1), datetime(2026, 12, 7, 21), datetime(2026, 12, 7, 10), datetime(2026, 12, 7, 14, tzinfo=KST)),
            (datetime(2026, 12, 1), datetime(2026, 12, 7, 21), datetime(2026, 12, 7, 15), datetime(2026, 12, 8, 14, tzinfo=KST)),
            (datetime(2026, 12, 13), datetime(2026, 12, 15, 21), datetime(2026, 12, 7), datetime(2026, 12, 13, 14, tzinfo=KST)),
            (datetime(2026, 12, 12), datetime(2026, 12, 13, 23, 59), datetime(2026, 12, 6), datetime(2026, 12, 12, 14, tzinfo=KST)),
            (None, datetime(2026, 12, 10), datetime(2026, 12, 6), datetime(2026, 12, 7, 14, tzinfo=KST)),
            (None, None, datetime.fromisoformat("2026-12-11T18:00:00+00:00"), datetime(2026, 12, 19, 14, tzinfo=KST)),
        ]
        for start, end, now, expected in cases:
            with self.subTest(now=now, start=start):
                self.assertEqual(suggest_time(Activity(starts_at=start, ends_at=end), now), expected)

    def test_draft_no_place_grounded_and_missing_activity(self):
        activity = self.add_activity()
        activity.place = None
        activity.cost = "30,000원"
        self.db.commit()
        with mock.patch.object(llm, "make_client", return_value=fake_client(response({"name": "같이 달려요", "intro": "참가비는 30000원입니다. 함께 달려요."}))):
            result = self.client.post("/ai/draft", json={"activity_id": activity.activity_id})
        self.assertEqual(result.json()["warnings"], [])
        self.assertEqual(result.json()["draft"]["place"], activity.title)
        self.assertTrue(self.db.get(AiLog, result.json()["log_id"]).grounded)
        self.assertEqual(self.client.post("/ai/draft", json={"activity_id": -1}).status_code, 404)

    def test_draft_failure_is_logged(self):
        activity = self.add_activity()
        self.settings.llm_api_key = ""
        result = self.client.post("/ai/draft", json={"activity_id": activity.activity_id})
        self.assertEqual(result.status_code, 503)
        log = self.db.query(AiLog).one()
        self.assertEqual((log.endpoint, log.error_code), ("/ai/draft", "not_configured"))

    def test_feedback_saved_and_unknown_id_404(self):
        result, _ = self.parse(parse_output())
        log_id = result.json()["log_id"]
        result = self.client.post("/ai/feedback", json={"log_id": log_id, "score": -1, "reason": "지역이 달라요"})
        self.assertEqual(result.json(), {"ok": True})
        self.db.expire_all()
        log = self.db.get(AiLog, log_id)
        self.assertEqual((log.feedback, log.feedback_reason), (-1, "지역이 달라요"))
        self.assertEqual(self.client.post("/ai/feedback", json={"log_id": -1, "score": 1}).status_code, 404)

    def test_status_hides_keys_credentials_and_url_query(self):
        self.enable_fallback()
        self.settings.llm_base_url = "https://user:password@primary.invalid/v1?key=primary-secret"
        result = self.client.get("/ai/status")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["primary"]["base_url_host"], "primary.invalid")
        self.assertEqual(result.json()["fallback"]["model"], "fallback-model")
        for secret in ("primary-secret", "fallback-secret", "password", "api_key"):
            self.assertNotIn(secret, result.text)
        self.settings.llm_api_key = ""
        self.settings.llm_fallback_api_key = ""
        result = self.client.get("/ai/status").json()
        self.assertFalse(result["configured"])
        self.assertIsNone(result["fallback"])

    def test_record_failure_does_not_block_response(self):
        with mock.patch.object(self.db, "commit", side_effect=RuntimeError("저장 실패")):
            result, _ = self.parse(parse_output(city="대전"))
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(result.json()["log_id"])
        self.assertEqual(self.db.query(AiLog).count(), 0)
        with mock.patch.object(self.db, "commit", side_effect=RuntimeError("저장 실패")):
            self.settings.llm_api_key = ""
            result = self.client.post("/ai/parse", json={"text": "실패 기록 저장도 실패"})
        self.assertEqual(result.status_code, 503)

    def test_input_validation(self):
        for text in ("", "가" * 301):
            self.assertEqual(self.client.post("/ai/parse", json={"text": text}).status_code, 422)
        self.assertEqual(self.client.post("/ai/draft", json={"activity_id": 1, "tone": "unknown"}).status_code, 422)
        self.assertEqual(self.client.post("/ai/feedback", json={"log_id": 1, "score": 0}).status_code, 422)
        self.assertEqual(self.client.post("/ai/feedback", json={"log_id": 1, "score": 1, "reason": "가" * 201}).status_code, 422)

    def test_prompt_versions_fallback_and_markers(self):
        self.assertEqual(set(PROMPTS["parse"]), {"v0", "v1", "v2", "v3", "v4"})
        self.settings.prompt_version = "v1"
        self.assertEqual(get_prompt_version("parse"), "v1")
        self.assertEqual(get_prompt_version("draft"), "v3")
        self.assertEqual(get_prompt("parse", "unknown"), PROMPTS["parse"]["v4"])
        self.assertIn("크리스마스 데이트", get_prompt("parse", "v4")["system"])
        self.assertIn("[예시]", get_prompt("parse", "v2")["system"])
        self.assertIn("[문장]", get_prompt("parse", "v3")["user_template"])
        self.assertIn("[행사]", get_prompt("draft", "v3")["user_template"])
        self.assertTrue(all(prompt["why"] for versions in PROMPTS.values() for prompt in versions.values()))

    def test_empty_reasoning_is_omitted(self):
        self.settings.llm_reasoning = ""
        _, client = self.parse(parse_output())
        self.assertNotIn("reasoning_effort", client.chat.completions.create.call_args.kwargs)

    def test_client_uses_timeout_and_disables_sdk_retries(self):
        provider = llm.get_providers()[0]
        with mock.patch.object(llm.openai, "OpenAI") as constructor:
            llm.make_client(provider)
        constructor.assert_called_once_with(
            base_url=provider.base_url, api_key=provider.api_key, timeout=20.0, max_retries=0,
        )

    def test_ai_settings_ignore_dotenv_but_keep_existing_settings(self):
        # 실제 .env는 열지 않고 설정 공급자만 흉내 낸다.
        with mock.patch("pydantic_settings.main.DotEnvSettingsSource") as source, mock.patch.dict(os.environ, {"USE_MEMORY": "1", "LLM_API_KEY": "environment-key"}, clear=True):
            source.return_value.return_value = {"llm_api_key": "file-key", "collect_token": "existing-token", "llm_model": "file-model"}
            settings = Settings(_env_file=None, llm_base_url="", llm_model="")
        self.assertEqual(settings.llm_api_key, "environment-key")
        self.assertEqual(settings.llm_model, "")
        self.assertEqual(settings.collect_token, "existing-token")


if __name__ == "__main__":
    unittest.main()
