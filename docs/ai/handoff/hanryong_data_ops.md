# 공공 API·데이터 관리 인수인계 (한룡 전달용)

작성: 지호 · 기준일 2026-12-10

기말 발표를 영선님이 맡게 되어, 영선님이 하던 공공 API·데이터 관리를 한룡님이 이어받습니다.
새로 만들 것은 없고, 이미 자동으로 돌아가는 것을 **확인**하는 일이 대부분입니다. 지호도 같이 봅니다.

---

## 1. 영선님이 해 온 일

| 시기 | 한 일 | 위치 |
|---|---|---|
| 선행 과목 (10월) | 한국문화정보원 전시 API 키 발급, 전시 수집기 연결 | `backend/app/collectors/culture.py`, Render 환경변수 `CULTURE_API_KEY` |
| 선행 과목 (10월) | KOPIS 공연 통계 수집, 분석 화면 지표 A·B·C | `collectors/kopis_stats.py`, `GET /stats/kopis`, `frontend/stats.html` |
| 이번 과목 | 매일 자동 수집 구성 (지호와 함께) | `.github/workflows/daily-collect.yml` |
| 이번 과목 | 기존 DB의 HTML 기호(`&ndash;` 등) 정리 | `docs/ai/handoff/youngsun_data_quality.md` — **12/10 확인 결과 남은 것 0건, 끝남** |
| 이번 과목 (기능 개선) | AI 모임 초안(`/ai/draft`)을 실제 모임 저장(`POST /meetups`)에 연결 | PR #33 — **끝남** |

AI 작업을 나눌 때 영선님 몫은 '기능 개선'(위 HTML 기호 정리와 모임 초안 저장 연결)이었고, 둘 다 끝났습니다. 그래서 이어받을 일은 아래 확인 작업뿐입니다.

## 2. 매일 할 일 (1분)

- 매일 한국 시간 새벽 05:17쯤 `daily-collect`가 서버에 새 행사 수집(`POST /collect`)을 요청합니다. GitHub 사정으로 몇 시간 늦게 돌기도 합니다.
- **GitHub 저장소 → Actions → daily-collect**에서 초록 체크면 끝입니다. (12/5~12/10 모두 성공)
- 빨간 X면 같은 화면의 **Run workflow**로 다시 돌립니다. `dry_run`을 켜면 저장하지 않고 결과만 봅니다.
- 같은 행사는 다시 받아도 새로 쌓이지 않고 고쳐 씁니다 (`external_id` 기준). 여러 번 눌러도 괜찮습니다.

## 3. 필요할 때만 하는 일

| 일 | 방법 | 비고 |
|---|---|---|
| 손으로 수집 | Swagger(`https://baf60081-team9-1.onrender.com/docs`) → `POST /collect` → `x-collect-token`에 `COLLECT_TOKEN` 값 | 자세한 순서는 `docs/COLLECT.md` 2장. 토큰 값은 Render 환경변수에만 있고 단톡방에 올리지 않습니다 |
| KOPIS 통계 | 매달 2일 자동 | 12월분은 이미 받음. 발표 전 할 일 없음 |
| 상세 설명·포스터 보강, AI 색인 | Actions → `ai-maintenance` (`backfill-details` / `read-images` / `reindex`) | **AI 한도를 씁니다. 발표 전에는 돌리지 않는 것을 권합니다. 12/15에는 절대 금지** |
| HTML 기호 확인 | `python scripts/clean_html_entities.py` (미리 보기만, DB 안 바뀜) | 12/10 기준 0건 |
| 키 관리 | KOPIS 키는 3개월 넘게 안 쓰면 승인 취소 | 매일 수집이 돌고 있어 지금은 신경 쓸 필요 없음 |

## 4. 발표 전까지 체크리스트

- [ ] 12/11 ~ 12/14: 매일 Actions에서 daily-collect 초록 체크 확인
- [ ] 12/14 밤: Actions → daily-collect → **Disable workflow** (발표 날 새벽에 자료가 바뀌거나 서버가 바빠지는 것을 막음)
- [ ] 12/15 발표 뒤: 다시 **Enable workflow**
- [ ] 질의응답에서 데이터 질문이 나오면 보조 (출처 3곳: KOPIS · 한국관광공사 TourAPI · 한국문화정보원. 끝난 행사는 지우지 않고 검색에서만 뺌)
