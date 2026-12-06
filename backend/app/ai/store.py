"""같은 인터페이스로 PostgreSQL 또는 메모리에서 행사 조각을 검색한다."""

import hashlib
import json
from dataclasses import dataclass, asdict
from pathlib import Path
from threading import RLock

import numpy as np
from sqlalchemy import text

from app.ai.chunking import Chunk
from app.config import get_settings

TABLE = "activity_chunks_gemini_768"
SCHEMA_SQL = '-- 작은 자료집이라 HNSW 없이 정확한 코사인 거리로 검색한다.\nCREATE EXTENSION IF NOT EXISTS vector;\nCREATE TABLE IF NOT EXISTS activity_chunks_gemini_768 (\n    chunk_id text NOT NULL, config text NOT NULL,\n    activity_id integer NOT NULL REFERENCES activities(activity_id) ON DELETE CASCADE,\n    kind text NOT NULL, seq integer NOT NULL, content text NOT NULL, content_hash text NOT NULL,\n    embedding vector(768) NOT NULL, created_at timestamptz DEFAULT now(),\n    PRIMARY KEY (config, chunk_id)\n);\nCREATE INDEX IF NOT EXISTS activity_chunks_cfg_act ON activity_chunks_gemini_768 (config, activity_id);\nALTER TABLE activity_chunks_gemini_768 ENABLE ROW LEVEL SECURITY;\n'


def content_hash(content):
    return hashlib.sha256(content.encode()).hexdigest()


@dataclass
class Hit:
    chunk_id: str
    activity_id: int
    kind: str
    content: str
    score: float


def _vectors(chunks, vectors):
    if len(chunks) != len(vectors):
        raise ValueError("조각 수와 벡터 수가 달라요.")
    array = np.asarray(vectors, dtype=np.float64)
    if len(chunks) and (array.shape != (len(chunks), 768) or not np.isfinite(array).all()):
        raise ValueError("벡터는 유한한 숫자 768개여야 해요.")
    return array


class MemoryStore:
    def __init__(self):
        self._rows = {}
        self._lock = RLock()

    def upsert(self, config, chunks, vectors):
        vectors = _vectors(chunks, vectors)
        with self._lock:
            for chunk, vector in zip(chunks, vectors):
                self._rows[(config, chunk.chunk_id)] = (Chunk(**asdict(chunk)), vector.copy())

    def delete_missing(self, config, activity_id, keep_chunk_ids):
        keep = set(keep_chunk_ids)
        with self._lock:
            keys = [key for key, (chunk, _) in self._rows.items()
                    if key[0] == config and chunk.activity_id == activity_id and key[1] not in keep]
            for key in keys:
                del self._rows[key]
        return len(keys)

    def existing_hashes(self, config):
        with self._lock:
            return {cid: content_hash(chunk.content) for (cfg, cid), (chunk, _) in self._rows.items() if cfg == config}

    def count(self, config):
        with self._lock:
            return sum(cfg == config for cfg, _ in self._rows)

    def search(self, config, qvec, allowed_activity_ids=None, limit=15):
        if limit <= 0 or allowed_activity_ids == []:
            return []
        allowed = set(allowed_activity_ids) if allowed_activity_ids is not None else None
        with self._lock:
            rows = [(chunk, vector) for (cfg, _), (chunk, vector) in self._rows.items()
                    if cfg == config and (allowed is None or chunk.activity_id in allowed)]
        if not rows:
            return []
        query = np.asarray(qvec, dtype=np.float64)
        if query.shape != (768,) or not np.isfinite(query).all():
            raise ValueError("질문 벡터는 유한한 숫자 768개여야 해요.")
        matrix = np.stack([v for _, v in rows])
        denom = np.linalg.norm(matrix, axis=1) * np.linalg.norm(query)
        scores = np.divide(matrix @ query, denom, out=np.zeros(len(rows)), where=denom != 0)
        order = sorted(range(len(rows)), key=lambda i: (-scores[i], rows[i][0].chunk_id))[:limit]
        return [Hit(rows[i][0].chunk_id, rows[i][0].activity_id, rows[i][0].kind,
                    rows[i][0].content, float(np.clip(scores[i], -1, 1))) for i in order]

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            rows = list(self._rows.items())
            metadata = [{"config": key[0], "chunk": asdict(chunk)} for key, (chunk, _) in rows]
            vectors = np.stack([v for _, (_, v) in rows]) if rows else np.empty((0, 768))
        # JSON 문자열과 숫자만 저장해서 pickle 실행 없이 다시 읽는다.
        with path.open("wb") as handle:
            np.savez_compressed(handle, metadata=json.dumps(metadata, ensure_ascii=False), vectors=vectors)

    @classmethod
    def load(cls, path):
        store = cls()
        with np.load(path, allow_pickle=False) as data:
            metadata = json.loads(str(data["metadata"]))
            vectors = data["vectors"]
            if len(metadata) != len(vectors):
                raise ValueError("저장된 자료 수가 맞지 않아요.")
            for row, vector in zip(metadata, vectors):
                store.upsert(row["config"], [Chunk(**row["chunk"])], [vector])
        return store


class PgStore:
    def __init__(self, session_factory=None):
        if session_factory is None:
            from app.database import SessionLocal
            session_factory = SessionLocal
        self.session_factory = session_factory

    def upsert(self, config, chunks, vectors):
        vectors = _vectors(chunks, vectors)
        if not chunks:
            return
        params = [dict(asdict(c), config=config, content_hash=content_hash(c.content),
                       embedding=json.dumps(v.tolist())) for c, v in zip(chunks, vectors)]
        with self.session_factory() as db:
            db.execute(text(f"""INSERT INTO {TABLE}
                (config, chunk_id, activity_id, kind, seq, content, content_hash, embedding)
                VALUES (:config, :chunk_id, :activity_id, :kind, :seq, :content, :content_hash, CAST(:embedding AS vector))
                ON CONFLICT (config, chunk_id) DO UPDATE SET activity_id=EXCLUDED.activity_id,
                kind=EXCLUDED.kind, seq=EXCLUDED.seq, content=EXCLUDED.content,
                content_hash=EXCLUDED.content_hash, embedding=EXCLUDED.embedding, created_at=now()"""), params)
            db.commit()

    def delete_missing(self, config, activity_id, keep_chunk_ids):
        sql = f"DELETE FROM {TABLE} WHERE config=:config AND activity_id=:aid"
        if keep_chunk_ids:
            sql += " AND NOT (chunk_id = ANY(:keep))"
        with self.session_factory() as db:
            result = db.execute(text(sql), dict(config=config, aid=activity_id, keep=list(keep_chunk_ids)))
            deleted = result.rowcount
            db.commit()
        return deleted

    def existing_hashes(self, config):
        with self.session_factory() as db:
            return dict(db.execute(text(f"SELECT chunk_id, content_hash FROM {TABLE} WHERE config=:config"),
                                   {"config": config}).all())

    def count(self, config):
        with self.session_factory() as db:
            return db.execute(text(f"SELECT count(*) FROM {TABLE} WHERE config=:config"), {"config": config}).scalar_one()

    def search(self, config, qvec, allowed_activity_ids=None, limit=15):
        if allowed_activity_ids == [] or limit <= 0:
            return []
        _vectors([None], [qvec])
        condition = " AND activity_id = ANY(:ids)" if allowed_activity_ids is not None else ""
        sql = f"""SELECT chunk_id, activity_id, kind, content,
                  1 - (embedding <=> CAST(:q AS vector)) AS score FROM {TABLE}
                  WHERE config=:config{condition} ORDER BY embedding <=> CAST(:q AS vector), chunk_id LIMIT :limit"""
        with self.session_factory() as db:
            rows = db.execute(text(sql), dict(config=config, q=json.dumps(list(qvec)),
                                             ids=allowed_activity_ids, limit=limit)).mappings().all()
        return [Hit(**dict(row)) for row in rows]


_MEMORY_STORE = MemoryStore()


def get_store():
    return _MEMORY_STORE if get_settings().memory_mode else PgStore()
