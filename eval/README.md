# 평가셋 (eval/)

- golden.jsonl: RAG 평가 질문 30개 (detail 10, condition 8, compare 4, refuse 5, trap 3). 초안 agy, 원본 대조 검증 Claude, 최종 확인 지호.
- 기준일은 **2026-12-06**으로 고정한다. 실험 스크립트는 오늘 날짜 대신 이 날짜로 '진행 중/종료'를 가른다 (날짜가 지나면 정답이 바뀌므로).
- corpus_20261206.json: 같은 날 배포 API에서 받은 행사 731건 + 상세 설명 스냅샷. 로컬 청킹 실험(색인 A~E)의 재료.
- 필드: type, question, expected_activity_ids(정답 행사), expect_contains(답에 있어야 할 원문 값), should_refuse(거절해야 정답), include_ended(지난 행사 포함 질문).
