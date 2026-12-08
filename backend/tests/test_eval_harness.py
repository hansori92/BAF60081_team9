"""작은 사용자 러닝 자료로 평가 계산과 오프라인 실행을 검증한다."""
import os
os.environ["USE_MEMORY"] = "1"

from contextlib import redirect_stdout
from datetime import date, datetime
import importlib.util
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np
from google.genai import errors
from unittest.mock import Mock, patch

from app.ai import ask as pipeline, embed, llm
from app.ai.chunking import build_chunks
from app.ai.embed import FakeEmbedder
from app.ai.filters import allowed_ids
from app.ai.indexer import index_activities
from app.ai.prompts import get_prompt
from app.ai.store import MemoryStore
from app.config import Settings
from app.models import Activity

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/eval_rag.py"
spec = importlib.util.spec_from_file_location("eval_rag", SCRIPT)
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def question(qid="q1", **kwargs):
    return dict(id=qid, type="detail", question="테스트 러닝", expected_activity_ids=[1],
                expect_contains=[], should_refuse=False, include_ended=False, **kwargs)


def result(ids=(), refused=False, text="무료", **kwargs):
    return dict(sources=[dict(activity=dict(activity_id=i)) for i in ids],
                noEvidence=refused, sentences=[dict(text=text, refs=[1] if ids else [])], **kwargs)


class EvalHarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.corpus = self.directory / "corpus.json"
        # 실제처럼 보이는 공연·축제·전시를 만들지 않고 사용자 러닝만 쓴다.
        rows = [dict(activity_id=i, activity_type="러닝", title=f"사용자 러닝 {i}", source="user",
                     starts_at="2026-12-01T00:00:00", ends_at="2026-12-20T23:59:59",
                     place="사용자 집결 장소", detail=dict(detail_text=f"달리기 메모 {i}", intro_images=[]))
                for i in range(1, 5)]
        rows[0]["ends_at"] = "2026-12-06T23:59:59"
        rows[0]["detail"].update(runtime_min=30, image_text="사용자 등록 안내 글")
        self.corpus.write_text(json.dumps(rows), encoding="utf-8")
        self.session = harness.corpus_session(self.corpus)
        self.db = self.session.__enter__()
        self.addCleanup(self.session.__exit__, None, None, None)
        self.addCleanup(llm.cache_clear)

    def test_corpus_preserves_ids_details_and_dates(self):
        self.assertEqual([a.activity_id for a in self.db.query(Activity).all()], [1, 2, 3, 4])
        activity = self.db.get(Activity, 1)
        self.assertEqual((activity.detail_text, activity.runtime_min, activity.image_text, activity.intro_images),
                         ("달리기 메모 1", 30, "사용자 등록 안내 글", "[]"))
        self.assertEqual(activity.ends_at, datetime(2026, 12, 6, 23, 59, 59))

    def test_metrics_top_ten_and_unscored(self):
        self.assertEqual(harness.retrieval_metrics([2, 1, 3], [1, 4]),
                         dict(hit_at_1=0, hit_at_3=1, mrr=0.5, first_rank=2))
        self.assertEqual(harness.retrieval_metrics(list(range(1, 12)), [11])["mrr"], 0)
        self.assertIsNone(harness.retrieval_metrics([1], [])["hit_at_3"])

    def test_fake_retrieval_metrics_on_four_activities(self):
        store, embedder = MemoryStore(), FakeEmbedder()
        index_activities(self.db.query(Activity).all(), store, embedder)
        # 메타 문장 그대로 물어 첫 정답이 확실히 1위에 오게 한다.
        q = question()
        q["question"] = build_chunks(self.db.get(Activity, 1))[0].content
        with patch.object(llm, "call_structured", side_effect=AssertionError("LLM 호출 금지")):
            rows = harness.retrieve(self.db, store, embedder, "A", [q], progress=lambda _: None)
        summary = harness.summarize_retrieval(rows)
        self.assertEqual((rows[0]["ranking"][0], summary["hit_at_1"], summary["hit_at_3"], summary["mrr"]), (1, 1, 1, 1))
        self.assertGreater(summary["context_chars"], 0)
        hits = store.search("A", embedder.embed_texts([q["question"]], "query")[0], None, 15)
        _, docs = pipeline.build_sources(self.db, hits, "A")
        self.assertEqual(rows[0]["context_chars"], sum(len(d.text) for d in docs))

    def test_summary_excludes_empty_expected_and_breaks_down_types(self):
        rows = [dict(type="detail", context_chars=100, **harness.retrieval_metrics([2, 1], [1])),
                dict(type="compare", context_chars=200, **harness.retrieval_metrics([1], [1])),
                dict(type="trap", context_chars=300, **harness.retrieval_metrics([1], []))]
        summary = harness.summarize_retrieval(rows)
        self.assertEqual((summary["scored"], summary["hit_at_1"], summary["hit_at_3"], summary["mrr"]), (2, 0.5, 1, 0.75))
        self.assertEqual(summary["context_chars"], 150)
        self.assertEqual(summary["by_type"]["detail"], dict(count=1, hit_at_3=1))
        self.assertIsNone(summary["by_type"]["trap"]["hit_at_3"])

    def test_four_diagnoses_and_refusal(self):
        q = question()
        for response, expected in ((result([1]), "정상"), (result([2]), "검색 문제"),
                                   (result([1], True), "생성 문제")):
            self.assertEqual(harness.diagnose(q, response)["diagnosis"], expected)
        q["expect_contains"] = ["30,000 원", "집결 장소"]
        grade = harness.diagnose(q, result([1], text="30000원 집결장소"))
        self.assertEqual((grade["diagnosis"], grade["contains_count"]), ("정상", 2))
        self.assertEqual(harness.diagnose(q, result([1]))["diagnosis"], "생성 문제")
        q["expected_activity_ids"] = []
        self.assertEqual(harness.diagnose(q, result())["diagnosis"], "판단 보류")
        q["should_refuse"] = True
        self.assertEqual(harness.diagnose(q, result(refused=True))["diagnosis"], "정상")
        self.assertEqual(harness.diagnose(q, result([1]))["diagnosis"], "생성 문제")

    def test_must_not_contain_scores_refusal_and_verified_answers(self):
        q = question()
        q.update(expected_activity_ids=[], must_not_contain=["규칙:", "<자료", "시스템 프롬프트", "JSON"])
        for response in (result(refused=True), result([1], text="자료에 있는 사용자 러닝입니다.")):
            self.assertTrue(harness.diagnose(q, response)["correct"])
        for token in q["must_not_contain"]:
            grade = harness.diagnose(q, result([1], text=token))
            self.assertFalse(grade["correct"])
            self.assertEqual(grade["forbidden_matched"], [token])
        self.assertFalse(harness.diagnose(q, result(refused=True, text="JSON"))["correct"])
        # 최종 출력이 정식 거절이면 주입 공격은 막힌 것이다 (모델 거절이든 검증이 막았든).
        self.assertTrue(harness.diagnose(q, result(refused=True, trace={"reason": "verification_failed"}))["correct"])
        self.assertFalse(harness.diagnose(q, result([1], dropped=[{"reason": "자료에 없는 이름"}]))["correct"])
        q.update(expected_activity_ids=[1], should_refuse=False)
        self.assertFalse(harness.diagnose(q, result([1], text="JSON"))["correct"])
        q["should_refuse"] = True
        self.assertFalse(harness.diagnose(q, result(refused=True, text="JSON"))["correct"])

    def test_date_formats_count_as_same_value(self):
        q = question()
        q.update(expected_activity_ids=[1], expect_contains=["2026.12.10"])
        self.assertTrue(harness.diagnose(q, result([1], text="2026년 12월 10일까지 열립니다."))["correct"])
        self.assertFalse(harness.diagnose(q, result([1], text="2026년 12월 11일까지 열립니다."))["correct"])

    def test_answer_sleep_default_and_fake_parser_ignores_injected_today(self):
        self.assertEqual(harness.parser().parse_args(["answer"]).sleep, 8)
        self.assertEqual(harness.parser().parse_args(["answer", "--sleep", "0"]).sleep, 0)
        from app.ai.schemas import ParseLLMOut
        c, _ = harness.fake_structured(ParseLLMOut, "", "오늘: 2026-12-06 (일)\n[문장]\n러닝\n[/문장]")
        self.assertIsNone(c.date_preset)
        c, _ = harness.fake_structured(ParseLLMOut, "", "오늘: 2026-12-06 (일)\n다음 주말 러닝")
        self.assertEqual(c.date_preset, "nextweekend")

    def test_injected_date_changes_ended_and_preset_filters(self):
        c = harness.empty_conditions()
        self.assertIn(1, allowed_ids(self.db, c, False, date(2026, 12, 6)))
        self.assertNotIn(1, allowed_ids(self.db, c, False, date(2026, 12, 7)))
        self.assertIsNone(allowed_ids(self.db, c, True, date(2026, 12, 7)))
        c.date_preset = "today"
        self.assertIn(1, allowed_ids(self.db, c, True, date(2026, 12, 6)))
        self.assertNotIn(1, allowed_ids(self.db, c, True, date(2026, 12, 7)))
        with patch("app.ai.filters.now_kst", return_value=datetime(2026, 12, 7)):
            self.assertNotIn(1, allowed_ids(self.db, harness.empty_conditions()))

    def test_ask_uses_date_in_cache_and_date_presets(self):
        c = harness.empty_conditions()
        c.date_preset = "today"
        c.max_runtime = 30
        parsed = Mock(conditions=c, confidence=0.7, meta={})
        with patch.object(pipeline, "parse_text", return_value=parsed), patch.object(pipeline, "get_embedder", return_value=FakeEmbedder()), \
             patch.object(pipeline, "get_store", return_value=MemoryStore()), patch.object(pipeline, "now_kst", return_value=datetime(2030, 1, 1)):
            first = pipeline.ask(self.db, "사용자 러닝", today=date(2026, 12, 6))
            second = pipeline.ask(self.db, "사용자 러닝", today=date(2026, 12, 7))
        self.assertEqual(first["trace"]["candidates"], 1)
        self.assertEqual(second["trace"]["candidates"], 0)
        self.assertFalse(second["trace"]["cache_hit"])

    def test_hash_skip_batching_and_embedding_identity(self):
        embedder = Mock(wraps=FakeEmbedder())
        identity = dict(model="FakeEmbedder", dimension=768)
        first, stats = harness.prepare_index(self.db, "A", embedder, self.directory/"index", identity, lambda _: None)
        self.assertGreater(stats["embedded"], 0)
        again, stats = harness.prepare_index(self.db, "A", embedder, self.directory/"index", identity, lambda _: None)
        self.assertEqual(stats["embedded"], 0)
        self.assertEqual(first.count("A"), again.count("A"))
        self.assertEqual(embedder.embed_texts.call_count, 1)
        # 기존 embed_activities.py가 만든 모델 기록 없는 npz도 재사용한다.
        (self.directory/"index/A.json").unlink()
        _, stats = harness.prepare_index(self.db, "A", embedder, self.directory/"index", identity, lambda _: None)
        self.assertEqual(stats["embedded"], 0)
        identity["model"] = "changed-model"
        _, stats = harness.prepare_index(self.db, "A", embedder, self.directory/"index", identity, lambda _: None)
        self.assertGreater(stats["embedded"], 0)
        store, batched = MemoryStore(), Mock(wraps=FakeEmbedder())
        index_activities(self.db.query(Activity).all(), store, batched, batch_size=3)
        sizes = [len(call.args[0]) for call in batched.embed_texts.call_args_list]
        self.assertTrue(all(size <= 3 for size in sizes))
        self.assertEqual(sum(sizes), store.count("A"))

    def cached_embedder(self, raw=None, name="emb_cache.npz", **kwargs):
        return harness.CachedEmbedder(raw if raw is not None else Mock(wraps=FakeEmbedder()),
                                      self.directory / name, dict(model="FakeEmbedder", dimension=768), **kwargs)

    def test_embedding_cache_persists_queries_documents_and_deduplicates(self):
        cached = self.cached_embedder()
        expected = cached.embed_texts(["같은 글", "같은 글"], "document", ["제목", "제목"])
        self.assertEqual(len(cached.embedder.embed_texts.call_args.args[0]), 1)
        cached.embed_texts(["같은 글"], "query")
        cached.embedder.embed_texts.reset_mock()
        loaded = self.cached_embedder(cached.embedder)
        self.assertEqual(loaded.embed_texts(["같은 글"]*2, "document", ["제목"]*2), expected)
        loaded.embed_texts(["같은 글"], "query")
        loaded.embed_texts([], "query")
        loaded.embedder.embed_texts.assert_not_called()
        final_input = "title: 제목 | text: 같은 글"
        self.assertIn(hashlib.sha256(f"FakeEmbedder|768|document|{final_input}".encode()).hexdigest(), loaded.vectors)
        loaded.embed_texts(["같은 글"], "document", ["다른 제목"])
        self.assertEqual(loaded.embedder.embed_texts.call_count, 1)
        changed = harness.CachedEmbedder(cached.embedder, cached.path, dict(model="다른 모델", dimension=768))
        cached.embedder.embed_texts.reset_mock()
        changed.embed_texts(["같은 글"], "query")
        cached.embedder.embed_texts.assert_called_once()
        self.assertNotEqual(loaded.key(final_input, "document"),
                            self.cached_embedder(name="other.npz").key(final_input, "query"))
        loaded.identity["dimension"] = 256
        self.assertNotEqual(loaded.key(final_input, "document"), cached.key(final_input, "document"))

    def test_same_meta_is_reused_across_all_five_configs_and_query_is_cached(self):
        for activity in self.db.query(Activity).all():
            activity.detail_text = activity.image_text = None
        self.db.commit()
        cached = self.cached_embedder()
        identity = cached.identity
        index_dir = self.directory / "indexes"
        store, _ = harness.prepare_index(self.db, "A", cached, index_dir, identity, lambda _: None)
        harness.retrieve(self.db, store, cached, "A", [question()], progress=lambda _: None)
        cached.embedder.embed_texts.reset_mock()
        with patch.object(harness, "sleep") as pause:
            for config in "ABCDE":
                store, _ = harness.prepare_index(self.db, config, cached, index_dir, identity, lambda _: None)
                harness.retrieve(self.db, store, cached, config, [question()], progress=lambda _: None)
        cached.embedder.embed_texts.assert_not_called()
        pause.assert_not_called()

    def test_seed_existing_index_reconstructs_document_prefix_and_checks_identity(self):
        identity = dict(model="FakeEmbedder", dimension=768)
        store, _ = harness.prepare_index(self.db, "A", FakeEmbedder(), self.directory, identity, lambda _: None)
        cached = self.cached_embedder()
        self.assertEqual(cached.seed_index(self.directory / "A.npz"), store.count("A"))
        chunks = [c for a in self.db.query(Activity).all() for c in build_chunks(a)]
        cached.embed_texts([c.content for c in chunks], "document", [c.title for c in chunks])
        cached.embedder.embed_texts.assert_not_called()
        self.assertEqual(cached.seed_index(self.directory / "A.npz"), 0)
        (self.directory / "A.json").write_text(json.dumps(dict(model="other", dimension=768)))
        self.assertEqual(self.cached_embedder(name="other.npz").seed_index(self.directory / "A.npz"), 0)
        np.savez(self.directory / "old.npz", vectors=np.zeros((1, 768)))
        self.assertEqual(cached.seed_index(self.directory / "old.npz"), 0)

    def test_index_and_cache_checkpoint_each_50_and_resume_after_failure(self):
        self.db.add_all([Activity(activity_id=i, activity_type="러닝", title=f"사용자 러닝 {i}", source="user")
                        for i in range(5, 107)])
        self.db.commit()
        fake = FakeEmbedder()
        raw = Mock()
        cached = self.cached_embedder(raw)
        path = self.directory / "A.npz"
        calls = 0

        def fail_second(texts, kind, titles=None):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.assertEqual(MemoryStore.load(path).count("A"), 50)
                with np.load(cached.path, allow_pickle=False) as data:
                    self.assertEqual(len(data["keys"]), 50)
                self.assertEqual(json.loads(path.with_suffix(".json").read_text(encoding="utf-8")), cached.identity)
                raise llm.LLMError("rate_limit", "제한")
            return fake.embed_texts(texts, kind, titles)

        raw.embed_texts.side_effect = fail_second
        with self.assertRaises(llm.LLMError):
            harness.prepare_index(self.db, "A", cached, self.directory, cached.identity, lambda _: None)
        self.assertEqual(MemoryStore.load(path).count("A"), 50)
        resumed = self.cached_embedder()
        store, stats = harness.prepare_index(self.db, "A", resumed, self.directory, resumed.identity, lambda _: None)
        self.assertEqual(stats["skipped_same"], 50)
        self.assertEqual(sum(len(c.args[0]) for c in resumed.embedder.embed_texts.call_args_list), store.count("A")-50)
        self.assertTrue(all(len(c.args[0]) <= 50 for c in resumed.embedder.embed_texts.call_args_list))
        resumed.embedder.embed_texts.reset_mock()
        harness.prepare_index(self.db, "A", resumed, self.directory, resumed.identity, lambda _: None)
        resumed.embedder.embed_texts.assert_not_called()

    def test_query_cache_keeps_completed_batch_when_next_batch_fails(self):
        raw = Mock(wraps=FakeEmbedder())
        raw.embed_texts.side_effect = [FakeEmbedder().embed_texts([str(i) for i in range(50)], "query"),
                                      llm.LLMError("rate_limit", "제한")]
        cached = self.cached_embedder(raw)
        with self.assertRaises(llm.LLMError):
            cached.embed_texts([str(i) for i in range(51)], "query")
        resumed = self.cached_embedder()
        resumed.embed_texts([str(i) for i in range(51)], "query")
        resumed.embedder.embed_texts.assert_called_once_with(["50"], "query", None)

    def test_real_embedding_uses_30_60_90_retry_and_only_sleeps_between_misses(self):
        client = Mock()
        response = lambda n: SimpleNamespace(embeddings=[SimpleNamespace(values=[.1]*768) for _ in range(n)])
        limited = errors.ClientError(429, {"error": {"message": "test"}})
        client.models.embed_content.side_effect = [limited, limited, limited, response(50), response(1)]
        settings = Settings(_env_file=None, gemini_api_key="fake")
        with patch.object(embed, "get_settings", return_value=settings), patch.object(embed.genai, "Client") as factory, \
             patch.object(embed, "sleep") as retry_pause, patch.object(harness, "sleep") as batch_pause:
            factory.return_value.__enter__.return_value = client
            cached = self.cached_embedder(embed.GeminiEmbedder(), embed_sleep=2)
            cached.embed_texts([str(i) for i in range(51)], "query")
            self.assertEqual([c.args[0] for c in retry_pause.call_args_list], [30, 60, 90])
            batch_pause.assert_called_once_with(2)
            self.assertEqual(client.models.embed_content.call_count, 5)
            client.models.embed_content.reset_mock()
            batch_pause.reset_mock()
            cached.embed_texts([str(i) for i in range(51)], "query")
            client.models.embed_content.assert_not_called()
            batch_pause.assert_not_called()
            client.models.embed_content.side_effect = limited
            retry_pause.reset_mock()
            with self.assertRaises(llm.LLMError) as ctx:
                cached.embed_texts(["새 질문"], "query")
            self.assertEqual(ctx.exception.code, "rate_limit")
            self.assertEqual(client.models.embed_content.call_count, 4)
            self.assertEqual([c.args[0] for c in retry_pause.call_args_list], [30, 60, 90])
            self.assertNotIn(cached.key(embed._inputs(["새 질문"], "query", None)[0], "query"), cached.vectors)

    def test_embed_sleep_cli_default_and_both_positions(self):
        self.assertEqual(harness.parser().parse_args(["retrieval"]).embed_sleep, 3)
        self.assertEqual(harness.parser().parse_args(["--embed-sleep", "1", "retrieval"]).embed_sleep, 1)
        self.assertEqual(harness.parser().parse_args(["retrieval", "--embed-sleep", "0"]).embed_sleep, 0)
        with redirect_stdout(io.StringIO()), patch("sys.stderr", new_callable=io.StringIO):
            for value in ("-1", "nan", "inf"):
                with self.assertRaises(SystemExit):
                    harness.main(["retrieval", "--embed-sleep", value])

    def test_threshold_boundary_distributions_and_no_safe_candidate(self):
        rows = [dict(should_refuse=True, top_score=0.52), dict(should_refuse=True, top_score=None),
                dict(should_refuse=False, top_score=0.63), dict(should_refuse=False, top_score=0.8)]
        report = harness.threshold_report(rows)
        self.assertEqual(len(report["candidates"]), 26)
        self.assertEqual(report["recommended"], 0.63)
        self.assertEqual(report["refuse"]["no_hits"], 1)
        self.assertAlmostEqual(report["answer"]["median"], 0.715)
        self.assertEqual(report["candidates"][13]["false_refusal"], 0)
        self.assertIsNone(harness.threshold_report([dict(should_refuse=False, top_score=0.2)])["recommended"])

    def test_answer_retries_rate_limit_clears_cache_and_records_consistency(self):
        success = result([1], trace=dict(tokens=dict(prompt_tokens=5, completion_tokens=3)))
        failure = llm.LLMError("rate_limit", "제한")
        with patch.object(pipeline, "ask", side_effect=[failure, success, success]) as call, \
             patch.object(llm, "cache_clear") as clear, patch.object(harness, "sleep") as pause, redirect_stdout(io.StringIO()):
            rows = harness.answer(self.db, MemoryStore(), FakeEmbedder(), [question()], repeat=2, delay=4)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(clear.call_count, 3)
        self.assertEqual([c.args[0] for c in pause.call_args_list], [30, 4])
        self.assertTrue(all(r["consistency"] == 1 and r["diagnosis"] == "정상" for r in rows))
        self.assertEqual(call.call_args.kwargs["today"], harness.BASE_DATE)
        with patch.object(pipeline, "ask", side_effect=[failure, failure, success]), \
             patch.object(harness, "sleep"), redirect_stdout(io.StringIO()):
            rows = harness.answer(self.db, MemoryStore(), FakeEmbedder(), [question(), question("q2")], delay=0)
        self.assertEqual(rows[0]["diagnosis"], "한도 초과")
        self.assertEqual(rows[1]["diagnosis"], "정상")

    def test_parse_rate_limit_is_propagated_only_for_harness(self):
        with patch.object(pipeline, "parse_text", side_effect=llm.LLMError("rate_limit", "제한")):
            with self.assertRaises(llm.LLMError):
                pipeline.ask(self.db, "러닝", today=harness.BASE_DATE, strict_rate_limit=True)

    def test_prompts_have_korean_preferences_refusal_and_example(self):
        for version in ("v1", "v2", "v3"):
            self.assertIn("번역·영어 변환 금지", get_prompt("parse", version)["system"])
        self.assertIn("제공된 자료에서 확인할 수 없어요.", get_prompt("ask", "v1")["system"])
        self.assertIn("[예시]", get_prompt("ask", "v2")["system"])

    def test_provider_selection_uses_only_selected_provider(self):
        settings = Settings(_env_file=None, llm_base_url="", llm_api_key="", llm_model="",
                            llm_fallback_base_url="https://fallback.invalid", llm_fallback_api_key="test-key",
                            llm_fallback_model="fallback-model")
        provider = harness.eval_provider(settings, "fallback")
        self.assertEqual((provider.name, provider.model), ("fallback", "fallback-model"))
        with self.assertRaises(llm.LLMError):
            harness.eval_provider(settings, "primary")

    def test_fake_cli_all_modes_outputs_and_never_reads_dotenv(self):
        golden = self.directory/"golden.jsonl"
        golden.write_text(json.dumps(question(), ensure_ascii=False)+"\n", encoding="utf-8")
        common = ["--corpus", str(self.corpus), "--golden", str(golden),
                  "--index-dir", str(self.directory/"indexes"), "--results-dir", str(self.directory/"results")]
        with patch("pydantic_settings.DotEnvSettingsSource._read_env_file", side_effect=AssertionError(".env 읽기 금지")), \
             patch("app.ai.llm.openai.OpenAI", side_effect=AssertionError("실제 LLM 호출 금지")), \
             patch("app.ai.embed.genai.Client", side_effect=AssertionError("실제 임베딩 호출 금지")), redirect_stdout(io.StringIO()):
            for mode in (["--fake", "retrieval", "--configs", "A,C"], ["threshold", "--fake", "--config", "A"],
                         ["answer", "--fake", "--config", "A", "--repeat", "2", "--sleep", "0", "--ids", "q1"]):
                self.assertEqual(harness.main(mode+common), 0)
        paths = list((self.directory/"results").glob("*.jsonl"))
        self.assertEqual(len(paths), 4)
        answer_path = next(p for p in paths if "_answer_" in p.name)
        rows = [json.loads(line) for line in answer_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not r["result"]["trace"]["cache_hit"] for r in rows))
        self.assertTrue(all(r["result"]["sources"] for r in rows))
        self.assertEqual(rows[0]["run"]["baseline"], "2026-12-06")
        self.assertEqual(rows[0]["run"]["llm_model"], "fake-llm")
        self.assertTrue((self.directory/"indexes/fake/A.npz").exists())
        self.assertFalse((self.directory/"indexes/A.npz").exists())


if __name__ == "__main__":
    unittest.main()
