"""명세 05 회귀 검사. 사용자 러닝과 가짜 AI만 사용한다."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.ai import ask as pipeline, llm, parse
from app.ai.chunking import build_chunks
from app.ai.embed import FakeEmbedder
from app.ai.filters import allowed_ids, date_range
from app.ai.indexer import index_activities
from app.ai.prompts import get_prompt
from app.ai.schemas import AskLLMOut, ParseLLMOut
from app.ai.store import MemoryStore
from app.ai.verify import SourceDoc, norm, verify
from app.collectors.common import clip, unescape_text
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
        with patch.object(pipeline, "get_store", return_value=store), \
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
