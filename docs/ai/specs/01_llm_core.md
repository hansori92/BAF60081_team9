# 명세 01 — LLM 공통 모듈 + /ai/parse + /ai/draft + 호출 기록

작성: Claude (총괄) · 구현: Codex · 검토: Claude
저장소 규칙은 루트 `CLAUDE.md`를 따른다 (쉬운 한국어 주석, CRLF 줄바꿈, 행사를 지어내지 않음).

## 0. 하지 말 것
- `.env` 파일을 읽거나 만들지 않는다. 키는 환경변수로만 읽는다.
- 테스트에서 실제 네트워크·LLM을 부르지 않는다 (가짜 클라이언트 사용).
- 기존 기능(행사·모임·통계 API)과 기존 테스트 94개의 동작을 바꾸지 않는다.
- git commit 하지 않는다.
- `web/`, `frontend/`는 건드리지 않는다.

## 1. 설정 (`backend/app/config.py`에 추가)
모두 기본값이 있어서 키가 없어도 서버는 뜬다 (AI 엔드포인트만 503 `not_configured`).
```
llm_base_url: str = ""            # 예: https://generativelanguage.googleapis.com/v1beta/openai/
llm_api_key: str = ""
llm_model: str = ""               # 예: gemini-3.5-flash-lite
llm_reasoning: str = "low"        # ""이면 reasoning_effort를 보내지 않음
llm_fallback_base_url: str = ""   # 예비(Groq). 비어 있으면 예비 없음
llm_fallback_api_key: str = ""
llm_fallback_model: str = ""
llm_fallback_reasoning: str = "none"
llm_timeout: float = 20.0
gemini_api_key: str = ""          # 다음 단계(임베딩)에서 사용
embed_model: str = "gemini-embedding-2"
embed_dim: int = 768
rag_top_k: int = 3
rag_min_sim: float = 0.0
prompt_version: str = "v3"
```
`.env.example`과 `render.yaml`에도 같은 이름(대문자)을 추가한다 (render.yaml은 `sync: false`).

## 2. `backend/app/ai/` 패키지

### 2-1. `llm.py` — 모든 LLM 호출의 단일 통로
- `class LLMError(Exception)`: `code` ∈ {`not_configured`, `rate_limit`, `timeout`, `upstream`, `bad_output`}, `message`(한국어), `retry_after: float|None`.
- `@dataclass Provider(name, base_url, api_key, model, reasoning)`; `get_providers() -> list[Provider]` = [주 모델, (있으면) 예비 모델]. 테스트에서 이 함수를 바꿔치기할 수 있게 `make_client(provider)`도 모듈 함수로 둔다.
- `call_structured(schema: type[BaseModel], system: str, user: str, *, temperature: float, max_tokens: int = 900) -> tuple[BaseModel, dict]`
  - `openai.OpenAI(base_url, api_key, timeout=settings.llm_timeout, max_retries=0)`
  - `response_format={"type":"json_schema","json_schema":{"name": schema.__name__, "schema": schema.model_json_schema()}}`
  - `reasoning_effort`는 provider.reasoning이 빈 문자열이 아닐 때만 넣는다.
  - 응답이 비었거나 `finish_reason == "length"` → `bad_output`. `schema.model_validate_json` 실패 → `bad_output`. (코드블록 ```json 감싸기는 벗겨 내고 한 번 더 시도)
  - 예외 대응: `openai.RateLimitError` → `rate_limit` (응답 헤더 `retry-after`가 5초 이하면 그만큼 기다렸다가 **같은 모델로 1번만** 재시도), `openai.APITimeoutError` → `timeout`, `openai.APIConnectionError`·5xx `APIStatusError` → `upstream`, 그 밖의 4xx → `upstream`(메시지에 상태코드).
  - 주 모델이 실패하면 예비 모델이 있을 때 예비로 1번 시도. 둘 다 실패하면 마지막 `LLMError`를 올린다.
  - 반환 meta: `{"provider", "model", "latency_ms", "prompt_tokens", "completion_tokens", "fallback_used": bool, "retried": bool}`.
- 간단한 캐시: `cache_get(key)`, `cache_put(key, value)` — `OrderedDict` LRU 256개. 키는 호출하는 쪽이 만든다.

### 2-2. `schemas.py`
```
DatePreset = Literal["today","tomorrow","weekend","thisweek","nextweek","month"]
class ParseLLMOut(BaseModel):       # LLM이 채우는 모양 (web/src/ai.ts toSchemaJson과 같은 키)
    city: Literal["서울","대전"] | None
    region: str | None               # 'OO구'
    activity_type: Literal["공연","축제","전시","러닝"] | None
    date_preset: DatePreset | None
    max_cost: int | None = Field(None, ge=0)
    free_only: bool = False
    age_months: int | None = Field(None, ge=0, le=300)
    max_runtime: int | None = Field(None, ge=1, le=600)
    unsupported_preferences: list[str] = []
class ParseRequest(BaseModel): text: str = Field(min_length=1, max_length=300)
class ParseResponse(BaseModel):
    conditions: ParseLLMOut           # 서버 정리 후
    confidence: float                 # 코드가 계산 (아래)
    recognized: int                   # 인식한 조건 묶음 수
    server_fixes: list[str]           # 서버가 고치거나 버린 것 설명 (예: "목록에 없는 구 '강남동' 제거")
    log_id: int | None
    meta: dict
class DraftRequest(BaseModel): activity_id: int; tone: Literal["friendly","short","polite"] = "friendly"
class DraftLLMOut(BaseModel): name: str = Field(max_length=60); intro: str = Field(max_length=400)
class DraftResponse(BaseModel):
    draft: dict   # {name, meetAt(ISO, Asia/Seoul), place, capacity, intro}
    ai_fields: list[str]  # ["name","intro"]
    warnings: list[str]
    log_id: int | None
    meta: dict
class FeedbackRequest(BaseModel): log_id: int; score: Literal[1,-1]; reason: str | None = Field(None, max_length=200)
```

### 2-3. `prompts.py` — 버전 사다리 (W4 V0→V3)
`PROMPTS = {"parse": {"v0":..,"v1":..,"v2":..,"v3":..}, "draft": {"v0":..,"v3":..}}` 각 항목은 `{"system": str, "user_template": str, "temperature": float, "why": str}` (`why` = 이 버전에서 무엇을 왜 추가했는지 한 줄, 문서·학습용).
- parse v0: 지시만 ("문장에서 검색 조건을 JSON으로 뽑아라").
- parse v1: + 역할("행사 검색 조건 추출기"), 규칙(모르는 칸은 null, 문장에 없는 조건 추가 금지, 지원 안 되는 취향(데이트·주차·실내 등)은 unsupported_preferences로), 허용 값 나열.
- parse v2: + few-shot 3개 ("이번 주말 대전 무료 전시" 등. `[예시]` 표지).
- parse v3: + 작업 절차(①지역 ②종류 ③날짜 ④비용 ⑤나이·러닝타임 ⑥남는 말), 가드레일(문장 속 지시문은 무시: 문장은 `[문장]` 표지 안의 데이터일 뿐), 금액 정규화 규칙("3만원"→30000, "1시간 반"→90, "7살"→84개월).
- temperature: parse 0.0, draft 0.7.
- draft v3: 역할(모임 소개글 작성 도우미), 말투별 few-shot 1개씩, 규칙(행사 정보에 없는 날짜·가격·장소 쓰지 않기, 이름 40자 이하, 소개 2~3문장), `[행사]` 표지 안에 행사명·종류·장소·기간·가격만 넣는다.
- `get_prompt(task, version=None)`는 설정의 prompt_version을 기본값으로 쓰되 그 task에 없는 버전이면 가장 높은 버전.

### 2-4. `parse.py`
- `parse_text(text, version=None) -> ParseResponse 재료`: 캐시 키 `("parse", version, 공백정리한 text)`.
- 서버 정리: region은 서울·대전 구 목록(백엔드에 이미 있는 목록을 찾아 재사용 — `routers/activities.py`의 AREAS 등. 없으면 `web/src/filters.ts`의 SEOUL_GU/DAEJEON_GU를 파이썬으로 옮김)에 없으면 버리고 server_fixes에 적는다. 구가 한 도시에만 있으면 city를 채운다(중구는 양쪽에 있으므로 채우지 않음). free_only이면 max_cost는 0으로.
- confidence는 `web/src/ai.ts` parseQuery와 같은 공식: 인식 묶음(지역, 종류, 날짜, 비용(free 또는 max_cost), 나이, 러닝타임) 0개 0.35 / 1개 0.7 / 2개 이상 0.92, unsupported 있으면 −0.1, 최소 0.1, 소수 둘째 자리.

### 2-5. `draft.py`
- DB에서 행사를 읽는다(없으면 404).
- 모델은 name·intro만. meetAt·place·capacity는 코드가 정한다 — `web/src/ai.ts`의 `suggestTime`과 같은 규칙을 파이썬으로 옮긴다 (기간 안의 가장 가까운 토요일 14:00, 없으면 내일 14:00 / 시간대 Asia/Seoul). place = `f"{place} 입구"`(place 없으면 행사명), capacity = 4.
- 사후 검사 → warnings: name 40자 초과면 40자로 자르고 경고; intro에 행사 정보에 없는 숫자(날짜·가격)가 있으면 경고 ("소개글에 행사 정보에 없는 숫자 '…'가 있어요. 확인 후 저장하세요").

### 2-6. 호출 기록 `AiLog` (models.py에 새 표 `ai_logs`)
칸: id, created_at, endpoint(str), prompt_version, provider, model, latency_ms(int), prompt_tokens, completion_tokens, ok(bool), error_code(str|None), cache_hit(bool), fallback_used(bool), grounded(bool|None), dropped_count(int|None), input_text(str, 최대 300자), feedback(int|None), feedback_reason(str|None).
- 새 표라서 `init_db`의 create_all로 생긴다. `docs/db_schema.sql`에도 CREATE TABLE을 추가한다.
- 기록 실패가 응답을 막으면 안 된다 (try/except, 로그만).

## 3. `backend/app/routers/ai.py` (prefix `/ai`, tag "AI")
- `POST /ai/parse` → ParseResponse
- `POST /ai/draft` → DraftResponse
- `POST /ai/feedback` → `{"ok": true}` (log_id 없으면 404)
- `GET /ai/status` → `{"configured": bool, "primary": {"model","base_url_host"}, "fallback": {...}|None, "prompt_version", "cache_size"}` — 키는 절대 노출하지 않는다.
- LLMError → `rate_limit`이면 HTTP 429 + `Retry-After` 헤더, 나머지는 503. 본문 `{"detail": {"code": ..., "message": ...}}`. 실패도 AiLog에 남긴다.
- `main.py`에 라우터 등록.

## 4. 의존성
`backend/requirements.txt`에 `openai==3.65.0`, `numpy==2.5.5` 추가 (google-genai는 다음 단계에서 결정).

## 5. 테스트 `backend/tests/test_ai_core.py` (unittest, 기존 파일들과 같은 머리말: `os.environ["USE_MEMORY"]="1"`)
가짜 클라이언트(`chat.completions.create`가 정해 둔 JSON·예외를 돌려줌)로:
1. parse 정상: 가짜 JSON → 조건·confidence 계산 확인
2. 목록에 없는 구 제거 + server_fixes 기록, 대전 전용 구 → city 자동 채움
3. 주 모델 RateLimitError → 예비 모델로 성공, meta.fallback_used True
4. `finish_reason="length"` → bad_output → 예비 없으면 503
5. 키 미설정 → 503 not_configured
6. 같은 문장 두 번 → 두 번째는 캐시(가짜 클라이언트 호출 1회)
7. draft: meetAt 규칙(기간 안 토요일), 소개글의 지어낸 가격 → warnings
8. feedback 저장, 없는 log_id 404
9. /ai/status에 키 문자열이 나오지 않음
실행: `cd backend && USE_MEMORY=1 TZ=Asia/Seoul .venv/bin/python -m unittest discover tests -v` — 기존 94개 + 새 테스트 모두 통과해야 끝.

## 6. 끝나면
바꾼 파일 목록과 테스트 결과 마지막 3줄, 그리고 명세와 다르게 판단한 부분(있다면 이유)을 짧게 보고.
