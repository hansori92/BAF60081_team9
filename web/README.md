# 같이 갈래? React 프론트엔드 (web/)

공공 행사 자료로 검색하고, 출처를 확인하며, 함께 갈 모임을 만드는 React + Vite 앱이다.

- **행사 자료:** 백엔드 `GET /activities`에서 목록을 받는다. 연결에 실패하면 `src/data/snapshot.json` 저장본을 보여 준다. 상세 패널은 `GET /activities/{id}`의 최신 설명이나 포스터 판독 내용을 우선 보여 주고, 실패하면 `src/data/details.json`으로 대체한다.
- **AI 처리:** 조건 추출·답변은 Gemini 3.5 Flash-Lite를 쓰고 실패하면 예비 Groq를 사용한다. 둘 다 실패하면 프론트엔드 규칙 검색으로 안내한다. 관련 자료는 Supabase pgvector에서 찾고, 답변은 코드가 출처와 대조한다.

## 화면

| 주소 | 화면 | 보여 주는 것 |
|---|---|---|
| `#search` | AI 검색 | 한 문장 → 조건 칩(✕로 바로 수정) → 결과. 확신 낮음 확인, 반영 못 한 조건 안내, 결과 없음일 때 실제 건수가 붙은 완화 제안 |
| `#ask` | AI 동행 플래너 | 문장마다 출처 번호 [1][2], 누르면 근거 카드 강조. 근거가 없으면 답변 보류. 처리 과정 4단계와 근거 원문 확인 |
| `#draft-행사번호` | 모임 초안 | 말투별 초안, "AI 초안 / 직접 수정" 배지, 사람이 확인한 뒤 저장(시연 모드에서는 저장하지 않음) |

왼쪽 아래 **🎬 시연 상태**에서 느린 응답 · 요청 한도 초과(429) · 서버 연결 실패 · 결과 없음 · AI 확신 낮음을 골라 다음 AI 요청에 강제로 보여 줄 수 있다.

## 실행

```bash
cd web
npm install
npm run dev        # http://localhost:5173
npm run build      # 타입 검사 + dist/ 생성
npm run build:html # 파일 하나짜리 HTML → dist-html/gachi-galae-prototype.html (단톡 첨부·서버 없이 열기)
```

백엔드를 먼저 켠다: `cd backend && USE_MEMORY=1 uvicorn app.main:app --reload --port 8000`
다른 터미널에서 `cd web && npm run dev`를 실행한다.

개발 서버는 `/api/...` 요청을 배포 서버(Render)로 넘긴다(`vite.config.ts`). 로컬 백엔드로 보려면 `VITE_API_PROXY=http://127.0.0.1:8000 npm run dev`. 그래서 백엔드의 CORS 설정을 바꾸지 않아도 된다.

## 배포 (Vercel, 처음 한 번)

1. Vercel → Add New → Project → 이 저장소 선택
2. **Root Directory = `web`**, Framework는 Vite로 자동 인식
3. Deploy. `vercel.json`이 `/api/...`를 Render로 넘겨 준다
4. 팀 발표 페이지(`frontend/final.html`)에서 배포 주소를 확인한다

## 연결된 AI API

| 기능 | API와 처리 |
|---|---|
| 문장에서 조건 찾기 | `POST /ai/parse` — AI 구조화 출력으로 조건을 추출하고 코드로 검증 |
| 출처를 붙여 답변하기 | `POST /ai/ask` — Supabase pgvector 검색 → 근거로 답변 생성 → 코드 검증 |
| 모임 초안 쓰기 | `POST /ai/draft` — 초안 작성 후 사람이 확인하고 `POST /meetups`로 저장 |

`src/ai.ts`의 규칙 검색·초안 함수는 API 연결 실패와 시연 모드에서 사용한다. 시연 상태가 정상이 아닐 때만 화면에 ‘시연 모드(모의 응답)’를 표시한다.
