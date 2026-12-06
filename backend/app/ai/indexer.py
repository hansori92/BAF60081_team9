"""바뀐 조각만 임베딩하고 없어진 조각을 지운다."""
from app.ai import llm
from app.ai.chunking import CONFIGS, build_chunks, value
from app.ai.store import content_hash
from datetime import datetime, time

from sqlalchemy import func

from app.models import Activity, now_kst


def index_activities(activities, store, embedder, config="A", *, batch_size=50, progress=None, on_batch=None):
    if config not in CONFIGS:
        raise ValueError("청킹 설정은 A~E 중 하나여야 해요.")
    if batch_size < 1:
        raise ValueError("묶음 크기는 양수여야 해요.")
    hashes = store.existing_hashes(config)
    result = dict(activities=0, chunks_total=0, embedded=0, skipped_same=0, deleted=0)
    pending = []

    def flush():
        if not pending:
            return
        vectors = embedder.embed_texts([c.content for c in pending], "document", [c.title for c in pending])
        store.upsert(config, pending, vectors)
        llm.cache_clear()
        result["embedded"] += len(pending)
        if progress:
            progress(f"색인 {config}: {len(pending)}개 임베딩, 누적 {result['embedded']}개")
        pending.clear()
        if on_batch:
            on_batch()

    for activity in activities:
        chunks = build_chunks(activity, config)
        changed = [c for c in chunks if hashes.get(c.chunk_id) != content_hash(c.content)]
        for chunk in changed:
            pending.append(chunk)
            if len(pending) >= batch_size:
                flush()
        deleted = store.delete_missing(config, value(activity, "activity_id"), [c.chunk_id for c in chunks])
        result["deleted"] += deleted
        if deleted:
            llm.cache_clear()
        result["activities"] += 1
        result["chunks_total"] += len(chunks)
        result["skipped_same"] += len(chunks)-len(changed)
    flush()
    return result


def reindex(db, store, embedder, config="A", limit=None, activity_ids=None, *, offset=0, today=None):
    # 임베딩 하루 한도 안에서 진행 중 행사부터 색인되도록 지난 행사를 뒤로 보낸다.
    today = today or now_kst().date()
    last = func.coalesce(Activity.ends_at, Activity.starts_at)
    ended = last < datetime.combine(today, time.min)
    q = db.query(Activity).order_by(func.coalesce(ended, False), Activity.activity_id)
    if activity_ids is not None:
        q = q.filter(Activity.activity_id.in_(activity_ids))
    q = q.offset(offset)
    if limit is not None:
        q = q.limit(limit)
    return index_activities(q.all(), store, embedder, config)
