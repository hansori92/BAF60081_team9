# 명세 02 — 데이터 보강: 상세 설명 다시 받기 + 소개 이미지 판독

작성: Claude · 구현: Codex · 저장소 규칙은 `CLAUDE.md`, 공통 금지 사항은 `docs/ai/specs/01_llm_core.md` 0절과 같다.

## 왜 하나 (12/06 실측)
운영 DB 행사 731건 중 긴 설명(`detail_text`)이 있는 행사는 84건(11%)뿐이다.
- 상세를 한 번도 확인하지 않은 행사 274건 (`detail_checked_at IS NULL`; KOPIS 132, 관광공사 50, 문화정보원 92). 수집기는 "앞으로 30일 안 행사"만 다시 보므로 지난 행사는 영영 안 채워진다.
- KOPIS 280건은 `sty`(줄거리)가 없고 소개 이미지(`intro_images`)만 있다.

## 1. `activities` 새 칸 (CLAUDE.md 규칙: models.py · schemas.py · docs/db_schema.sql · database._ADDED_COLUMNS 함께)
- `image_text: Text | None` — 소개 이미지에서 AI가 읽은 글 (최대 3,000자)
- `image_text_model: String(64) | None` — 읽은 모델 이름
- `image_text_at: DateTime | None` — 읽은 때 (판독불가여도 기록해서 다시 시도하지 않게)
- `schemas.ActivityDetailText`에 `image_text`, `image_text_model` 추가 (GET /activities/{id}에 나옴)
- `docs/migrations/20261207_image_text.sql`에 ALTER 문.

## 2. `POST /collect/backfill-details` (x-collect-token 필요, 기존 `check_token` 재사용)
- 쿼리: `limit: int = 40 (1~200)`, `source: str | None` (KOPIS/한국관광공사/한국문화정보원), `dry_run: bool = False`
- 대상: `source != 'user' AND detail_checked_at IS NULL` (지난 행사 포함), 최근 종료일 순.
- 행사마다 `external_id`로 출처의 **상세 API를 한 건씩** 부른다. 기존 수집기 코드(`collectors/kopis.py`의 상세 조회·`synopsis`·`intro_images`, `tourapi.py`의 overview 상세, `culture.py`의 contents1 상세, `common.plain_text`, 관람연령·러닝타임 파서)를 최대한 재사용하고, 필요하면 "외부 ID 한 건 상세 조회" 함수를 각 수집기에 작게 추가한다. 호출 간격 규칙(KOPIS `MIN_INTERVAL` 등)은 그대로 지킨다.
- 저장: `detail_text`, `detail_source`, `text_hash`, `min_age_months`, `runtime_min`, `intro_images`, `detail_checked_at=now`. 실패해도 다음 행사로 진행.
- 응답: `{"checked", "with_text", "with_images", "failed", "remaining", "dry_run", "errors": [최대 5개]}`

## 3. `POST /collect/read-images` (x-collect-token 필요)
- 쿼리: `limit: int = 10 (1~50)`, `dry_run: bool = False`
- 대상: `intro_images`가 있고, (`detail_text`가 없거나 200자 미만) 이고, `image_text_at IS NULL`. 진행 중 행사 먼저, 그다음 최근 종료 순.
- 행사마다 이미지 최대 3장 내려받기 (httpx, 한 장 4MB 이하, 15초 제한, 이미지가 아니면 건너뜀) → base64 data URL로 **한 번의** LLM 호출.
- `app/ai/llm.py`에 이미지도 받을 수 있게 확장: `call_structured(..., images: list[tuple[bytes, str]] | None = None)` — user 메시지를 `[{"type":"text",...}, {"type":"image_url","image_url":{"url":"data:<mime>;base64,..."}}...]` 로 만든다. 기존 호출·테스트는 그대로 동작해야 한다.
- 스키마 `ImageTextOut`: `readable: bool`, `text: str (max 3000)`, `kind: Literal["줄거리","출연진","공연정보","광고·할인","기타"]` 목록 대신 단순화해도 됨 — 최소 `readable`, `text`.
- 프롬프트 (`prompts.py`의 `"read_image": {"v2": ...}`, temperature 0):
  - 역할: 공연 소개 이미지 판독 담당.
  - 이미지에 **보이는 한국어·영어 글자만** 옮긴다. 줄거리·작품 소개·출연진·관람 안내를 우선, 할인·예매 광고 문구는 뺀다.
  - 잘 안 읽히는 부분은 지어내지 말고 `[판독불가]`. 글자가 거의 없으면 `readable=false`, `text=""`.
  - 이미지에 없는 해석·요약·평가를 붙이지 않는다.
- 저장: `readable`이면 `image_text`(공백 정리, 3,000자 제한), 모델명, 시각. 아니어도 `image_text_at`은 기록.
- 호출 사이 4초 쉬기(무료 한도 보호). LLMError가 `rate_limit`이면 거기서 멈추고 지금까지 결과를 반환.
- 응답: `{"processed", "readable", "unreadable", "failed", "remaining", "stopped_by_rate_limit": bool, "samples": [{"activity_id","title","chars"} 최대 3]}`

## 4. 실행 수단: `.github/workflows/ai-maintenance.yml`
- `workflow_dispatch` 입력: `task` (backfill-details | read-images | reindex), `limit` (기본 40), `rounds` (기본 5, 한 번 실행에 몇 번 반복할지), `dry_run`.
- 기존 `daily-collect.yml`처럼 `/health`로 깨운 뒤 `x-collect-token: ${{ secrets.COLLECT_TOKEN }}` 헤더로 curl. 라운드마다 응답의 숫자를 Step Summary 표로 남기고, `remaining == 0`이면 멈춤.
- `reindex`는 명세 03에서 만드는 `POST /ai/reindex`를 부른다 (지금은 자리만 두고, 404여도 워크플로가 실패로 끝나지 않게).

## 5. 테스트 `backend/tests/test_ai_backfill.py`
가짜 HTTP·가짜 LLM으로: 토큰 없으면 401 / 미확인 행사만 고름 / 상세 저장 / dry_run이면 저장 안 함 / 이미지 판독 저장·판독불가 기록·rate_limit에서 멈춤 / 기존 call_structured 테스트 통과.
전체 테스트: `cd backend && USE_MEMORY=1 TZ=Asia/Seoul .venv/bin/python -m unittest discover tests -v`
