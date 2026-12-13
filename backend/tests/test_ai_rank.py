"""취향어 의미 순위(/ai/rank) 테스트. 임베딩·저장소는 가짜로, 실제 AI는 부르지 않는다."""
import os
os.environ["USE_MEMORY"] = "1"

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.ai import guard, llm, rank as rank_module
from app.ai.chunking import Chunk
from app.ai.embed import FakeEmbedder
from app.ai.prompts import get_prompt_version
from app.ai.store import MemoryStore
from app.config import Settings
from app.main import app


class CountingEmbedder(FakeEmbedder):
    def __init__(self):
        self.calls = 0

    def embed_texts(self, texts, kind, titles=None):
        self.calls += 1
        return super().embed_texts(texts, kind, titles)


class RankTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(_env_file=None, rag_config="C")
        self.store, self.embedder = MemoryStore(), CountingEmbedder()
        docs = {
            1: "크리스마스 캐롤 콘서트. 산타와 함께하는 겨울 음악회",
            2: "현대 미술 기획전. 회화와 조각 작품을 소개합니다",
            3: "연말 크리스마스 발레 호두까기 인형",
        }
        for aid, text in docs.items():
            chunk = Chunk(chunk_id=f"{aid}-meta", activity_id=aid, kind="meta", seq=0, content=text, title=text[:10])
            self.store.upsert("C", [chunk], self.embedder.embed_texts([text], "document"))
        self.embedder.calls = 0
        self.patches = [
            patch.object(rank_module, "get_settings", return_value=self.settings),
            patch.object(rank_module, "get_store", return_value=self.store),
            patch.object(rank_module, "get_embedder", return_value=self.embedder),
            patch("app.routers.ai.get_settings", return_value=self.settings),
            patch("app.ai.guard.get_settings", return_value=self.settings),
        ]
        for p in self.patches:
            p.start()
        llm.cache_clear()
        guard.limiter.reset()
        self.client = TestClient(app)

    def tearDown(self):
        llm.cache_clear()
        for p in reversed(self.patches):
            p.stop()

    def test_orders_candidates_by_meaning(self):
        r = self.client.post("/ai/rank", json={"terms": ["크리스마스"], "ids": [1, 2, 3]})
        self.assertEqual(r.status_code, 200)
        order = [s["activity_id"] for s in r.json()["scores"]]
        self.assertEqual(order[-1], 2)  # 크리스마스와 상관없는 미술 전시가 맨 뒤
        self.assertEqual(set(order), {1, 2, 3})
        self.assertIn("크리스마스", r.json()["scores"][0]["snippet"])

    def test_only_given_candidates_are_ranked(self):
        # 화면이 조건으로 거른 후보 밖의 행사는 절대 끼어들지 않는다
        r = self.client.post("/ai/rank", json={"terms": ["크리스마스"], "ids": [2]})
        self.assertEqual([s["activity_id"] for s in r.json()["scores"]], [2])

    def test_same_terms_reuse_query_vector(self):
        for _ in range(2):
            self.client.post("/ai/rank", json={"terms": ["크리스마스", " 크리스마스 ", "데이트"], "ids": [1, 2]})
        self.assertEqual(self.embedder.calls, 1)  # 같은 취향어는 임베딩 한 번만
        r = self.client.post("/ai/rank", json={"terms": ["크리스마스", "데이트"], "ids": [1, 2, 3]})
        self.assertTrue(r.json()["cache_hit"])
        self.assertEqual(r.json()["terms"], ["크리스마스", "데이트"])

    def test_embedding_failure_is_reported_not_crashing(self):
        with patch.object(self.embedder, "embed_texts", side_effect=llm.LLMError("rate_limit", "한도")):
            r = self.client.post("/ai/rank", json={"terms": ["데이트"], "ids": [1]})
        self.assertEqual(r.status_code, 429)
        with patch.object(self.store, "search", side_effect=RuntimeError("db")):
            r = self.client.post("/ai/rank", json={"terms": ["데이트"], "ids": [1]})
        self.assertEqual(r.status_code, 503)

    def test_input_limits(self):
        self.assertEqual(self.client.post("/ai/rank", json={"terms": [], "ids": [1]}).status_code, 422)
        self.assertEqual(self.client.post("/ai/rank", json={"terms": ["a"], "ids": []}).status_code, 422)
        self.assertEqual(self.client.post("/ai/rank", json={"terms": ["a"], "ids": list(range(2001))}).status_code, 422)

    def test_rank_has_its_own_rate_bucket(self):
        self.settings.ai_rate_per_minute = 2
        codes = [self.client.post("/ai/rank", json={"terms": ["크리스마스"], "ids": [1]}).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        # 검색·질문용 한도는 깎이지 않았다
        self.assertIsNone(guard.limiter.hit("ip:testclient", 2))


class ParseVersionTests(unittest.TestCase):
    def test_search_uses_v4_and_ask_stays_on_v3(self):
        settings = Settings(_env_file=None)
        with patch("app.ai.prompts.get_settings", return_value=settings):
            self.assertEqual(get_prompt_version("parse"), "v4")  # 운영 PROMPT_VERSION(v5)은 parse에 없어 최신으로
        self.assertEqual(settings.ask_parse_version, "v3")


if __name__ == "__main__":
    unittest.main()
