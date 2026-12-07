"""자료 보강 테스트. 테스트용 행사와 가짜 HTTP·AI만 쓴다."""
import os
os.environ["USE_MEMORY"] = "1"

import asyncio
import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai import backfill, llm
from app.ai.schemas import ImageTextOut
from app.collectors import kopis, tourapi, culture
from app.database import Base, get_db
from app.main import app
from app.models import Activity
from app.config import get_settings
from test_detail_text import transport


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = SimpleNamespace(kopis_api_key="k", tour_api_key="t", culture_api_key="c")
        self.patches = [patch.dict(os.environ, COLLECT_TOKEN="test-token")]
        self.patches[0].start()
        get_settings.cache_clear()
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()
        self.patches[0].stop()
        get_settings.cache_clear()

    def row(self, **kw):
        fields = dict(title="테스트 공연 A", activity_type="공연", source="KOPIS", external_id="KOPIS:PF900001",
                      ends_at=datetime(2020, 1, 1))
        fields.update(kw)
        row = Activity(**fields)
        self.db.add(row)
        self.db.commit()
        return row

    def test_token_and_validation(self):
        for endpoint in ("backfill-details", "read-images"):
            self.assertEqual(self.client.post("/collect/" + endpoint).status_code, 401)
        headers = {"x-collect-token": "test-token"}
        self.assertEqual(self.client.post("/collect/backfill-details?limit=201", headers=headers).status_code, 422)
        self.assertEqual(self.client.post("/collect/read-images?limit=51", headers=headers).status_code, 422)

    def test_details_select_save_and_dry_run(self):
        row = self.row()
        self.row(external_id="KOPIS:checked", detail_checked_at=datetime.now())
        self.row(source="user", external_id=None)
        actual_client = httpx.AsyncClient
        calls = []
        with patch.object(backfill.httpx, "AsyncClient", side_effect=lambda **kw: actual_client(transport=transport(calls), **kw)):
            result = backfill.backfill_details(self.db, self.settings, dry_run=True)
            self.assertEqual((result["checked"], result["remaining"]), (1, 1))
            self.assertIsNone(row.detail_checked_at)
            result = backfill.backfill_details(self.db, self.settings)
        self.assertEqual((result["checked"], result["with_images"], result["remaining"]), (1, 1, 0))
        self.assertEqual(row.min_age_months, 30)
        self.assertEqual(row.runtime_min, 70)
        self.assertIn("서커스", row.detail_text)
        self.assertTrue(all("pblprfr/PF900001" in c.url.path for c in calls))
        body = self.client.get(f"/activities/{row.activity_id}").json()
        self.assertIn("image_text", body["detail"])

    def test_each_source_and_failure_continue(self):
        async def fetch():
            async with httpx.AsyncClient(transport=transport([])) as client:
                self.assertIn("빛 축제", (await tourapi.fetch_detail(client, "t", "TOUR:3900001"))["detail_text"])
                self.assertIn("120점", (await culture.fetch_detail(client, "c", "CULTURE:990001"))["detail_text"])
        asyncio.run(fetch())
        self.row(external_id=None, ends_at=datetime(2027, 1, 1))
        row = self.row()
        with patch.object(kopis, "fetch_detail", return_value={"detail_text": "테스트 설명", "detail_checked_at": datetime.now()}):
            result = backfill.backfill_details(self.db, self.settings)
        self.assertEqual((result["failed"], result["checked"], result["remaining"]), (1, 1, 1))
        self.assertIsNotNone(row.detail_checked_at)

    def test_images_read_unreadable_rate_limit_and_dry_run(self):
        rows = [self.row(external_id=f"KOPIS:test{i}", intro_images=json.dumps(["https://example.org/a.png"]),
                         ends_at=datetime(2030-i, 1, 1)) for i in range(4)]
        with patch.object(backfill, "download_images", return_value=[(b"image", "image/png")]), patch.object(backfill, "sleep") as sleep, \
             patch.object(llm, "call_structured", side_effect=[
                 (ImageTextOut(readable=True, text="  테스트   소개 "), {"model": "fake"}),
                 (ImageTextOut(readable=False, text=""), {"model": "fake"}),
                 llm.LLMError("rate_limit", "제한"), llm.LLMError("rate_limit", "제한")]) as call:
            self.assertEqual(backfill.read_images(self.db, dry_run=True)["remaining"], 4)
            call.assert_not_called()
            result = backfill.read_images(self.db)
        self.assertEqual((result["processed"], result["readable"], result["unreadable"], result["failed"], result["remaining"]), (2, 1, 1, 1, 2))
        self.assertTrue(result["stopped_by_rate_limit"])
        self.assertEqual(rows[0].image_text, "테스트 소개")
        self.assertIsNotNone(rows[1].image_text_at)
        self.assertIsNone(rows[2].image_text_at)
        # 호출 사이 4초 2번 + 분당 한도에 걸려 60초 쉬고 다시 시도 1번
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(call.call_count, 4)
        self.assertTrue(all(item.kwargs["fallback"] is False for item in call.call_args_list))

    def test_image_download_failure_is_not_picked_again(self):
        row = self.row(external_id="KOPIS:testfail", intro_images=json.dumps(["https://example.org/a.png"]))
        with patch.object(backfill, "download_images", return_value=[]), patch.object(llm, "call_structured") as call:
            first = backfill.read_images(self.db)
            second = backfill.read_images(self.db)
        self.assertEqual((first["failed"], first["remaining"]), (1, 0))
        self.assertEqual(second["failed"], 0)
        self.assertIsNotNone(row.image_text_at)
        self.assertIsNone(row.image_text)
        call.assert_not_called()

    def test_download_checks_type_size_and_count(self):
        def handler(req):
            if req.url.path == "/large":
                return httpx.Response(200, content=b"x" * (4*1024*1024+1), headers={"content-type": "image/png"})
            return httpx.Response(200, content=b"x", headers={"content-type": "text/html" if req.url.path == "/html" else "image/png"})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            images = backfill.download_images(client, json.dumps(["https://example.org/"+s for s in ("html", "large", "ok", "ignored")]))
        self.assertEqual(images, [(b"x", "image/png")])

    def test_multimodal_call_keeps_text_only_calls(self):
        from test_ai_core import fake_client, response
        provider = llm.Provider("test", "https://example.invalid", "test", "test", "")
        client = fake_client(response({"readable": True, "text": "테스트"}), response({"readable": False, "text": ""}))
        with patch.object(llm, "get_providers", return_value=[provider]), patch.object(llm, "make_client", return_value=client):
            llm.call_structured(ImageTextOut, "지시", "입력", temperature=0, images=[(b"abc", "image/png")])
            parts = client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
            self.assertEqual(parts[0], {"type": "text", "text": "입력"})
            self.assertEqual(parts[1]["image_url"]["url"], "data:image/png;base64,YWJj")
            llm.call_structured(ImageTextOut, "지시", "입력", temperature=0)
            self.assertEqual(client.chat.completions.create.call_args.kwargs["messages"][1]["content"], "입력")

    def test_image_text_upload(self):
        url = "/collect/image-text"
        headers = {"x-collect-token": "test-token"}
        target = self.row(intro_images='["https://x/1.jpg"]')
        done = self.row(external_id="KOPIS:done", intro_images='["https://x/2.jpg"]', image_text="원래 글")
        no_image = self.row(external_id="KOPIS:none")
        blank = self.row(external_id="KOPIS:blank", intro_images='["https://x/3.jpg"]')
        item = lambda aid, text="줄거리\n  첫 줄": {"activity_id": aid, "text": text, "model": "apple-vision-ocr"}
        body = {"items": [item(target.activity_id), item(done.activity_id), item(no_image.activity_id),
                          item(99999), item(blank.activity_id, "  ")]}
        self.assertEqual(self.client.post(url, json=body).status_code, 401)
        self.assertEqual(self.client.post(url, json={"items": []}, headers=headers).status_code, 422)

        dry = self.client.post(url, json={**body, "dry_run": True}, headers=headers).json()
        self.assertEqual((dry["saved"], dry["unreadable"], dry["skipped"]), (1, 1, 3))
        self.db.refresh(target)
        self.assertIsNone(target.image_text)

        res = self.client.post(url, json=body, headers=headers).json()
        self.assertEqual(res["reasons"], {"이미 판독함": 1, "소개 이미지 없음": 1, "없는 행사": 1})
        for row in (target, done, blank):
            self.db.refresh(row)
        self.assertEqual((target.image_text, target.image_text_model), ("줄거리 첫 줄", "apple-vision-ocr"))
        self.assertIsNotNone(target.image_text_at)
        self.assertEqual(done.image_text, "원래 글")
        # 글이 없으면 판독불가로 남겨 서버 판독이 다시 고르지 않게 한다.
        self.assertIsNone(blank.image_text)
        self.assertIsNotNone(blank.image_text_at)
        self.assertNotIn(blank.activity_id, [r.activity_id for r in backfill.image_targets(self.db)])

        again = self.client.post(url, json={"items": [item(done.activity_id, "새 글")], "overwrite": True}, headers=headers).json()
        self.assertEqual(again["saved"], 1)
        self.db.refresh(done)
        self.assertEqual(done.image_text, "새 글")
