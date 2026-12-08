"""RAG 테스트. 모든 행사는 테스트용이고 HTTP·AI는 가짜로 실행한다."""
import os
os.environ["USE_MEMORY"] = "1"

import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
from fastapi.testclient import TestClient
from google.genai import errors
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai import ask as ask_module, embed, guard, llm
from app.ai.chunking import CONFIGS, build_chunks, split_text
from app.ai.embed import FakeEmbedder
from app.ai.filters import allowed_ids, date_range, min_cost
from app.ai.indexer import reindex
from app.ai.prompts import get_prompt
from app.ai.schemas import AskLLMOut, ParseLLMOut, ParseResponse
from app.ai.store import MemoryStore, PgStore
from app.ai.verify import REFUSAL, SourceDoc, norm, verify
from app.config import Settings
from app.database import Base, get_db
from app.main import app
from app.models import Activity, AiLog


def conditions(**changes):
    fields = dict(city=None, region=None, activity_type=None, date_preset=None)
    fields.update(changes)
    return ParseLLMOut(**fields)


def output(text, refs=None, quote="테스트 공연 A", grounded=True):
    return AskLLMOut(sentences=[dict(text=text, refs=[1] if refs is None else refs)],
                     grounded=grounded, evidence=[dict(ref=1, quote=quote)])


class ChunkTests(unittest.TestCase):
    def test_long_sentences_and_overlap(self):
        sentences = [f"테스트 문장 {i}번은 안내를 담고 있습니다." for i in range(50)]
        chunks = split_text(" ".join(sentences), 100, 20)
        self.assertGreater(len(chunks), 10)
        self.assertTrue(all(0 < len(c) <= 120 for c in chunks))
        self.assertTrue(all(c.endswith(".") for c in chunks))
        for previous, current in zip(chunks, chunks[1:]):
            self.assertTrue(any(current.startswith(previous[-i:]) for i in range(1, 21)))
        for sentence in sentences:
            self.assertTrue(any(sentence in chunk for chunk in chunks), sentence)
        self.assertTrue(all(len(c) <= 100 for c in split_text("가"*350, 100, 0)))
        self.assertEqual(split_text(" ", 100, 20), [])
        with self.assertRaises(ValueError):
            split_text("글", 10, 10)

    def test_recursive_boundaries_and_no_empty_chunks(self):
        text = "첫 문단 안내입니다. 두 번째 안내입니다.\n\n다음 문단 안내입니다.\n다음 줄 안내입니다. " * 20
        chunks = split_text(text, 80, 0)
        self.assertTrue(all(0 < len(c) <= 80 for c in chunks))
        self.assertEqual(norm("".join(chunks)), norm(text))
        self.assertTrue(all(len(c) <= 150 for c in split_text("길고 긴 문장 "*150, 120, 30)))

    def test_exact_length_bound_with_small_overlap(self):
        for size, overlap in [(5, 1), (10, 3), (100, 20)]:
            chunks = split_text("a bb ccccc 안내입니다. "*100, size, overlap)
            self.assertTrue(all(len(c) <= size+overlap for c in chunks))

    def test_build_configs_dict_and_orm(self):
        activity = dict(activity_id=7, title="테스트 공연 A", activity_type="공연", place="테스트 장소",
                        starts_at="2026-11-14T14:00:00", ends_at="2026-11-15T18:00:00",
                        min_age_months=84, runtime_min=90, description="전석 60,000원", source="KOPIS")
        chunks = build_chunks(activity)
        self.assertEqual(len(chunks), 1)
        self.assertEqual((chunks[0].chunk_id, chunks[0].kind), ("7-meta-0", "meta"))
        for word in ("2026.11.14", "60,000원", "만 7세 이상", "90분", "KOPIS"):
            self.assertIn(word, chunks[0].content)
        activity.update(detail_text="테스트 상세. "*150, image_text="테스트 이미지 글입니다.")
        for config in CONFIGS:
            chunks = build_chunks(SimpleNamespace(**activity), config)
            self.assertEqual(sum(c.kind == "meta" for c in chunks), 1)
            self.assertEqual(len({c.chunk_id for c in chunks}), len(chunks))
            size, overlap, header = CONFIGS[config]
            for chunk in chunks[1:]:
                self.assertEqual(chunk.content.startswith("[테스트 공연 A"), header)
                body = chunk.content.split("\n", 1)[-1] if header else chunk.content
                self.assertLessEqual(len(body), size+overlap)
            if header:
                self.assertIn("소개 이미지(AI 판독)", chunks[-1].content)


class StoreTests(unittest.TestCase):
    def test_search_filter_save_load_and_hashes(self):
        store, fake = MemoryStore(), FakeEmbedder()
        chunks = [build_chunks(dict(activity_id=i, title=title, activity_type="공연"))[0]
                  for i, title in [(1, "테스트 가족 공연"), (2, "테스트 전시")]]
        vectors = fake.embed_texts([c.title for c in chunks], "document")
        store.upsert("A", chunks, vectors)
        store.upsert("B", chunks[:1], vectors[:1])
        q = fake.embed_texts([chunks[0].title], "query")[0]
        self.assertEqual(store.search("A", q, None, 2)[0].activity_id, 1)
        self.assertAlmostEqual(store.search("A", q, [1], 2)[0].score, 1)
        self.assertEqual([h.activity_id for h in store.search("A", q, [2], 5)], [2])
        self.assertEqual(store.search("A", q, [], 5), [])
        self.assertEqual(store.count("B"), 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"index.npz"
            store.save(path)
            loaded = MemoryStore.load(path)
            self.assertEqual(loaded.existing_hashes("A"), store.existing_hashes("A"))
            self.assertEqual(loaded.search("A", q, None, 2), store.search("A", q, None, 2))
        self.assertEqual(store.delete_missing("A", 1, []), 1)
        self.assertEqual(store.count("A"), 1)
        self.assertEqual(store.count("B"), 1)
        self.assertTrue(np.allclose(np.linalg.norm(vectors, axis=1), 1))
        self.assertEqual(fake.embed_texts(["동일 글"], "query"), fake.embed_texts(["동일 글"], "query"))

    def test_pg_sql_uses_bound_config_vectors_and_ids(self):
        session = MagicMock()
        session.execute.return_value.mappings.return_value.all.return_value = [
            dict(chunk_id="1-meta-0", activity_id=1, kind="meta", content="테스트", score=.8)]
        factory = MagicMock()
        factory.return_value.__enter__.return_value = session
        store = PgStore(factory)
        hits = store.search("A", [0.1]*768, [1], 3)
        self.assertEqual(hits[0].score, .8)
        sql, params = session.execute.call_args.args
        self.assertIn("activity_id = ANY(:ids)", str(sql))
        self.assertIn("ORDER BY embedding <=> CAST(:q AS vector)", str(sql))
        self.assertEqual(params["ids"], [1])
        self.assertEqual(params["config"], "A")
        self.assertEqual(len(json.loads(params["q"])), 768)
        session.reset_mock()
        self.assertEqual(store.search("A", [0.1]*768, [], 3), [])
        session.execute.assert_not_called()


class EmbedTests(unittest.TestCase):
    def test_google_batch_prefix_content_and_retry(self):
        client = MagicMock()
        client.models.embed_content.side_effect = [errors.ClientError(429, {"error": {"message": "test"}}),
            SimpleNamespace(embeddings=[SimpleNamespace(values=[.1]*768) for _ in range(50)]),
            SimpleNamespace(embeddings=[SimpleNamespace(values=[.2]*768)])]
        settings = Settings(_env_file=None, gemini_api_key="fake")
        with patch.object(embed, "get_settings", return_value=settings), patch.object(embed.genai, "Client") as factory, patch.object(embed, "sleep") as sleep:
            factory.return_value.__enter__.return_value = client
            vectors = embed.embed_texts(["내용"]*51, "document", ["테스트 공연 A"]*51)
        self.assertEqual(len(vectors), 51)
        sleep.assert_called_once_with(20)
        options = client.models.embed_content.call_args_list[1].kwargs
        self.assertEqual(len(options["contents"]), 50)
        self.assertEqual(options["contents"][0].parts[0].text, "title: 테스트 공연 A | text: 내용")
        self.assertEqual(options["config"].output_dimensionality, 768)
        self.assertEqual(embed._inputs(["질문"], "query", None), ["task: search result | query: 질문"])

    def test_count_mismatch_and_retries_exhausted(self):
        client = MagicMock()
        settings = Settings(_env_file=None, gemini_api_key="fake")
        with patch.object(embed, "get_settings", return_value=settings), patch.object(embed.genai, "Client") as factory, patch.object(embed, "sleep") as sleep:
            factory.return_value.__enter__.return_value = client
            client.models.embed_content.return_value = SimpleNamespace(embeddings=[])
            with self.assertRaises(llm.LLMError) as ctx:
                embed.embed_texts(["글"], "document")
            self.assertEqual(ctx.exception.code, "bad_output")
            client.models.embed_content.side_effect = errors.ClientError(429, {"error": {"message": "test"}})
            with self.assertRaises(llm.LLMError) as ctx:
                embed.embed_texts(["질문"], "query")
            self.assertEqual(ctx.exception.code, "rate_limit")
            self.assertEqual(sleep.call_count, 3)
        settings.gemini_api_key = ""
        with patch.object(embed, "get_settings", return_value=settings), self.assertRaises(llm.LLMError) as ctx:
            embed.get_embedder()
        self.assertEqual(ctx.exception.code, "not_configured")


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.docs = [SourceDoc(1, {"title": "테스트 공연 A"},
            "테스트 공연 A. 기간 2026.11.14 ~ 2026-11-15. 전석 60,000원. 만 7세 이상. 러닝타임 90분.")]

    def test_normalized_quote_dates_money_age_runtime(self):
        result = verify(output('「테스트 공연 A」는 11월 14일, 60000원, 만 7세 이상, 90분입니다.',
                               quote="전석 ６０，０００원."), self.docs)
        self.assertTrue(result.grounded)
        self.assertEqual(result.dropped, [])
        self.assertEqual(norm(" Ａ,\nＢ "), "ab")

    def test_missing_facts_are_dropped(self):
        for sentence in ("가격은 70000원입니다.", "11월 16일입니다.", "2026.12.14입니다.",
                         "만 8세 이상입니다.", "100분입니다.", "출연진은 25명입니다."):
            with self.subTest(sentence=sentence):
                result = verify(output(sentence), self.docs)
                self.assertFalse(result.grounded)
                self.assertIn("자료에 없는 숫자", result.dropped[0]["reason"])
                self.assertEqual(result.kept[0].text, REFUSAL)

    def test_unknown_names_all_quote_types(self):
        for left, right in [("「", "」"), ("『", "』"), ("《", "》"), ("〈", "〉"), ("<", ">"), ('"', '"'), ("'", "'")]:
            result = verify(output(f"{left}테스트 가짜 행사{right}입니다."), self.docs)
            self.assertIn("자료에 없는 이름", result.dropped[0]["reason"])
        self.assertTrue(verify(output("〈테스트 공연 A〉입니다."), self.docs).grounded)

    def test_fake_empty_and_out_of_range_evidence(self):
        for quote in ("지어낸 인용문", "", "   "):
            self.assertFalse(verify(output("테스트 공연입니다.", quote=quote), self.docs).grounded)
        out = output("테스트 공연입니다.")
        out.evidence[0].ref = 99
        self.assertFalse(verify(out, self.docs).grounded)

    def test_refs_and_model_grounded_flag(self):
        result = verify(output("테스트 공연입니다.", refs=[0, 1, 1, 999]), self.docs)
        self.assertEqual(result.kept[0].refs, [1])
        result = verify(output("테스트 공연입니다.", refs=[999]), self.docs)
        self.assertEqual(result.dropped[0]["reason"], "출처 번호 없음")
        self.assertFalse(verify(output("테스트 공연입니다.", grounded=False), self.docs).grounded)
        self.assertFalse(verify(output(REFUSAL, refs=[]), self.docs).grounded)

    def test_compare_only_referenced_sources_and_keep_other_sentences(self):
        docs = self.docs + [SourceDoc(2, {"title": "테스트 공연 B"}, "테스트 공연 B는 70000원입니다.")]
        out = output("가격은 70000원입니다.")
        out.sentences.append(type(out.sentences[0])(text="테스트 공연은 90분입니다.", refs=[1]))
        result = verify(out, docs)
        self.assertTrue(result.grounded)
        self.assertEqual(len(result.dropped), 1)
        self.assertEqual(len(result.kept), 1)


class RagApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.settings = Settings(_env_file=None, rag_config="A", rag_min_sim=0, rag_top_k=3, collect_token="test-token")
        self.store, self.embedder = MemoryStore(), FakeEmbedder()
        self.today = date(2026, 11, 14)
        self.patches = [patch.object(ask_module, "get_settings", return_value=self.settings),
                        patch.object(ask_module, "get_store", return_value=self.store),
                        patch.object(ask_module, "get_embedder", return_value=self.embedder),
                        patch.object(ask_module, "now_kst", return_value=datetime(2026, 11, 14, 12)),
                        patch("app.routers.collect.get_settings", return_value=self.settings),
                        patch("app.routers.ai.get_settings", return_value=self.settings),
                        patch("app.ai.llm.openai.OpenAI", side_effect=AssertionError("실제 LLM 호출 금지")),
                        patch("app.ai.embed.genai.Client", side_effect=AssertionError("실제 임베딩 호출 금지"))]
        for p in self.patches:
            p.start()
        llm.cache_clear()
        guard.limiter.reset()  # 분당 한도는 테스트마다 새로 센다

    def tearDown(self):
        llm.cache_clear()
        for p in reversed(self.patches):
            p.stop()
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def row(self, **changes):
        fields = dict(title="테스트 공연 A", activity_type="공연", source="KOPIS", region="송파구", place="테스트 장소",
                      starts_at=datetime(2026, 11, 14), ends_at=datetime(2026, 11, 15, 23, 59),
                      cost="전석 60,000원", detail_text="테스트 상세 안내입니다. "*70, min_age_months=84, runtime_min=90)
        fields.update(changes)
        row = Activity(**fields)
        self.db.add(row)
        self.db.commit()
        return row

    def parsed(self, **kw):
        return ParseResponse(conditions=conditions(**kw), confidence=.92, recognized=2, server_fixes=[], meta={})

    def test_reindex_idempotent_changed_only_and_delete_missing(self):
        row = self.row()
        self.row(title="테스트 공연 B", detail_text=None)
        first = reindex(self.db, self.store, self.embedder)
        second = reindex(self.db, self.store, self.embedder)
        self.assertGreater(first["embedded"], 2)
        self.assertEqual(second["embedded"], 0)
        self.assertEqual(second["skipped_same"], first["chunks_total"])
        row.detail_text = "짧게 바뀐 테스트 글입니다."
        self.db.commit()
        third = reindex(self.db, self.store, self.embedder)
        self.assertEqual(third["embedded"], 1)
        self.assertGreater(third["deleted"], 0)
        self.assertEqual(self.store.count("A"), 3)

    def test_reindex_puts_ongoing_events_before_ended(self):
        past = self.row(title="테스트 지난 행사", ends_at=datetime(2026, 1, 1), starts_at=datetime(2026, 1, 1))
        ongoing = self.row(title="테스트 진행 공연")
        first = reindex(self.db, self.store, self.embedder, limit=1, today=self.today)
        self.assertEqual(first["activities"], 1)
        self.assertEqual({chunk.activity_id for (cfg, _), (chunk, _) in self.store._rows.items() if cfg == "A"}, {ongoing.activity_id})
        reindex(self.db, self.store, self.embedder, limit=1, offset=1, today=self.today)
        self.assertEqual({chunk.activity_id for (cfg, _), (chunk, _) in self.store._rows.items() if cfg == "A"}, {ongoing.activity_id, past.activity_id})

    def test_filters_past_region_city_age_runtime_price(self):
        paid = self.row()
        free = self.row(title="테스트 무료 전시", activity_type="전시", cost="무료", region="유성구", lat=36.3)
        past = self.row(title="테스트 지난 행사", ends_at=datetime(2026, 1, 1), starts_at=datetime(2026, 1, 1))
        unknown = self.row(title="테스트 가격 미상", cost=None, min_age_months=None, runtime_min=None)
        self.assertNotIn(past.activity_id, allowed_ids(self.db, conditions(), False, self.today))
        self.assertIsNone(allowed_ids(self.db, conditions(), True, self.today))
        self.assertEqual(allowed_ids(self.db, conditions(activity_type="전시", city="대전"), False, self.today), [free.activity_id])
        self.assertEqual(allowed_ids(self.db, conditions(region="송파구", age_months=84, max_runtime=90), False, self.today), [paid.activity_id])
        trace = {}
        ids = allowed_ids(self.db, conditions(free_only=True), False, self.today, trace=trace)
        self.assertEqual(set(ids), {free.activity_id, unknown.activity_id})
        self.assertEqual(trace["notes"], ["가격 모름 1건"])
        self.assertEqual(allowed_ids(self.db, conditions(max_cost=100000), True, self.today), [paid.activity_id, free.activity_id, past.activity_id, unknown.activity_id])
        self.assertEqual(min_cost({"cost": "R석 60,000원 S석 40,000원"}), 40000)
        self.assertEqual(min_cost({"description": "입장료 5,000원"}), 5000)
        self.assertEqual(min_cost({"cost": "무료"}), 0)
        self.assertIsNone(min_cost({}))

    def test_date_presets_and_utc_to_seoul(self):
        for day, preset, start, end in [
            ("2026-11-09", "weekend", "2026-11-14", "2026-11-15"),
            ("2026-11-14", "weekend", "2026-11-14", "2026-11-15"),
            ("2026-11-15", "weekend", "2026-11-15", "2026-11-15"),
            ("2026-11-15", "thisweek", "2026-11-15", "2026-11-15"),
            ("2026-11-09", "nextweek", "2026-11-16", "2026-11-22"),
            ("2026-11-15", "nextweek", "2026-11-16", "2026-11-22"),
            ("2026-11-14", "month", "2026-11-14", "2026-11-30"),
            ("2026-11-14", "tomorrow", "2026-11-15", "2026-11-15"),
        ]:
            low, high = date_range(preset, date.fromisoformat(day))
            self.assertEqual((str(low.date()), str(high.date())), (start, end))
            self.assertEqual(high.hour, 23)
        low, _ = date_range("today", datetime.fromisoformat("2026-11-14T16:00:00+00:00"))
        self.assertEqual(str(low.date()), "2026-11-15")

    def test_free_question_with_unknown_prices_says_price_unknown(self):
        unknown = self.row(title="테스트 가격 미상 전시", activity_type="전시", cost=None, place="테스트 미술관",
                           starts_at=datetime(2026, 11, 10), ends_at=datetime(2026, 11, 20, 23, 59))
        reindex(self.db, self.store, self.embedder)
        with patch.object(ask_module, "parse_text", return_value=self.parsed(activity_type="전시", city="서울", free_only=True)), \
             patch.object(ask_module, "allowed_ids", side_effect=lambda *a, trace=None, **k: (trace.update(price_unknown=1), [unknown.activity_id])[1]), \
             patch.object(llm, "call_structured", return_value=(output(REFUSAL), {"model": "fake-model"})):
            body = self.client.post("/ai/ask", json={"question": "서울 무료 전시 알려줘"}).json()
        texts = [s["text"] for s in body["sentences"]]
        self.assertFalse(body["noEvidence"])
        self.assertEqual(body["trace"]["reason"], "price_unknown")
        self.assertEqual(texts[0], "무료로 확인된 서울 전시는 자료에 없어요.")
        self.assertIn("가격 정보가 없는 서울 전시가 1건 있어요. 예: '테스트 가격 미상 전시'(테스트 미술관, 2026.11.10 ~ 2026.11.20).", texts[1])
        self.assertEqual(body["sentences"][1]["refs"], [1])

    def test_free_question_with_known_paid_source_keeps_refusal(self):
        paid = self.row()
        reindex(self.db, self.store, self.embedder)
        with patch.object(ask_module, "parse_text", return_value=self.parsed(free_only=True)), \
             patch.object(ask_module, "allowed_ids", side_effect=lambda *a, trace=None, **k: (trace.update(price_unknown=3), [paid.activity_id])[1]), \
             patch.object(llm, "call_structured", return_value=(output(REFUSAL), {"model": "fake-model"})):
            body = self.client.post("/ai/ask", json={"question": "무료 공연 알려줘"}).json()
        self.assertTrue(body["noEvidence"])
        self.assertEqual(body["sentences"][0]["text"], REFUSAL)

    def test_ask_normal_grouping_trace_cache_log(self):
        row = self.row(image_text="테스트 이미지 안내입니다. "*80)
        reindex(self.db, self.store, self.embedder)
        with patch.object(ask_module, "parse_text", return_value=self.parsed(activity_type="공연")), \
             patch.object(llm, "call_structured", return_value=(output('「테스트 공연 A」는 11월 14일, 60000원입니다.'),
                            {"model": "fake-model", "prompt_tokens": 20, "completion_tokens": 10})) as generate:
            response = self.client.post("/ai/ask", json={"question": "테스트 공연 A"})
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            cached = self.client.post("/ai/ask", json={"question": "테스트  공연 A"}).json()
        self.assertFalse(body["noEvidence"])
        self.assertEqual(body["sources"][0]["activity"]["activity_id"], row.activity_id)
        chunks = body["sources"][0]["chunks"]
        self.assertLessEqual(len(chunks), 3)
        self.assertEqual(sum(c["kind"] == "meta" for c in chunks), 1)
        self.assertIn("<자료 1>", generate.call_args.args[2])
        self.assertEqual(body["trace"]["tokens"]["prompt_tokens"], 20)
        self.assertEqual(set(body["trace"]["timings_ms"]), {"parse", "filter", "embed", "search", "generate", "verify"})
        self.assertTrue(cached["trace"]["cache_hit"])
        self.assertEqual(generate.call_count, 1)
        self.assertNotEqual(body["log_id"], cached["log_id"])
        logs = self.db.query(AiLog).order_by(AiLog.id).all()
        self.assertTrue(logs[-1].cache_hit)
        self.assertTrue(logs[0].grounded)

    def test_low_similarity_no_candidates_and_empty_index_skip_generation(self):
        self.row()
        reindex(self.db, self.store, self.embedder)
        self.settings.rag_min_sim = 1.1
        with patch.object(ask_module, "parse_text", return_value=self.parsed()), patch.object(llm, "call_structured") as generate:
            body = self.client.post("/ai/ask", json={"question": "전혀 다른 질문"}).json()
            self.assertEqual(body["trace"]["reason"], "low_similarity")
            self.assertTrue(body["noEvidence"])
            generate.assert_not_called()
        with patch.object(ask_module, "parse_text", return_value=self.parsed(activity_type="러닝")), \
             patch.object(ask_module, "get_embedder") as embedder, patch.object(llm, "call_structured") as generate:
            body = self.client.post("/ai/ask", json={"question": "러닝 있나요"}).json()
            self.assertEqual(body["trace"]["reason"], "no_candidates")
            embedder.assert_not_called()
            generate.assert_not_called()
        with patch.object(ask_module, "parse_text", return_value=self.parsed()), patch.object(ask_module, "get_store", return_value=MemoryStore()), patch.object(llm, "call_structured") as generate:
            body = self.client.post("/ai/ask", json={"question": "색인 없는 질문"}).json()
            self.assertEqual(body["trace"]["reason"], "no_hits")
            generate.assert_not_called()

    def test_parse_failure_past_keyword_and_verification_failure(self):
        self.row(ends_at=datetime(2026, 1, 1), starts_at=datetime(2026, 1, 1))
        reindex(self.db, self.store, self.embedder)
        with patch.object(ask_module, "parse_text", side_effect=llm.LLMError("upstream", "실패")), \
             patch.object(llm, "call_structured", return_value=(output("가격은 99999원입니다."), {"model": "fake"})):
            body = self.client.post("/ai/ask", json={"question": "지난 테스트 공연 A"}).json()
        self.assertEqual(body["trace"]["parse_error"], "upstream")
        self.assertTrue(body["noEvidence"])
        self.assertEqual(body["sentences"][0]["text"], REFUSAL)
        self.assertEqual(body["trace"]["reason"], "verification_failed")
        self.assertEqual(len(body["dropped"]), 1)
        log = self.db.get(AiLog, body["log_id"])
        self.assertFalse(log.grounded)
        self.assertEqual(log.dropped_count, 1)

    def test_reindex_auth_and_ask_validation_and_errors(self):
        self.assertEqual(self.client.post("/ai/reindex").status_code, 401)
        self.assertEqual(self.client.post("/ai/reindex?config=F", headers={"x-collect-token": "test-token"}).status_code, 422)
        self.assertEqual(self.client.post("/ai/ask", json={"question": ""}).status_code, 422)
        self.assertEqual(self.client.post("/ai/ask", json={"question": "가"*301}).status_code, 422)
        self.row()
        with patch("app.ai.embed.get_embedder", return_value=self.embedder), patch("app.ai.store.get_store", return_value=self.store):
            body = self.client.post("/ai/reindex", headers={"x-collect-token": "test-token"}).json()
        self.assertEqual(body["activities"], 1)
        with patch.object(ask_module, "parse_text", return_value=self.parsed()), patch.object(llm, "call_structured", side_effect=llm.LLMError("rate_limit", "제한", 3)):
            response = self.client.post("/ai/ask", json={"question": "테스트 공연 A"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "3")
        self.assertFalse(self.db.query(AiLog).order_by(AiLog.id.desc()).first().ok)

    def test_reindex_rounds_move_to_next_batch(self):
        first = self.row(title="테스트 첫 행사")
        second = self.row(title="테스트 다음 행사")
        headers = {"x-collect-token": "test-token"}
        with patch("app.ai.embed.get_embedder", return_value=self.embedder), patch("app.ai.store.get_store", return_value=self.store):
            one = self.client.post("/ai/reindex?limit=1&offset=0", headers=headers).json()
            self.assertEqual(one["remaining"], 1)
            self.assertIn(f"{first.activity_id}-meta-0", self.store.existing_hashes("A"))
            self.assertNotIn(f"{second.activity_id}-meta-0", self.store.existing_hashes("A"))
            two = self.client.post("/ai/reindex?limit=1&offset=1", headers=headers).json()
            self.assertEqual(two["remaining"], 0)
            self.assertIn(f"{second.activity_id}-meta-0", self.store.existing_hashes("A"))

    def test_ask_prompt_versions(self):
        for version in ("v0", "v1", "v2", "v3"):
            prompt = get_prompt("ask", version)
            self.assertEqual(prompt["temperature"], 0)
            self.assertIn("{sources}", prompt["user_template"])
