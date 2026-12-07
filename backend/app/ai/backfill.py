"""지난 행사도 상세를 채우고, 소개 이미지의 글을 읽는다."""

import asyncio
import json
from time import sleep

import httpx
from sqlalchemy import func, or_, case

from app.ai import llm
from app.ai.prompts import get_prompt
from app.ai.schemas import ImageTextOut
from app.collectors import kopis, tourapi, culture
from app.collectors.common import CollectError
from app.models import Activity, now_kst


def detail_targets(db, source=None):
    q = db.query(Activity).filter(Activity.source != "user", Activity.detail_checked_at.is_(None))
    return q.filter(Activity.source == source) if source else q


async def _details(db, settings, limit, source, dry_run):
    q = detail_targets(db, source)
    result = dict(checked=0, with_text=0, with_images=0, failed=0, remaining=0, dry_run=dry_run, errors=[])
    rows = q.order_by(func.coalesce(Activity.ends_at, Activity.starts_at).desc().nullslast(), Activity.activity_id).limit(limit).all()
    async with httpx.AsyncClient(timeout=15) as client:
        fetcher = kopis._Fetcher(client, settings.kopis_api_key)
        for row in rows:
            try:
                if not row.external_id:
                    raise CollectError("외부 ID가 없어요.")
                prefix = row.external_id.split(":", 1)[0]
                if prefix == "KOPIS":
                    if not settings.kopis_api_key:
                        raise CollectError("KOPIS 키가 없어요.")
                    fields = await kopis.fetch_detail(client, settings.kopis_api_key, row.external_id, fetcher)
                elif prefix in {"TOUR", "CULTURE"}:
                    mod, key = (tourapi, settings.tour_api_key) if prefix == "TOUR" else (culture, settings.culture_api_key)
                    if not key:
                        raise CollectError("출처 API 키가 없어요.")
                    fields = await mod.fetch_detail(client, key, row.external_id)
                else:
                    raise CollectError("지원하지 않는 출처예요.")
                if not dry_run:
                    for name, value in fields.items():
                        setattr(row, name, value)
                    db.commit()
                result["checked"] += 1
                result["with_text"] += bool(fields.get("detail_text"))
                result["with_images"] += bool(fields.get("intro_images"))
            except Exception:
                db.rollback()
                result["failed"] += 1
                if len(result["errors"]) < 5:
                    # 외부 예외에 인증키가 들어갈 수 있어 원문은 보내지 않는다.
                    result["errors"].append({"activity_id": row.activity_id, "message": "상세 조회 또는 저장에 실패했어요."})
    result["remaining"] = q.count()
    return result


def backfill_details(db, settings, limit=40, source=None, dry_run=False):
    return asyncio.run(_details(db, settings, limit, source, dry_run))


def image_targets(db):
    return db.query(Activity).filter(
        Activity.intro_images.isnot(None), Activity.intro_images != "", Activity.intro_images != "[]",
        or_(Activity.detail_text.is_(None), func.length(Activity.detail_text) < 200),
        Activity.image_text_at.is_(None),
    )


def download_images(client, raw):
    try:
        urls = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(urls, list):
        return []
    images = []
    for url in urls[:3]:
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            continue
        try:
            # 스트림으로 읽어 큰 파일을 메모리에 전부 받지 않는다.
            with client.stream("GET", url, timeout=15) as res:
                res.raise_for_status()
                mime = res.headers.get("content-type", "").split(";")[0].strip().lower()
                if not mime.startswith("image/"):
                    continue
                data = bytearray()
                for part in res.iter_bytes():
                    data.extend(part)
                    if len(data) > 4 * 1024 * 1024:
                        break
                if 0 < len(data) <= 4 * 1024 * 1024:
                    images.append((bytes(data), mime))
        except httpx.HTTPError:
            continue
    return images


def read_images(db, limit=10, dry_run=False):
    q = image_targets(db)
    end = func.coalesce(Activity.ends_at, Activity.starts_at)
    rows = q.order_by(case((end >= now_kst(), 0), else_=1), end.desc().nullslast(), Activity.activity_id).limit(limit).all()
    result = dict(processed=0, readable=0, unreadable=0, failed=0, remaining=0,
                  stopped_by_rate_limit=False, samples=[])
    if dry_run:
        result["remaining"] = q.count()
        return result
    prompt = get_prompt("read_image", "v2")
    called = False
    with httpx.Client(follow_redirects=True, timeout=15) as client:
        for row in rows:
            try:
                images = download_images(client, row.intro_images)
                if not images:
                    # 받을 수 없는 이미지는 시도 시각을 남겨 다음 회차에 같은 행사를 또 고르지 않는다.
                    if not dry_run:
                        row.image_text_at = now_kst()
                        db.commit()
                    result["failed"] += 1
                    continue
                if called:
                    sleep(4)
                called = True
                for attempt in range(2):
                    try:
                        out, meta = llm.call_structured(ImageTextOut, prompt["system"], prompt["user_template"],
                                                        temperature=0.0, max_tokens=2500, images=images, fallback=False)
                        break
                    except llm.LLMError as exc:
                        # 이미지는 분당 한도에 빨리 걸린다. 1분 쉬고 한 번 더, 그래도 막히면 멈춘다.
                        if exc.code != "rate_limit" or attempt:
                            raise
                        sleep(60)
                text = " ".join(out.text.split())[:3000] if out.readable else ""
                row.image_text = text or None
                row.image_text_model = meta.get("model", "")[:64] or None
                row.image_text_at = now_kst()
                db.commit()
                result["processed"] += 1
                result["readable" if text else "unreadable"] += 1
                if len(result["samples"]) < 3:
                    result["samples"].append(dict(activity_id=row.activity_id, title=row.title, chars=len(text)))
            except llm.LLMError as exc:
                db.rollback()
                result["failed"] += 1
                if exc.code == "rate_limit":
                    result["stopped_by_rate_limit"] = True
                    break
            except Exception:
                db.rollback()
                result["failed"] += 1
    result["remaining"] = q.count()
    return result


def save_image_texts(db, items, overwrite=False, dry_run=False):
    """서버 밖(로컬 OCR 등)에서 읽은 소개 이미지 글을 저장한다. 한 번에 몰아 채우는 초기 적재용."""
    result = dict(saved=0, unreadable=0, skipped=0, dry_run=dry_run, reasons={})

    def skip(reason):
        result["skipped"] += 1
        result["reasons"][reason] = result["reasons"].get(reason, 0) + 1

    for item in items:
        row = db.get(Activity, item.activity_id)
        if row is None:
            skip("없는 행사")
            continue
        if not row.intro_images or row.intro_images == "[]":
            skip("소개 이미지 없음")
            continue
        if row.image_text and not overwrite:
            skip("이미 판독함")
            continue
        # 서버 판독(read_images)과 같은 규칙: 공백 정리, 최대 3000자, 글이 없으면 판독불가로 남긴다.
        text = " ".join(item.text.split())[:3000]
        result["saved" if text else "unreadable"] += 1
        if dry_run:
            continue
        row.image_text = text or None
        row.image_text_model = item.model
        row.image_text_at = now_kst()
    if not dry_run:
        db.commit()
    return result
