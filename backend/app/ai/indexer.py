"""바뀐 조각만 임베딩하고 없어진 조각을 지운다."""
from app.ai import llm
from app.ai.chunking import CONFIGS, build_chunks, value
from app.ai.store import content_hash
from app.models import Activity


def index_activities(activities, store, embedder, config="A"):
    if config not in CONFIGS:
        raise ValueError("청킹 설정은 A~E 중 하나여야 해요.")
    hashes = store.existing_hashes(config)
    result = dict(activities=0, chunks_total=0, embedded=0, skipped_same=0, deleted=0)
    for activity in activities:
        chunks = build_chunks(activity, config)
        changed = [c for c in chunks if hashes.get(c.chunk_id) != content_hash(c.content)]
        if changed:
            vectors = embedder.embed_texts([c.content for c in changed], "document", [c.title for c in changed])
            store.upsert(config, changed, vectors)
            llm.cache_clear()
        deleted = store.delete_missing(config, value(activity, "activity_id"), [c.chunk_id for c in chunks])
        result["deleted"] += deleted
        if deleted:
            llm.cache_clear()
        result["activities"] += 1
        result["chunks_total"] += len(chunks)
        result["embedded"] += len(changed)
        result["skipped_same"] += len(chunks)-len(changed)
    return result


def reindex(db, store, embedder, config="A", limit=None, activity_ids=None, *, offset=0):
    q = db.query(Activity).order_by(Activity.activity_id)
    if activity_ids is not None:
        q = q.filter(Activity.activity_id.in_(activity_ids))
    q = q.offset(offset)
    if limit is not None:
        q = q.limit(limit)
    return index_activities(q.all(), store, embedder, config)
