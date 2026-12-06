# 명세 06 — 프론트(web/)를 실제 AI API에 연결

작성: Claude · 구현: Codex · 공통 금지 사항은 명세 01의 0절 (backend/.env 읽지 않기, 커밋 금지). web/ 파일은 원래 줄바꿈(LF/CRLF)을 유지한다.
응답 형식은 `docs/ai/specs/api_contract.md`가 기준이다. 화면 디자인은 한솔 담당이므로 **레이아웃·문구·스타일은 바꾸지 않고 데이터 연결만** 한다.

## 1. `web/src/api.ts` (새 파일)
- 기본 주소 `/api` (vercel.json이 Render로 넘김, 로컬은 vite proxy). `import.meta.env.VITE_API_BASE`가 있으면 그것을 쓴다.
- 함수: `aiParse(text)`, `aiAsk(question, includeEnded=false)`, `aiDraft(activityId, tone)`, `aiFeedback(logId, vote, reason?)`. 응답 타입은 api_contract.md 그대로 TypeScript 타입으로.
- 제한시간 25초(AbortController). 오류를 `AiError { kind: ErrorKind | "offline", code, message }`로 바꾼다: HTTP 429 또는 code=rate_limit → "rate_limit", 그 밖의 5xx·timeout·upstream·not_configured → "server_down", 네트워크 실패 → "offline".

## 2. 화면 연결 (Search.tsx, Ask.tsx, Draft.tsx)
- 기존 데모 모드(`demo` = slow / rate_limit / server_down / empty)는 그대로 둔다 (발표용 오류 시연).
- 데모가 아닐 때: 실제 API를 먼저 부르고, **실패하면 기존 규칙 기반 함수(parseQuery / answerWithRag / draftMeetup)로 대체**한 뒤 작은 표시("AI 연결 안 됨 · 규칙 기반 결과")를 기존 스타일 클래스로 붙인다. rate_limit / server_down은 기존 ErrorBox도 쓸 수 있게 하되, 대체 결과가 있으면 결과를 우선 보여 준다.
- 단계 표시(StepLoader)는 실제 요청이 진행되는 동안 돌고, 응답이 오면 끝낸다 (가짜 대기 시간 제거, slow 데모만 유지).
- Ask: `RagAnswer` 타입에 API 응답(sentences, sources, noEvidence, dropped, trace, log_id)을 맞춘다. 출처 카드는 sources[].activity를 기존 ActivityCard에 넘길 수 있게 변환(필드 이름이 다르면 변환 함수 하나). trace 펼치기 영역이 이미 있으면 진짜 trace 값(조건, 검색 점수, 모델, 토큰, 단계별 시간, dropped)을 보여 준다. 👍/👎 는 `aiFeedback(log_id, …)` 호출 (log_id 없으면 호출 안 함, 실패해도 화면은 그대로).
- Search: aiParse 결과의 conditions를 기존 필터 상태로 변환. 새 값 `date_preset: "nextweekend"`와 `date_from/date_to`도 처리 (기존 날짜 필터에 없는 값이면 기간 필터로 적용하거나 표시만).
- Draft: aiDraft 결과를 기존 MeetupDraft 폼에 채운다.

## 3. 로컬 개발
- `web/vite.config.ts`에 `/api` → `http://127.0.0.1:8000` 프록시(경로에서 /api 제거)가 없으면 추가.
- `web/README.md`에 "백엔드 켜고 npm run dev" 두 줄 추가.

## 4. 확인
- `cd web && npm run build` 통과 (node_modules 설치되어 있음, 네트워크 쓰지 말 것).
- 끝나면 바뀐 파일, 빌드 마지막 줄, 명세와 다르게 판단한 점을 한국어로 보고.

## 5. 추가 (2026-12-06 밤) — 한솔 디자인 변경(PR #17) 반영 후 다시 진행
- web/ 화면은 한솔의 새 디자인(에디토리얼, Browse 화면, prefs.ts 선호, meetups.ts 등)으로 바뀌었다. **새 디자인의 마크업·클래스·문구를 그대로 두고** 데이터 연결만 한다.
- 이전 시도에서 만든 `api.ts` 초안이 `/private/tmp/claude-501/s/430570234752/scratchpad/codex07_api.ts`에 있다. 새 코드에 맞으면 재사용해도 된다. 이전 화면 패치(`codex07_partial_web.patch`)는 옛 화면 기준이라 참고만.
- Search의 '선호(prefs)' 기능: 백엔드 parse의 `unsupported_preferences`를 기존 선호 로직 입력으로 넘길 수 있으면 넘기고, 아니면 기존 규칙 기반 선호를 그대로 쓴다.
