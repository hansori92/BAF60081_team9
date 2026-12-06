# 평가셋 (eval/)

- golden.jsonl: RAG 평가 질문 30개 (detail 10, condition 8, compare 4, refuse 5, trap 3). 초안 agy, 원본 대조 검증 Claude, 최종 확인 지호.
- 기준일은 **2026-12-06**으로 고정한다. 실험 스크립트는 오늘 날짜 대신 이 날짜로 '진행 중/종료'를 가른다 (날짜가 지나면 정답이 바뀌므로).
- corpus_20261206.json: 같은 날 배포 API에서 받은 행사 731건 + 상세 설명 스냅샷. 로컬 청킹 실험(색인 A~E)의 재료.
- 필드: type, question, expected_activity_ids(정답 행사), expect_contains(답에 있어야 할 원문 값), should_refuse(거절해야 정답), include_ended(지난 행사 포함 질문).

## 평가 실행

저장소 루트에서 실행한다. 앱의 청킹·색인·필터·답변·검증 코드를 그대로 사용한다.
하네스는 `.env`를 읽지 않는다. 실제 실행의 키와 모델은 쉘 환경변수로 전달한다.

```bash
backend/.venv/bin/python scripts/eval_rag.py --fake retrieval --configs A,C
backend/.venv/bin/python scripts/eval_rag.py --fake answer --config A --prompt v3 --repeat 2 --ids q01,q05 --sleep 0
backend/.venv/bin/python scripts/eval_rag.py --fake threshold --config A
```

- `--fake`를 빼면 실제 임베딩·LLM을 사용한다. `retrieval`과 `threshold`는 LLM을 호출하지 않는다.
- `answer`는 `--provider primary|fallback`으로 모델을 고른다. 선택한 모델만 호출한다. 반복마다 캐시를 비워 조건 추출과 생성을 다시 확인한다.
- 문항·반복 사이 기본 대기는 4초다. 요청 한도에 걸리면 30초 뒤 한 번 재시도하고, 다시 실패하면 해당 실행을 `한도 초과`로 기록하고 다음 실행으로 넘어간다.
- 기본 색인은 `eval/index/<설정>.npz`다. 가짜 색인은 실제 벡터와 섞이지 않도록 `eval/index/fake/<설정>.npz`에 따로 둔다. 옆의 `.json`에는 임베딩 모델·차원을 기록하며, 모델이 바뀌면 다시 만든다. 같은 내용은 해시로 건너뛴다.
- `--corpus`, `--golden`, `--index-dir`, `--results-dir`로 입력과 출력 경로를 바꿀 수 있다.
- 결과는 `eval/results/<날짜시각>_<모드>_<설정>_<프롬프트>.md`와 `.jsonl`에 저장한다. LLM을 쓰지 않는 모드의 프롬프트 표기는 `none`이다. 표는 사람이 읽는 요약, JSONL은 문항별 실행 조건과 원자료다.

검색 평가는 종료 여부만 거르고 질문을 그대로 임베딩한다. 행사별 최고 조각 점수로 순위를 매긴다. 정답 번호가 있는 문항만 hit@1·hit@3·MRR·평균 문맥 길이에 포함하고, MRR은 10위까지만 계산한다. 문맥 길이는 API와 같은 상위 15개 조각에서 최대 3개 행사를 고른 뒤, 행사마다 메타와 상세·이미지 조각 최대 2개를 합친 글자 수다. 자료 번호 표지와 자료 사이 구분자는 글자 수에서 뺀다.

답변은 `정상 / 검색 문제 / 생성 문제 / 판단 보류`로 나눈다. 정답이 없고 거절 대상도 아닌 문항은 판단을 보류한다. 거절 대상은 `noEvidence`이면 정답이다. 나머지는 정답 행사의 출처 포함 여부, 거절 여부, 필수 값 포함 수를 기록한다. 일관성은 가장 많이 나온 판정 횟수를 반복 수로 나눈 값이다. 요청 한도·호출 오류는 이 네 판정과 별도로 기록한다.

거절 기준은 0.50~0.75를 0.01씩 비교한다. 1위 점수가 기준보다 작을 때 거절하며, 검색 결과가 없으면 항상 거절한다. 답변 대상 문항을 하나도 막지 않는 후보 중 가장 큰 값을 추천한다. 해당 후보가 없으면 `후보 중 없음`을 표시한다.

`--fake` 결과는 오프라인 연결 점검용이다. 실제 모델의 검색·생성 품질로 해석하지 않는다. 테스트도 사용자 러닝 자료와 가짜 임베딩·LLM만 사용한다.
