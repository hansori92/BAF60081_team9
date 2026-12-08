# AI 기능 배포 순서표 (지호용, 2026-12-07 ~ 12-09)

비밀값은 이 문서에 적지 않는다. 값은 `backend/.env`에서 복사해 Render 화면에 붙여 넣는다.
**전제: GitHub의 수동 실행 워크플로(`ai-maintenance`)와 Render 배포는 main 기준**이라, 먼저 `feat/llm-rag` PR을 main에 합쳐야 한다.

## 0. 하루 한도 (Gemini 무료 등급, 한국 오후 5시쯤 초기화)
| 종류 | 하루 한도 | 쓰는 곳 |
|---|---|---|
| 답변 생성 (Flash-Lite) | 500건 | 질문 1개 = 2건(조건 추출+답변), 이미지 판독 1건 = 1건, 모임 초안 1건 |
| 임베딩 | 1,000건 (글 1개 = 1건) | 색인 조각 1개 = 1건, 질문 1개 = 1건 (같은 질문은 캐시) |
→ 생성과 임베딩을 같은 날 몰아 쓰지 않는다. 발표 당일(12/15)에는 실험·색인 금지.

## 1. PR 합치기 (12/07 오전)
1. GitHub에서 `feat/llm-rag` → `main` PR 확인 (Claude가 올림). `backend-tests`가 초록인지 본다.
2. 지호가 리뷰 후 merge.

## 2. Supabase (12/07, 5분)
SQL Editor에서 순서대로 실행 (둘 다 여러 번 실행해도 안전):
1. `docs/migrations/20261207_image_text.sql` — 이미지 판독 칸 3개
2. `docs/migrations/20261207_pgvector.sql` — vector 확장 + 조각 표 `activity_chunks_gemini_768`
확인: `select count(*) from activity_chunks_gemini_768;` → 0

## 3. Render 환경변수 (12/07, 10분)
Render → 서비스 → Environment. 비밀값은 `backend/.env`에서 복사.
| 이름 | 값 |
|---|---|
| LLM_BASE_URL / LLM_API_KEY / LLM_MODEL | `.env`와 같게 (모델 gemini-3.5-flash-lite) |
| LLM_REASONING | low |
| LLM_FALLBACK_BASE_URL / LLM_FALLBACK_API_KEY / LLM_FALLBACK_MODEL | `.env`와 같게 (Groq) |
| LLM_FALLBACK_REASONING | none |
| LLM_TIMEOUT | 20 |
| GEMINI_API_KEY | `.env`와 같게 |
| EMBED_MODEL / EMBED_DIM | gemini-embedding-2 / 768 |
| **RAG_CONFIG** | **C** (청킹 실험 결과. 빠뜨리면 기본값 A라 색인·검색이 어긋남) |
| RAG_TOP_K | 3 |
| RAG_MIN_SIM | 0.65 (거절 기준 실험 결과) |
| **PROMPT_VERSION** | **v5** (12/07 측정 29/30으로 결정) |
| AI_PRIORITY_TOKEN | 아무도 모르는 긴 값 (발표자 노트북에서 `#priority=값`으로 한 번 열기, `docs/ai/NFR.md` 6절) |
| AI_RATE_PER_MINUTE / AI_GLOBAL_PER_MINUTE | 비워 두면 10 / 30 |
| AI_DAILY_BUDGET / AI_DAILY_RESERVE | 비워 두면 500 / 100 |
| AI_REQUEST_BUDGET / AI_PARSE_BUDGET | 비워 두면 18 / 6 (초) |

12/08부터 RAG_CONFIG·RAG_MIN_SIM·PROMPT_VERSION의 코드 기본값이 위 운영값(C·0.65·v5)과 같다. 값이 운영값과 다르면 `/ai/status`와 `/health/deep`의 `warnings`, Render 시작 로그(`[설정 경고]`)에 나온다.
저장하면 Render가 다시 배포한다. 확인: `https://baf60081-team9-1.onrender.com/ai/status` → 모델·예비 모델·조각 수(0) 표시.

## 4. 자료 보강과 색인 (GitHub → Actions → ai-maintenance → Run workflow)
| 날짜 | 작업(task) | limit × rounds | 한도 사용 |
|---|---|---|---|
| 12/07 아무 때 | backfill-details | 40 × 5 (남으면 한 번 더) | 공공 API만, Gemini 0 |
| 12/07 17시 이후 | read-images | 50 × 6 | 생성 약 280건 |
| 12/08 17시 이후 | reindex | 40 × 10 | 임베딩 약 500건 (진행 중 행사부터 색인됨) |
| 12/09 17시 이후 | reindex | 40 × 10 | 나머지 + 이미지 판독 글 (바뀐 조각만 새로 임베딩) |
- 먼저 `dry_run`을 켜고 한 번 돌려 건수를 본 뒤 실제 실행.
- 응답의 `remaining`이 0이 될 때까지 다음 날 이어서. 같은 내용은 건너뛰므로 다시 돌려도 안전.

## 5. 끝까지 확인 (12/09)
1. `/ai/status` 조각 수가 0이 아님.
2. 배포된 화면에서 세 기능(검색·질문·모임 초안) 실행 → 질문 화면에 출처 카드와 근거 단계가 진짜 값으로 나오는지.
3. 거절 질문("○○ 주차 요금") → '제공된 자료에서 확인할 수 없어요.'
4. Render가 잠든 뒤 첫 요청: 늦어도 안내가 나오는지.
