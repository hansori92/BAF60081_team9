# 명세 04 — 실험 장치 `scripts/eval_rag.py` + 작은 보완

작성: Claude · 구현: Codex · 공통 금지 사항은 명세 01의 0절. 네트워크 없는 환경에서는 `--fake`(FakeEmbedder + 가짜 LLM)로 개발·확인하고, 실제 키 실행은 Claude가 한다.

## 1. 기준일 주입
- 실험은 오늘이 아니라 `eval/README.md`의 기준일 **2026-12-06**로 "진행 중/종료"와 날짜 프리셋을 계산해야 한다.
- `ask.py`의 파이프라인 함수와 `filters.allowed_ids`가 `today: date | None` 인자를 받게 한다 (API는 기존처럼 None → 아시아/서울 오늘). 날짜 프리셋 계산도 같은 today를 쓴다.

## 2. 하네스
- `eval/corpus_20261206.json`(목록 + `detail`)을 **메모리 SQLite**에 그대로 넣는다 (activity_id 유지, detail 칸들 채움, `image_text`는 있으면).
- 색인: `eval/index/<config>.npz` 가 있으면 불러오고, 없으면 진짜 임베더(또는 `--fake`)로 만들어 저장. 이미 만든 조각은 해시로 건너뛴다(명세 03 indexer 재사용). `eval/index/`는 `.gitignore`에 추가.
- 진짜 임베딩 호출은 50개씩, 429면 20초 쉬고 재시도(embed.py 기존 동작) — 진행 상황을 한 줄씩 출력.

## 3. 모드 (하나의 CLI)
```
python scripts/eval_rag.py retrieval --configs A,B,C,D,E          # LLM 호출 없음
python scripts/eval_rag.py answer --config A --prompt v3 --repeat 1 [--provider primary|fallback] [--ids q01,q05] [--min-sim 0.0]
python scripts/eval_rag.py threshold --config A                    # LLM 호출 없음
```
- 실행은 `backend/` 의 앱 코드를 import 한다 (`sys.path`에 backend 추가). `.env`는 `backend/.env`를 python-dotenv로 읽는다 (내용 출력 금지).
- **retrieval**: 질문마다 parse는 하지 않고(LLM 비용 0) `include_ended` + 기준일로 allowed_ids만 적용한 뒤 질문 임베딩 → 검색 → 행사 단위 순위. `expected_activity_ids`가 있는 문항만 채점:
  - hit@1, hit@3 (정답 중 하나라도 상위 k에), MRR (첫 정답 순위의 역수, 10위 밖이면 0), 평균 문맥 길이(상위 3개 행사에 실제로 넣을 글자 수).
  - 설정별 요약 표 + 유형별(detail/condition/compare/trap) hit@3 + 문항별 순위 표.
- **answer**: 실제 `/ai/ask` 파이프라인(parse 포함, 기준일 고정)을 문항마다 `repeat`번. 기록: 답 문장, refs, sources, noEvidence, dropped(이유), 토큰, 지연시간. 채점:
  - `should_refuse` 문항: 거절(noEvidence)하면 정답.
  - 그 외: (a) 정답 행사가 sources에 있는가 (검색 성공), (b) 거절하지 않았는가, (c) `expect_contains` 값이 답 문장에 몇 개 들어갔나 (공백·쉼표 무시 비교).
  - **진단 4분류**(W5): 정상 / 검색 문제(정답 행사가 sources에 없음) / 생성 문제(sources에 있는데 거절했거나 expect 값이 빠짐, 또는 should_refuse인데 답함) / 판단 보류(expected 빈 배열이고 should_refuse=false). 
  - repeat>1이면 문항별 일관성(같은 판정 횟수/반복 수).
  - 문항 사이 `--sleep`(기본 4초)로 무료 한도 보호. LLMError rate_limit이면 30초 쉬고 1번 재시도 후 그 문항은 "한도 초과"로 기록하고 계속.
- **threshold**: 모든 문항의 1위 행사 점수를 뽑아, `should_refuse` 문항과 나머지의 분포(최소·중앙·최대)를 보여 주고, 기준값 후보(0.50~0.75, 0.01 간격)마다 "거절해야 할 문항을 거절한 비율"과 "답해야 할 문항을 잘못 막은 비율"을 표로. 가장 균형 좋은 값(정답 문항을 하나도 막지 않는 최대값)을 추천.

## 4. 결과 저장
- `eval/results/<날짜시각>_<mode>_<config>_<prompt>.md` (사람이 읽는 표, 쉬운 한국어 제목) + 같은 이름 `.jsonl`(문항별 원자료).
- 표 맨 위에 실행 조건: 기준일, 설정(크기·겹침·머리말), 임베딩 모델·차원, LLM 모델, 프롬프트 버전, 반복 수, 실행 시각.

## 5. 작은 보완
- `prompts.py`의 parse v1~v3 규칙에 "unsupported_preferences에는 사용자가 쓴 한국어 표현을 그대로 넣는다 (번역·영어 변환 금지)" 추가. (실측: Groq qwen은 "주차"를 "parking_available"로 바꿔 냈다.)
- `prompts.py`의 ask 프롬프트도 v0~v3 사다리가 있는지 확인하고, 없으면 v0(지시만)·v1(자료만 근거+거절문)·v2(+예시 1개)·v3(현재) 를 만든다. 각 버전 `why` 한 줄.

## 6. 테스트
`backend/tests/test_eval_harness.py`: `--fake`로 retrieval 모드가 작은 가짜 코퍼스(테스트 안에서 만든 3~5건)에서 hit@3·MRR을 맞게 계산하는지, 진단 4분류 함수가 맞게 나누는지, 기준일 주입으로 종료 판정이 바뀌는지. 전체 테스트 통과가 완료 조건.
