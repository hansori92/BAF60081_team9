-- 작은 자료집이라 HNSW 없이 정확한 코사인 거리로 검색한다.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS activity_chunks_gemini_768 (
    chunk_id text NOT NULL, config text NOT NULL,
    activity_id integer NOT NULL REFERENCES activities(activity_id) ON DELETE CASCADE,
    kind text NOT NULL, seq integer NOT NULL, content text NOT NULL, content_hash text NOT NULL,
    embedding vector(768) NOT NULL, created_at timestamptz DEFAULT now(),
    PRIMARY KEY (config, chunk_id)
);
CREATE INDEX IF NOT EXISTS activity_chunks_cfg_act ON activity_chunks_gemini_768 (config, activity_id);
ALTER TABLE activity_chunks_gemini_768 ENABLE ROW LEVEL SECURITY;
