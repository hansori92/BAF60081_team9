"""비기능 보호 장치 테스트: 분당 한도, 하루 예산, 마감 시간, 개인정보 가리기, 설정 경고, 깊은 상태 확인, 지표.

인증키·인터넷 없이 가짜 AI 클라이언트로 확인한다 (docs/ai/NFR.md).
"""

import json
import os
import time as time_module
import unittest
from datetime import datetime, timedelta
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
from app.ai.metrics import build_metrics, percentile  # noqa: E402
from app.ai.privacy import mask_pii  # noqa: E402
from app.ai.schemas import ParseLLMOut  # noqa: E402
from app.config import Settings, setting_warnings  # noqa: E402


def parse_output(**changes):
    data = dict(city=None, region=None, activity_type=None, date_preset=None, max_cost=None, free_only=False,
                age_months=None, max_runtime=None, unsupported_preferences=[])
    data.update(changes)
    return data


def response(data):
    content = json.dumps(data, ensure_ascii=False)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=30, completion_tokens=12),
    )


def fake_client(*outcomes):
    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=mock.Mock(side_effect=outcomes))),
        close=mock.Mock(),
    )


def settings(**changes):
    base = dict(
        _env_file=None, llm_base_url="https://primary.invalid/v1", llm_api_key="primary-secret",
        llm_model="primary-model", llm_fallback_base_url="", llm_fallback_api_key="", llm_fallback_model="",
        ai_rate_per_minute=10, ai_global_per_minute=30, ai_daily_budget=500, ai_daily_reserve=100,
    )
    base.update(changes)
    return Settings(**base)


class RateLimiterTests(unittest.TestCase):
    def test_sliding_window_blocks_then_recovers(self):
        now = [0.0]
        limiter = guard.RateLimiter(clock=lambda: now[0])
        self.assertIsNone(limiter.hit("a", 2))
        self.assertIsNone(limiter.hit("a", 2))
        wait = limiter.hit("a", 2)
        self.assertAlmostEqual(wait, 60.0)
        self.assertIsNone(limiter.hit("b", 2), "다른 사람은 따로 센다")
        now[0] = 30.0
        self.assertAlmostEqual(limiter.hit("a", 2), 30.0)
        now[0] = 60.0
        self.assertIsNone(limiter.hit("a", 2), "1분이 지나면 다시 된다")
        self.assertEqual(limiter.blocked, 2)


class QuotaWindowTests(unittest.TestCase):
    def test_window_follows_pacific_midnight(self):
        # 한국 12/08 10:00 = 태평양 12/07 17:00 → 한도 하루는 한국 12/07 17:00 ~ 12/08 17:00
        start, end = guard.quota_window(datetime(2026, 12, 8, 10, 0))
        self.assertEqual(start, datetime(2026, 12, 7, 17, 0))
        self.assertEqual(end, datetime(2026, 12, 8, 17, 0))
        # 한국 12/08 18:00이면 새 하루가 시작됐다
        start, _ = guard.quota_window(datetime(2026, 12, 8, 18, 0))
        self.assertEqual(start, datetime(2026, 12, 8, 17, 0))

    def test_summer_time_window_is_16_kst(self):
        start, end = guard.quota_window(datetime(2026, 7, 1, 12, 0))
        self.assertEqual(start.hour, 16)
        self.assertEqual(end - start, timedelta(hours=24))


class DeadlineTests(unittest.TestCase):
    def test_nested_deadline_uses_earlier_end(self):
        self.assertIsNone(guard.time_left())
        self.assertEqual(guard.call_timeout(20.0), 20.0)
        with guard.deadline(10):
            with guard.deadline(30):
                self.assertLessEqual(guard.time_left(), 10)
            with guard.deadline(2):
                self.assertLessEqual(guard.call_timeout(20.0), 2)
            self.assertGreater(guard.time_left(), 2)
        self.assertIsNone(guard.time_left())

    def test_no_time_left_means_do_not_call(self):
        with guard.deadline(0):
            self.assertIsNone(guard.call_timeout(20.0))

    def test_llm_skips_call_when_deadline_passed(self):
        with mock.patch("app.ai.llm.get_settings", return_value=settings()), \
             mock.patch.object(llm, "make_client", side_effect=AssertionError("부르면 안 돼요")):
            with guard.deadline(0), self.assertRaises(llm.LLMError) as caught:
                llm.call_structured(ParseLLMOut, "system", "user", temperature=0)
        self.assertEqual(caught.exception.code, "timeout")
        self.assertEqual(caught.exception.meta["provider"], "primary")

    def test_slow_primary_leaves_no_time_for_fallback(self):
        request = httpx.Request("POST", "https://primary.invalid")

        def slow_timeout(**options):
            self.assertLessEqual(options["timeout"], 1.5)
            time_module.sleep(0.6)
            raise openai.APITimeoutError(request=request)

        primary = fake_client()
        primary.chat.completions.create.side_effect = slow_timeout
        config = settings(llm_fallback_base_url="https://fallback.invalid/v1", llm_fallback_api_key="k",
                          llm_fallback_model="fallback-model")
        with mock.patch("app.ai.llm.get_settings", return_value=config), \
             mock.patch.object(llm, "make_client", side_effect=[primary, fake_client(response(parse_output()))]) as factory:
            with guard.deadline(1.5), self.assertRaises(llm.LLMError) as caught:
                llm.call_structured(ParseLLMOut, "system", "user", temperature=0)
        self.assertEqual(caught.exception.code, "timeout")
        self.assertEqual(factory.call_count, 1, "남은 시간이 1초도 안 되면 예비 모델을 부르지 않는다")

    def test_rate_limit_retry_skipped_without_time(self):
        error = openai.RateLimitError(
            "제한", response=httpx.Response(429, headers={"retry-after": "3"},
                                          request=httpx.Request("POST", "https://primary.invalid")), body=None)
        client = fake_client(error, response(parse_output()))
        with mock.patch("app.ai.llm.get_settings", return_value=settings()), \
             mock.patch.object(llm, "make_client", return_value=client), mock.patch.object(llm, "sleep") as sleep:
            with guard.deadline(4), self.assertRaises(llm.LLMError) as caught:
                llm.call_structured(ParseLLMOut, "system", "user", temperature=0)
        self.assertEqual(caught.exception.code, "rate_limit")
        sleep.assert_not_called()


class PrivacyTests(unittest.TestCase):
    def test_masks_contact_and_id_numbers(self):
        cases = {
            "연락은 010-1234-5678로": "연락은 [전화번호]로",
            "01098765432 문자 주세요": "[전화번호] 문자 주세요",
            "사무실 02-123-4567": "사무실 [전화번호]",
            "메일 test.user+a@example.co.kr 로": "메일 [이메일] 로",
            "주민번호 990101-1234567": "주민번호 [주민번호]",
            "카드 1234-5678-9012-3456": "카드 [카드번호]",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                masked, count = mask_pii(text)
                self.assertEqual(masked, expected)
                self.assertEqual(count, 1)

    def test_keeps_dates_prices_and_times(self):
        for text in ("2026-12-13 토요일 공연", "3만원 이하 전시", "30,000원", "오후 7시 30분", "20261213 축제",
                     "5세 아이와 볼 공연", "러닝타임 120분"):
            with self.subTest(text=text):
                self.assertEqual(mask_pii(text), (text, 0))


class SettingWarningTests(unittest.TestCase):
    def test_defaults_match_production(self):
        # 다른 테스트가 넣어 둔 환경변수와 상관없이 기본값만 본다.
        config = Settings(_env_file=None, llm_base_url="", collect_token="")
        self.assertEqual((config.rag_config, config.rag_min_sim, config.prompt_version), ("C", 0.65, "v5"))
        self.assertEqual(setting_warnings(config), [])

    def test_risky_settings_are_reported_without_secrets(self):
        config = Settings(_env_file=None, rag_min_sim=0.0, prompt_version="v3", llm_base_url="https://x.invalid",
                          llm_api_key="super-secret", database_url="postgresql://u:pw@host/db", use_memory=False,
                          cors_origins="*", ai_daily_reserve=600,
                          collect_token="", gemini_api_key="", llm_fallback_model="")
        warnings = " ".join(setting_warnings(config))
        for part in ("RAG_MIN_SIM", "PROMPT_VERSION", "예비 AI 모델", "GEMINI_API_KEY", "COLLECT_TOKEN", "CORS", "AI_DAILY_RESERVE"):
            self.assertIn(part, warnings)
        self.assertNotIn("super-secret", warnings)
        self.assertNotIn("pw@host", warnings)


class ApiCase(unittest.TestCase):
    """API 테스트 공통 준비: 테스트 전용 DB, 가짜 설정, 실제 AI 호출 금지."""

    @classmethod
    def setUpClass(cls):
        global Base, get_db, app, AiLog, Activity, CollectRun
        from app.database import Base, get_db
        from app.main import app
        from app.models import Activity, AiLog, CollectRun

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.previous = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.config = settings()
        self.patches = [mock.patch(f"{m}.get_settings", return_value=self.config)
                        for m in ("app.ai.llm", "app.ai.prompts", "app.routers.ai", "app.ai.guard",
                                  "app.routers.health")]
        self.patches.append(mock.patch("app.ai.llm.openai.OpenAI", side_effect=AssertionError("실제 LLM 호출 금지")))
        for p in self.patches:
            p.start()
        llm.cache_clear()
        guard.limiter.reset()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        llm.cache_clear()
        guard.limiter.reset()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self.previous)
        self.db.close()
        self.engine.dispose()

    def parse(self, text="서울 공연", headers=None):
        client = fake_client(response(parse_output(city="서울", activity_type="공연")))
        with mock.patch.object(llm, "make_client", return_value=client):
            return self.client.post("/ai/parse", json={"text": text}, headers=headers or {}), client

    def add_logs(self, count, endpoint="/ai/parse", **fields):
        for _ in range(count):
            self.db.add(AiLog(endpoint=endpoint, prompt_version="v3", ok=True, input_text="x", **fields))
        self.db.commit()


class GuardApiTests(ApiCase):
    def test_per_ip_limit_returns_429_with_retry_after(self):
        self.config.ai_rate_per_minute = 2
        for _ in range(2):
            self.assertEqual(self.parse()[0].status_code, 200)
        blocked, _ = self.parse()
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["detail"]["code"], "rate_limit")
        self.assertGreaterEqual(int(blocked.headers["retry-after"]), 1)
        other, _ = self.parse(headers={"x-forwarded-for": "203.0.113.9, 10.0.0.1"})
        self.assertEqual(other.status_code, 200, "다른 사람(IP)은 막히지 않는다")

    def test_global_limit_protects_against_many_ips(self):
        self.config.ai_global_per_minute = 3
        codes = [self.parse(headers={"x-forwarded-for": f"198.51.100.{i}"})[0].status_code for i in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])

    def test_daily_budget_blocks_before_calling_ai_and_keeps_reserve(self):
        self.config.ai_daily_budget, self.config.ai_daily_reserve = 10, 4
        self.add_logs(6)  # 일반 이용자 몫(10-4=6)을 다 썼다
        with mock.patch.object(llm, "make_client", side_effect=AssertionError("예산이 없으면 부르지 않는다")):
            blocked = self.client.post("/ai/parse", json={"text": "서울 공연"})
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["detail"]["code"], "daily_budget")
        self.assertGreater(int(blocked.headers["retry-after"]), 0)
        log = self.db.query(AiLog).order_by(AiLog.id.desc()).first()
        self.assertEqual((log.ok, log.error_code), (False, "daily_budget"))
        # 예산 차단 기록은 사용량에 세지 않는다
        self.assertEqual(guard.usage_today(self.db)["used"], 6)

        self.config.ai_priority_token = "demo-priority"
        wrong, _ = self.parse(headers={"x-ai-priority": "wrong"})
        self.assertEqual(wrong.status_code, 429)
        allowed, _ = self.parse(headers={"x-ai-priority": "demo-priority"})
        self.assertEqual(allowed.status_code, 200, "발표용 토큰은 남겨 둔 몫을 쓴다")

    def test_cached_question_still_answers_after_budget_runs_out(self):
        self.assertEqual(self.parse("서울 공연 보여줘")[0].status_code, 200)
        self.config.ai_daily_budget, self.config.ai_daily_reserve = 1, 0
        with mock.patch.object(llm, "make_client", side_effect=AssertionError("캐시면 부르지 않는다")):
            cached = self.client.post("/ai/parse", json={"text": "서울 공연 보여줘"})
        self.assertEqual(cached.status_code, 200)
        self.assertTrue(cached.json()["meta"]["cache_hit"])

    def test_usage_counts_calls_not_rows(self):
        self.add_logs(3, endpoint="/ai/ask")                       # 3 × 2번
        self.add_logs(2, endpoint="/ai/draft")                     # 2 × 1번
        self.add_logs(5, endpoint="/ai/ask", cache_hit=True)       # 캐시는 0번
        self.db.add(AiLog(endpoint="/ai/ask", prompt_version="v5", ok=False, error_code="not_configured", input_text="x"))
        old = AiLog(endpoint="/ai/parse", prompt_version="v3", ok=True, input_text="x",
                    created_at=datetime.now() - timedelta(days=3))
        self.db.add(old)
        self.db.commit()
        usage = guard.usage_today(self.db)
        self.assertEqual(usage["used"], 8)
        self.assertEqual(usage["remaining_public"], 400 - 8)

    def test_pii_is_masked_before_ai_and_log(self):
        client = fake_client(response(parse_output(city="서울")))
        with mock.patch.object(llm, "make_client", return_value=client):
            result = self.client.post("/ai/parse", json={"text": "서울 공연 010-1234-5678 연락"})
        self.assertEqual(result.status_code, 200)
        sent = client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
        self.assertNotIn("1234-5678", sent)
        self.assertIn("[전화번호]", sent)
        log = self.db.query(AiLog).order_by(AiLog.id.desc()).first()
        self.assertNotIn("1234-5678", log.input_text)
        self.assertTrue(any("개인정보" in fix for fix in result.json()["server_fixes"]))

    def test_status_shows_limits_usage_and_warnings(self):
        self.config.prompt_version = "v3"
        body = self.client.get("/ai/status").json()
        self.assertEqual(body["limits"]["per_ip_per_minute"], 10)
        self.assertEqual(body["usage_today"]["public_limit"], 400)
        self.assertTrue(any("PROMPT_VERSION" in w for w in body["warnings"]))
        self.assertNotIn("primary-secret", str(body))

    def test_health_deep_reports_db_and_freshness(self):
        body = self.client.get("/health/deep").json()
        self.assertTrue(body["db"]["ok"])
        self.assertIsNone(body["data"]["last_collect_at"])
        self.assertFalse(body["data"]["stale"], "수집 기록이 없으면 오래됐다고 하지 않는다")

        now = datetime.now()
        self.db.add(CollectRun(kind="activities", started_at=now - timedelta(hours=40),
                               finished_at=now - timedelta(hours=40), ok=True))
        self.db.add(CollectRun(kind="activities", dry_run=True, started_at=now, finished_at=now, ok=True))
        self.db.add(Activity(title="테스트 진행 중", activity_type="공연", source="KOPIS",
                             starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=3)))
        self.db.add(Activity(title="테스트 끝남", activity_type="공연", source="KOPIS",
                             starts_at=now - timedelta(days=9), ends_at=now - timedelta(days=5)))
        self.db.commit()
        with mock.patch("app.routers.health.now_kst", return_value=now):
            body = self.client.get("/health/deep").json()
        self.assertTrue(body["data"]["stale"], "시험 실행(dry run)은 마지막 수집으로 치지 않는다")
        self.assertEqual(body["status"], "degraded")
        self.assertEqual(body["data"]["ongoing"], 1)
        self.assertEqual(body["data"]["ongoing_by_source"], {"KOPIS": 1})

    def test_health_deep_returns_503_when_db_is_down(self):
        broken = mock.Mock()
        broken.execute.side_effect = RuntimeError("connection refused")
        app.dependency_overrides[get_db] = lambda: broken
        result = self.client.get("/health/deep")
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()["db"], {"ok": False, "error": "RuntimeError"})


class MetricsTests(ApiCase):
    def test_percentile_nearest_rank(self):
        self.assertIsNone(percentile([], 0.95))
        self.assertEqual(percentile([5], 0.95), 5)
        self.assertEqual(percentile(list(range(1, 101)), 0.95), 95)
        self.assertEqual(percentile([1, 2, 3, 4], 0.5), 2)

    def test_metrics_summary_slo_and_privacy(self):
        for latency in (1500, 2500, 9500):
            self.add_logs(1, endpoint="/ai/ask", latency_ms=latency, grounded=True)
        self.add_logs(2, endpoint="/ai/ask", cache_hit=True, latency_ms=0)
        self.add_logs(1, endpoint="/ai/parse", latency_ms=800, fallback_used=True)
        self.db.add(AiLog(endpoint="/ai/ask", prompt_version="v5", ok=False, error_code="timeout", input_text="비밀 질문"))
        self.db.add(AiLog(endpoint="/ai/ask", prompt_version="v5", ok=False, error_code="daily_budget", input_text="x"))
        self.db.add(AiLog(endpoint="/ai/reindex", prompt_version="v5", ok=False, error_code="upstream", input_text="x"))
        self.db.commit()
        body = self.client.get("/ai/metrics?days=3").json()
        overall = body["overall"]
        self.assertEqual(overall["requests"], 8, "색인 같은 관리 작업은 빼고 센다")
        self.assertEqual(overall["protected"], 1)
        self.assertAlmostEqual(overall["success_rate"], 6 / 7, places=3)
        self.assertEqual(overall["cache_hit_rate"], 0.25)
        self.assertEqual(overall["latency_ms"]["/ai/ask"], {"count": 3, "p50": 2500, "p95": 9500})
        self.assertEqual(overall["errors"], {"timeout": 1, "daily_budget": 1})
        self.assertEqual(len(body["daily"]), 3)
        self.assertEqual([b["count"] for b in body["ask_latency_histogram"]], [0, 1, 1, 0, 0, 1, 0])
        ask_slo = next(s for s in body["slo"] if s["name"].startswith("질문 답변"))
        self.assertFalse(ask_slo["met"])
        self.assertNotIn("비밀 질문", str(body))
        self.assertEqual(body["recent_errors"][0]["code"], "daily_budget")

    def test_metrics_empty_has_no_verdicts(self):
        body = build_metrics(self.db, 7)
        self.assertEqual(body["overall"]["requests"], 0)
        self.assertIsNone(body["slo"][0]["met"])


if __name__ == "__main__":
    unittest.main()
