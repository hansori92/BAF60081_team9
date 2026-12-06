-- 소개 이미지 판독 결과. 읽을 글이 없어도 확인 시각을 남긴다.
ALTER TABLE activities ADD COLUMN IF NOT EXISTS image_text TEXT;
ALTER TABLE activities ADD COLUMN IF NOT EXISTS image_text_model VARCHAR(64);
ALTER TABLE activities ADD COLUMN IF NOT EXISTS image_text_at TIMESTAMP;
