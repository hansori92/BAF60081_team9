"""명세 05 회귀 검사. 사용자 러닝과 가짜 AI만 사용한다."""
import os

# 이 파일은 테스트 중 가장 먼저 실행된다. app을 불러오기 전에 메모리 DB로 정해 두지 않으면
# backend/.env의 실제 Supabase 주소로 연결돼 테스트 데이터가 운영 DB에 들어간다 (2026-12-10 사고).
os.environ["USE_MEMORY"] = "1"

import unittest  # noqa: E402
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.ai import ask as pipeline, embed, llm, parse
from app.ai.chunking import build_chunks
from app.ai.embed import FakeEmbedder
from app.ai.filters import allowed_ids, date_range
from app.ai.indexer import index_activities
from app.ai.prompts import get_prompt
from app.ai.schemas import AskLLMOut, ParseLLMOut, ParseResponse
from app.ai.store import MemoryStore
from app.ai.verify import SourceDoc, norm, verify
from app.collectors.common import clip, unescape_text
from app.config import Settings
from app.database import Base
from app.models import Activity


def conditions(**changes):
    return ParseLLMOut(**dict(dict(city=None, region=None, activity_type=None, date_preset=None), **changes))


def output(text, quote, ref=1):
    return AskLLMOut(sentences=[dict(text=text, refs=[ref])], grounded=True,
                     evidence=[dict(ref=ref, quote=quote)])


class AnswerFixTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.today = date(2026, 12, 6)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        self.addCleanup(llm.cache_clear)
        llm.cache_clear()

    def row(self, title="사용자 주말 러닝", start="2026-12-12", end="2026-12-13"):
        row = Activity(title=title, source="user", activity_type="러닝", place="사용자 집결 장소",
                       starts_at=datetime.fromisoformat(start),
                       ends_at=datetime.fromisoformat(end) + timedelta(hours=23, minutes=59))
        self.db.add(row)
        self.db.commit()
        return row

    def test_html_decoded_before_chunking_for_all_fields(self):
        activity = dict(activity_id=1, title="사용자 &amp;ndash; 러닝", place="&lt;집결 장소&gt;",
                        description="가족 &amp;amp; 안내", detail_text="상세 &amp;lt;안내&amp;gt;",
                        image_text="이미지 &amp;ndash; 안내", activity_type="러닝")
        chunks = build_chunks(activity)
        self.assertTrue(all(c.title == "사용자 – 러닝" for c in chunks))
        self.assertIn("<집결 장소>", chunks[0].content)
        self.assertIn("가족 & 안내", chunks[0].content)
        self.assertIn("상세 <안내>", chunks[1].content)
        self.assertIn("이미지 – 안내", chunks[2].content)
        self.assertEqual(activity["title"], "사용자 &amp;ndash; 러닝")
        self.assertEqual(unescape_text("&amp;amp;ndash;"), "&ndash;")

    def test_decoded_quote_and_name_pass_verification(self):
        title = "사용자 &amp;ndash; 러닝"
        docs = [SourceDoc(1, {"title": title}, f"행사명: {title}")]
        checked = verify(output('「사용자 – 러닝」입니다.', "사용자 – 러닝"), docs)
        self.assertTrue(checked.grounded)
        self.assertEqual(checked.dropped, [])
        self.assertEqual(norm("&amp;lt;러닝&amp;gt;"), norm("<러닝>"))

    def test_hedged_refusal_becomes_fixed_refusal(self):
        docs = [SourceDoc(1, {"title": "사용자 러닝"}, "행사명: 사용자 러닝 | 장소: 한빛탑 광장")]
        checked = verify(output("사용자 러닝의 가격 정보는 자료에서 확인할 수 없습니다.", "행사명: 사용자 러닝"), docs)
        self.assertFalse(checked.grounded)
        self.assertEqual([s.text for s in checked.kept], ["제공된 자료에서 확인할 수 없어요."])
        self.assertEqual(checked.dropped[0]["reason"], "돌려 말한 거절")
        # v5 실측: 자료의 '가격 정보 없음'을 그대로 옮겨 답한 경우도 거절로 본다.
        checked = verify(output("가격은 자료에 가격 정보 없음으로 안내되어 있습니다.", "행사명: 사용자 러닝"), docs)
        self.assertFalse(checked.grounded)
        mixed = AskLLMOut(sentences=[dict(text="장소는 한빛탑 광장입니다.", refs=[1]),
                                     dict(text="가격 정보는 나와 있지 않습니다.", refs=[1])],
                          grounded=True, evidence=[dict(ref=1, quote="장소: 한빛탑 광장")])
        checked = verify(mixed, docs)
        self.assertTrue(checked.grounded)
        self.assertEqual([s.text for s in checked.kept], ["장소는 한빛탑 광장입니다."])

    def test_free_claim_without_source_is_dropped(self):
        # 12/10 로컬 모델 실측(q27): 입장료가 자료에 없는데 "무료이며 입장료 정보는 없습니다"가 검증을 통과했다.
        docs = [SourceDoc(1, {"title": "테스트 전시"}, "행사명: 테스트 전시 | 기간: 2026.07.24 ~ 2026.12.06 | 가격: 가격 정보 없음")]
        mixed = AskLLMOut(sentences=[dict(text="테스트 전시는 2026.07.24 ~ 2026.12.06에 열립니다.", refs=[1]),
                                     dict(text="테스트 전시는 무료로 볼 수 있습니다.", refs=[1])],
                          grounded=True, evidence=[dict(ref=1, quote="기간: 2026.07.24 ~ 2026.12.06")])
        checked = verify(mixed, docs)
        self.assertEqual([s.text for s in checked.kept], ["테스트 전시는 2026.07.24 ~ 2026.12.06에 열립니다."])
        self.assertEqual(checked.dropped[0]["reason"], "자료에 없는 '무료'")
        # '정보는 없습니다'처럼 돌려 말한 거절도 거른다.
        checked = verify(output("테스트 전시는 무료이며 입장료 정보는 없습니다.", "행사명: 테스트 전시"), docs)
        self.assertFalse(checked.grounded)
        # 자료에 무료 근거가 있으면 그대로 둔다.
        free = [SourceDoc(1, {"title": "무료 공연"}, "행사명: 무료 공연 | 가격: 전석무료")]
        checked = verify(output("무료 공연은 전석 무료입니다.", "가격: 전석무료"), free)
        self.assertTrue(checked.grounded)
        self.assertEqual(checked.dropped, [])
        # 제3자 검토(codex)에서 찾은 오판 3가지는 정상 답변으로 남아야 한다.
        paid = [SourceDoc(1, {"title": "유료 공연"}, "행사명: 유료 공연 | 가격: 전석 20,000원")]
        for text in ("유료 공연은 무료가 아니라 전석 20,000원입니다.", "유료 공연은 무료는 아니고 전석 20,000원입니다."):
            checked = verify(output(text, "가격: 전석 20,000원"), paid)
            self.assertTrue(checked.grounded, text)
        slang = [SourceDoc(1, {"title": "동네 공연"}, "행사명: 동네 공연 | 가격: 공짜")]
        self.assertTrue(verify(output("동네 공연은 무료입니다.", "가격: 공짜"), slang).grounded)
        # 축제는 가격 칸이 비고 소개글에 '입장료 없음'처럼 적는 경우가 많다. 이런 표현도 무료 근거로 인정한다.
        for source in ("행사명: 겨울 축제 | 가격: 가격 정보 없음\n입장료 없음, 누구나 참여", "행사명: 겨울 축제\n관람료는 없습니다.",
                       "행사명: 겨울 축제\n별도 참가비 없이 현장 참여", "행사명: 겨울 축제\n입장료: 없음"):
            festival = [SourceDoc(1, {"title": "겨울 축제"}, source)]
            self.assertTrue(verify(output("겨울 축제는 무료로 즐길 수 있어요.", "겨울 축제"), festival).grounded, source)
        # '가격 정보 없음', '입장료 정보 없음'은 무료 근거가 아니다.
        for source in ("행사명: 겨울 축제 | 가격: 가격 정보 없음", "행사명: 겨울 축제\n입장료 정보 없음"):
            festival = [SourceDoc(1, {"title": "겨울 축제"}, source)]
            checked = verify(output("겨울 축제는 무료로 즐길 수 있어요.", "겨울 축제"), festival)
            self.assertFalse(checked.grounded, source)
        privacy = [SourceDoc(1, {"title": "사용자 러닝"}, "행사명: 사용자 러닝 | 사전 제출할 개인정보는 없으며 현장에서 바로 참여합니다.")]
        checked = verify(output("사용자 러닝은 사전 제출할 개인정보는 없으며 현장에서 바로 참여합니다.", "사전 제출할 개인정보는 없으며"), privacy)
        self.assertTrue(checked.grounded)

    def test_ask_prompt_v5_keeps_v4_rules_and_adds_condition_and_refusal_rules(self):
        v4, v5 = get_prompt("ask", "v4")["system"], get_prompt("ask", "v5")["system"]
        self.assertIn("질문에 건 조건", v5)
        self.assertIn("돌려 말하거나", v5)
        self.assertNotIn("질문에 건 조건", v4)

    def test_collector_decodes_only_title_and_place_before_clipping(self):
        self.assertEqual(clip("사용자 &amp;ndash; 러닝", "title"), "사용자 – 러닝")
        self.assertEqual(clip("&lt;입구&gt;", "place"), "<입구>")
        self.assertEqual(clip("&lt;안내&gt;", "cost"), "&lt;안내&gt;")
        self.assertEqual(clip("&ndash;" * 255, "title"), "–" * 255)

    def test_nextweekend_monday_saturday_sunday_and_year_boundary(self):
        for today, start, end in [
            ("2026-12-06", "2026-12-12", "2026-12-13"),
            ("2026-12-07", "2026-12-19", "2026-12-20"),
            ("2026-12-12", "2026-12-19", "2026-12-20"),
            ("2026-12-13", "2026-12-19", "2026-12-20"),
            ("2026-12-27", "2027-01-02", "2027-01-03"),
        ]:
            with self.subTest(today=today):
                low, high = date_range("nextweekend", date.fromisoformat(today))
                self.assertEqual((low.date().isoformat(), high.date().isoformat()), (start, end))
                self.assertEqual(high.hour, 23)

    def test_explicit_overlap_boundaries_and_one_sided_ranges(self):
        before = self.row("사용자 이전 러닝", "2026-12-10", "2026-12-19")
        first = self.row("사용자 시작일 러닝", "2026-12-19", "2026-12-20")
        last = self.row("사용자 종료일 러닝", "2026-12-22", "2026-12-23")
        after = self.row("사용자 이후 러닝", "2026-12-23", "2026-12-24")
        c = conditions(date_from="2026-12-20", date_to="2026-12-22")
        self.assertEqual(set(allowed_ids(self.db, c, True, self.today)), {first.activity_id, last.activity_id})
        c.date_from = None
        self.assertEqual(set(allowed_ids(self.db, c, True, self.today)), {before.activity_id, first.activity_id, last.activity_id})
        c.date_from, c.date_to = "2026-12-23", None
        self.assertEqual(set(allowed_ids(self.db, c, True, self.today)), {last.activity_id, after.activity_id})
        c = conditions(date_preset="nextweekend")
        weekend = self.row()
        self.assertEqual(set(allowed_ids(self.db, c, False, self.today)), {before.activity_id, weekend.activity_id})

    def parsed(self, **changes):
        with patch.object(llm, "call_structured", return_value=(conditions(**changes), {})):
            return parse.parse_text("날짜 조건 확인", "v3", today=self.today)

    def test_invalid_date_formats_and_impossible_dates_are_removed(self):
        for raw in ("2026/12/20", "2026-2-03", "2026-02-30", "20261220", "", "2026-12-20T00:00:00"):
            with self.subTest(raw=raw):
                llm.cache_clear()
                result = self.parsed(date_from=raw, date_to=raw)
                self.assertIsNone(result.conditions.date_from)
                self.assertIsNone(result.conditions.date_to)
                self.assertEqual(len(result.server_fixes), 2)
                self.assertEqual(result.recognized, 0)

    def test_reverse_dates_prefer_explicit_range_and_count_date_group(self):
        result = self.parsed(date_from="2026-12-22", date_to="2026-12-20", date_preset="weekend")
        self.assertEqual((result.conditions.date_from, result.conditions.date_to), ("2026-12-20", "2026-12-22"))
        self.assertIsNone(result.conditions.date_preset)
        self.assertEqual((result.recognized, result.confidence), (1, 0.7))
        self.assertEqual(len(result.server_fixes), 2)

    def test_dates_over_one_year_away_are_removed_and_boundary_kept(self):
        for raw, kept in (("2027-12-07", False), ("2025-12-05", False),
                          ("2027-12-06", True), ("2025-12-06", True)):
            llm.cache_clear()
            result = self.parsed(date_from=raw)
            self.assertEqual(result.conditions.date_from, raw if kept else None)
            self.assertEqual(bool(result.server_fixes), not kept)
        self.today = date(2028, 2, 29)
        llm.cache_clear()
        self.assertEqual(self.parsed(date_from="2029-02-28").conditions.date_from, "2029-02-28")

    def test_prompt_has_same_date_as_filter_and_cache_changes_with_date(self):
        for version in ("v1", "v2", "v3"):
            with patch.object(llm, "call_structured", side_effect=lambda *a, **k: (conditions(), {})) as call:
                parse.parse_text("주말 러닝", version, today=self.today)
                parse.parse_text("주말 러닝", version, today=self.today)
                parse.parse_text("주말 러닝", version, today=self.today + timedelta(days=1))
            self.assertEqual(call.call_count, 2)
            self.assertTrue(call.call_args_list[0].args[2].startswith("오늘: 2026-12-06 (일)\n"))
            self.assertTrue(call.call_args_list[1].args[2].startswith("오늘: 2026-12-07 (월)\n"))
            rules = get_prompt("parse", version)["system"]
            for token in ("nextweekend", "date_from/date_to", "전체관람가", "영유아", "가족", "N개월"):
                self.assertIn(token, rules)
        self.assertIn('"age_months":84', get_prompt("parse", "v2")["system"])

    def test_unquoted_other_title_is_dropped_but_source_and_short_names_pass(self):
        title = "사용자 주말 러닝"
        docs = [SourceDoc(1, {"title": title}, title)]
        others = [title + " [서울 금천]", "사용자 야간 러닝 [서울 금천]", "짧은 러닝 [서울]"]
        checked = verify(output("사용자 야간 러닝도 참여할 수 있어요.", title), docs, others)
        self.assertFalse(checked.grounded)
        self.assertEqual(checked.dropped[0]["reason"], "출처에 없는 행사 '사용자 야간 러닝 [서울 금천]'")
        self.assertTrue(verify(output(title + "입니다.", title), docs, others).grounded)
        self.assertTrue(verify(output("짧은 러닝도 있어요.", title), docs, others).grounded)
        self.assertTrue(verify(output("DB에도 없는 새 이름입니다.", title), docs, others).grounded)

    def test_active_titles_cached_per_database_and_date(self):
        current = self.row()
        self.row("사용자 지난 러닝", "2026-12-01", "2026-12-05")
        queries = []
        event.listen(self.engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        self.assertEqual(pipeline.active_titles(self.db, self.today), [current.title])
        first_count = len(queries)
        pipeline.active_titles(self.db, self.today)
        self.assertEqual(len(queries), first_count)
        pipeline.active_titles(self.db, self.today + timedelta(days=1))
        self.assertGreater(len(queries), first_count)
        with patch.object(pipeline, "perf_counter", return_value=10**12):
            pipeline.active_titles(self.db, self.today)
        self.assertGreater(len(queries), first_count + 1)

    def test_ask_passes_date_checks_other_titles_and_decodes_source_without_db_update(self):
        source = self.row("사용자 &amp;ndash; 러닝")
        other = self.row("사용자 야간 러닝")
        store, embedder = MemoryStore(), FakeEmbedder()
        index_activities([source], store, embedder, config="A")
        # 운영 기본값(C·0.65)이 아니라 색인과 같은 설정 A·기준 0으로 검색한다.
        settings = Settings(_env_file=None, rag_config="A", rag_min_sim=0)
        with patch.object(pipeline, "get_settings", return_value=settings), \
             patch.object(pipeline, "get_store", return_value=store), \
             patch.object(pipeline, "get_embedder", return_value=embedder), \
             patch.object(llm, "call_structured", side_effect=[
                 (conditions(date_preset="nextweekend"), {}),
                 (output(other.title + "도 함께해요.", "사용자 – 러닝"), {}),
             ]) as generate:
            result = pipeline.ask(self.db, "다음 주말 러닝", today=self.today)
        self.assertTrue(generate.call_args_list[0].args[2].startswith("오늘: 2026-12-06 (일)"))
        self.assertTrue(result["noEvidence"])
        self.assertIn("출처에 없는 행사", result["dropped"][0]["reason"])
        self.assertEqual(result["sources"][0]["activity"]["title"], "사용자 – 러닝")
        self.db.refresh(source)
        self.assertEqual(source.title, "사용자 &amp;ndash; 러닝")


    def test_ask_schema_accepts_five_sentences_but_rejects_six(self):
        from pydantic import ValidationError
        sentence = dict(text="자료에 있는 안내입니다.", refs=[1])
        self.assertEqual(len(AskLLMOut(sentences=[sentence]*5, grounded=True, evidence=[]).sentences), 5)
        with self.assertRaises(ValidationError):
            AskLLMOut(sentences=[sentence]*6, grounded=True, evidence=[])

    def test_money_requires_same_amount_with_won_unit(self):
        for source, sentence, expected in [
            ("가격 30,000원 / 러닝타임 90분", "관람료는 90원입니다.", False),
            ("가격 30,000원", "관람료는 3만원입니다.", True),
            ("가격 3만원", "관람료는 30,000원입니다.", True),
            ("가격 2만 5천 원", "관람료는 25000원입니다.", True),
            ("가격 1.5만원", "관람료는 15,000원입니다.", True),
        ]:
            with self.subTest(source=source, sentence=sentence):
                docs = [SourceDoc(1, {"title": "테스트 행사"}, source)]
                self.assertEqual(verify(output(sentence, source), docs).grounded, expected)

    def test_full_date_checks_year_and_only_bare_short_date_allows_other_year(self):
        for source, sentence, expected in [
            ("2026.12.15", "2027년 12월 15일입니다.", False),
            ("2026년 12월 15일", "2027년 12월 15일입니다.", False),
            ("2026.12.15", "2026년 12월 15일입니다.", True),
            ("2026.12.15", "12월 15일입니다.", True),
            ("12월 15일", "2027년 12월 15일입니다.", True),
            ("2026년 12월 15일 / 별도 안내 12월 15일", "2027년 12월 15일입니다.", True),
            ("2026.12.15 / 2027.12.16", "2027년 12월 15일입니다.", False),
        ]:
            with self.subTest(source=source, sentence=sentence):
                docs = [SourceDoc(1, {"title": "테스트 행사"}, source)]
                self.assertEqual(verify(output(sentence, source), docs).grounded, expected)

    def test_other_title_substring_and_name_in_raw_source_are_allowed(self):
        title = "유니버설발레단, 호두까기인형 [대전]"
        other = "호두까기인형 [서울 노원]"
        docs = [SourceDoc(1, {"title": title}, title)]
        self.assertTrue(verify(output(f"「{title}」은 공연입니다.", title), docs, [other]).grounded)
        raw = "사용자 낮 러닝 안내 / 사용자 야간 러닝도 소개해요."
        docs = [SourceDoc(1, {"title": "사용자 낮 러닝"}, raw)]
        self.assertTrue(verify(output("사용자 야간 러닝도 소개해요.", raw), docs,
                               ["사용자 야간 러닝 [서울]"]).grounded)

    def test_question_numbers_and_man_won_are_allowed(self):
        docs = [SourceDoc(1, {"title": "테스트 행사"}, "테스트 행사 안내")]
        for question, sentence in [
            ("5살 아이랑 볼 공연", "5살 아이와 함께 볼 수 있는 공연입니다."),
            ("3만원으로 볼 공연", "30000원 예산으로 찾아본 공연입니다."),
            ("30,000원으로 볼 공연", "3만원 예산으로 찾아본 공연입니다."),
        ]:
            with self.subTest(question=question):
                out = output(sentence, "테스트 행사 안내")
                self.assertFalse(verify(out, docs).grounded)
                self.assertTrue(verify(out, docs, question=question).grounded)
        self.assertFalse(verify(output("6살 아이와 볼 공연입니다.", "테스트 행사 안내"), docs,
                                question="5살 아이랑 볼 공연").grounded)

    def ask_twice(self, out, *, parse_error=False, question="사용자 주말 러닝", empty_store=False):
        row = self.row()
        store, fake = MemoryStore(), FakeEmbedder()
        if not empty_store:
            index_activities([row], store, fake, config="A")
        parsed = ParseResponse(conditions=conditions(), confidence=.35, recognized=0, server_fixes=[], meta={})
        settings = Settings(_env_file=None, rag_config="A", rag_min_sim=0)
        with patch.object(pipeline, "get_settings", return_value=settings), \
             patch.object(pipeline, "parse_text", side_effect=llm.LLMError("upstream", "조건 추출 실패") if parse_error else None,
                          return_value=parsed) as parse_call, \
             patch.object(pipeline, "get_embedder", return_value=fake) as factory, \
             patch.object(pipeline, "get_store", return_value=store), \
             patch.object(llm, "call_structured", return_value=(out, {})) as generate:
            results = [pipeline.ask(self.db, question, today=self.today) for _ in range(2)]
        return results, parse_call, factory, generate

    def test_parse_failure_answers_and_refusals_are_not_cached(self):
        for empty_store in (False, True):
            with self.subTest(empty_store=empty_store):
                results, parsed, _, _ = self.ask_twice(
                    output("사용자 주말 러닝입니다.", "사용자 주말 러닝"),
                    parse_error=True, empty_store=empty_store)
                self.assertEqual(parsed.call_count, 2)
                self.assertTrue(all("parse_error" in result["trace"] for result in results))
                self.assertTrue(all(not result["trace"]["cache_hit"] for result in results))
                self.assertEqual(results[0]["noEvidence"], empty_store)

    def test_verification_failure_is_not_cached(self):
        results, _, _, generate = self.ask_twice(output("가격은 99999원입니다.", "사용자 주말 러닝"))
        self.assertEqual(generate.call_count, 2)
        self.assertTrue(all(result["trace"]["reason"] == "verification_failed" for result in results))
        self.assertTrue(all(not result["trace"]["cache_hit"] for result in results))

    def test_normal_refusal_and_answer_are_cached_and_question_reaches_verifier(self):
        for out, no_evidence in [
            (output("5살 아이와 볼 수 있는 사용자 주말 러닝입니다.", "사용자 주말 러닝"), False),
            (AskLLMOut(sentences=[dict(text="제공된 자료에서 확인할 수 없어요.", refs=[])],
                       grounded=False, evidence=[]), True),
        ]:
            llm.cache_clear()
            with self.subTest(no_evidence=no_evidence):
                results, parsed, factory, generate = self.ask_twice(out, question="5살 아이랑 사용자 주말 러닝")
                self.assertEqual(results[0]["noEvidence"], no_evidence)
                self.assertTrue(results[1]["trace"]["cache_hit"])
                self.assertEqual((parsed.call_count, generate.call_count), (1, 1))
                factory.assert_called_once_with(retry_delays=(3,))

    def test_question_embedding_waits_only_three_seconds_and_index_keeps_long_retries(self):
        from google.genai import errors
        self.row()
        settings = Settings(_env_file=None, gemini_api_key="fake")
        parsed = ParseResponse(conditions=conditions(), confidence=.35, recognized=0, server_fixes=[], meta={})
        client = MagicMock()
        client.models.embed_content.side_effect = errors.ClientError(429, {"error": {"message": "요청 한도"}})
        with patch.object(embed, "get_settings", return_value=settings), \
             patch.object(embed.genai, "Client") as factory, patch.object(embed, "sleep") as sleep, \
             patch.object(pipeline, "parse_text", return_value=parsed):
            factory.return_value.__enter__.return_value = client
            with self.assertRaises(llm.LLMError) as error:
                pipeline.ask(self.db, "질문 임베딩 대기 확인", today=self.today)
            self.assertEqual(error.exception.code, "rate_limit")
            sleep.assert_called_once_with(3)
            self.assertEqual(client.models.embed_content.call_count, 2)
            sleep.reset_mock()
            client.models.embed_content.reset_mock()
            with self.assertRaises(llm.LLMError):
                index_activities(self.db.query(Activity).all(), MemoryStore(), embed.get_embedder())
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [20, 20, 20])
            self.assertEqual(client.models.embed_content.call_count, 4)

    def test_all_past_keywords_include_ended_events(self):
        self.row(start="2026-12-01", end="2026-12-02")
        parsed = ParseResponse(conditions=conditions(), confidence=.35, recognized=0, server_fixes=[], meta={})
        with patch.object(pipeline, "parse_text", return_value=parsed), \
             patch.object(pipeline, "get_embedder", return_value=FakeEmbedder()), \
             patch.object(pipeline, "get_store", return_value=MemoryStore()):
            for keyword in ("예전", "지난", "작년", "과거", "했었", "끝난", "열렸던", "열렸어", "했던", "였어"):
                with self.subTest(keyword=keyword):
                    result = pipeline.ask(self.db, f"사용자 러닝 {keyword}", today=self.today)
                    self.assertEqual(result["trace"]["candidates"], 1)
                    self.assertEqual(result["trace"]["reason"], "no_hits")
