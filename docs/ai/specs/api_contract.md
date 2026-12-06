# AI API 연결 계약

명세 05 반영. 예시는 외부 행사와 무관한 사용자 러닝 자료이며, 기준일은 2026-12-06(일)이다.
POST 요청·응답은 application/json이다. 두 API 모두 로그인·수집 토큰 없이 호출한다.

## POST /ai/parse

요청(text는 1~300자):

```json
{
  "text": "다음 주말 러닝 찾아줘"
}
```

성공 응답(200):

```json
{
  "conditions": {
    "city": null,
    "region": null,
    "activity_type": "러닝",
    "date_preset": "nextweekend",
    "date_from": null,
    "date_to": null,
    "max_cost": null,
    "free_only": false,
    "age_months": null,
    "max_runtime": null,
    "unsupported_preferences": []
  },
  "confidence": 0.92,
  "recognized": 2,
  "server_fixes": [],
  "log_id": 1,
  "meta": {
    "provider": "fake",
    "model": "fake-llm",
    "latency_ms": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "fallback_used": false,
    "retried": false,
    "cache_hit": false,
    "prompt_version": "v3"
  }
}
```

conditions의 모든 칸은 응답에 포함된다. 조건이 없으면 null이며 free_only는 false, unsupported_preferences는 []이다.
date_preset은 today / tomorrow / weekend / nextweekend / thisweek / nextweek / month / null이다.
nextweekend는 다음 주 월요일이 속한 주의 토·일(위 기준일에서는 12/12~12/13)이다.
주말/weekend는 기존대로 오늘 이후의 이번 주말이며 일요일에는 당일만 포함한다.
특정 날짜·기념일에는 date_preset=null이고 date_from/date_to에 YYYY-MM-DD를 넣는다.
예를 들어 같은 기준일의 크리스마스 조건은 다음과 같다(conditions의 나머지 칸은 동일).

```json
{
  "date_preset": null,
  "date_from": "2026-12-25",
  "date_to": "2026-12-25"
}
```

기간 요청 예: `{"text":"12월 20일부터 22일까지 러닝"}` → date_from="2026-12-20", date_to="2026-12-22".
형식 오류·불가능한 날짜·오늘에서 달력상 과거/미래 1년 초과 날짜는 null로 제거하고 server_fixes에 사유를 넣는다.
시작일이 종료일보다 늦으면 서로 바꾼다. 유효한 날짜가 있으면 preset보다 우선한다. 한쪽만 있으면 해당 방향의 기간으로 검색한다.
recognized는 지역·종류·날짜(preset 또는 date_from)·비용·나이·러닝타임의 인식 묶음 수다.
confidence는 0개 0.35 / 1개 0.7 / 2개 이상 0.92에서 미지원 취향이 있으면 0.1을 뺀 값이다.
나이는 개월 단위이며 전체관람가 0, 유아·아기·영유아 36, 아이·어린이·가족 84로 추출한다.

## POST /ai/ask

요청(question은 1~300자, include_ended 기본값 false):

```json
{
  "question": "다음 주말 러닝 찾아줘",
  "include_ended": false
}
```

성공 응답(200):

```json
{
  "sentences": [
    {
      "text": "사용자 주말 러닝은 사용자 집결 장소에서 열려요.",
      "refs": [
        1
      ]
    }
  ],
  "sources": [
    {
      "activity": {
        "activity_id": 1,
        "activity_type": "러닝",
        "title": "사용자 주말 러닝",
        "place": "사용자 집결 장소",
        "region": null,
        "starts_at": "2026-12-12T00:00:00",
        "ends_at": "2026-12-13T23:59:59",
        "cost": null,
        "description": null,
        "source": "user",
        "external_id": null,
        "source_url": null,
        "image_url": null,
        "lat": null,
        "lng": null,
        "created_at": "2026-12-06T12:00:00",
        "min_age_months": null,
        "runtime_min": null
      },
      "score": 0.9,
      "chunks": [
        {
          "chunk_id": "1-meta-0",
          "kind": "meta",
          "content": "행사명: 사용자 주말 러닝 | 종류: 러닝 | 장소: 사용자 집결 장소 | 지역: 정보 없음 | 기간: 2026.12.12 ~ 2026.12.13 | 가격: 가격 정보 없음 | 관람연령: 관람연령 정보 없음 | 러닝타임: 정보 없음 | 출처: user."
        }
      ]
    }
  ],
  "noEvidence": false,
  "parsed": {
    "conditions": {
      "city": null,
      "region": null,
      "activity_type": "러닝",
      "date_preset": "nextweekend",
      "date_from": null,
      "date_to": null,
      "max_cost": null,
      "free_only": false,
      "age_months": null,
      "max_runtime": null,
      "unsupported_preferences": []
    },
    "confidence": 0.92
  },
  "dropped": [],
  "trace": {
    "conditions": {
      "city": null,
      "region": null,
      "activity_type": "러닝",
      "date_preset": "nextweekend",
      "date_from": null,
      "date_to": null,
      "max_cost": null,
      "free_only": false,
      "age_months": null,
      "max_runtime": null,
      "unsupported_preferences": []
    },
    "candidates": 1,
    "retrieved": [
      {
        "chunk_id": "1-meta-0",
        "score": 0.9
      }
    ],
    "prompt_version": "v3",
    "model": "fake-llm",
    "tokens": {
      "prompt_tokens": 0,
      "completion_tokens": 0
    },
    "timings_ms": {
      "parse": 0,
      "filter": 0,
      "embed": 0,
      "search": 0,
      "generate": 0,
      "verify": 0
    },
    "reason": null,
    "cache_hit": false
  },
  "log_id": 2
}
```

sentences[].refs는 sources 배열의 1부터 시작하는 번호다. 화면에서는 문장과 해당 출처 카드를 연결한다.
sources[].activity.title은 HTML 기호를 최대 두 번 푼 값이다. DB 원본은 바꾸지 않는다.
parsed는 정리된 conditions와 confidence만 포함한다. /ai/parse와 같은 날짜 조건을 쓴다.
trace는 검색·필터·모델·검증 진단용이며 실행마다 시간·점수·토큰 수가 달라진다.
dropped에는 제거한 문장의 text와 reason이 들어간다. log_id는 기록 저장 실패 시 null이다.

검증 실패 예(200, 나머지 필드는 위 응답 구조와 동일):

```json
{
  "sentences": [
    {
      "text": "제공된 자료에서 확인할 수 없어요.",
      "refs": []
    }
  ],
  "noEvidence": true,
  "dropped": [
    {
      "text": "사용자 야간 러닝도 열려요.",
      "reason": "출처에 없는 행사 '사용자 야간 러닝'"
    }
  ],
  "trace": {
    "reason": "verification_failed"
  }
}
```

noEvidence=true이면 근거 있는 추천으로 표시하지 않는다. 후보가 없을 때는 sources=[]와
"조건에 맞는 진행 중 행사가 없어요"가 내려오며 trace.reason은 no_candidates다.
그 밖에 no_hits, low_similarity, verification_failed를 진단 사유로 사용한다.
명시적인 과거 질문은 include_ended=false여도 종료 행사를 포함할 수 있다.

## 오류 응답

입력 길이·자료형 오류는 422(detail 배열), 호출 한도 초과는 429(Retry-After 헤더),
키 미설정·상위 모델 오류·출력 형식 오류 등은 503이다.
/ai/ask는 조건 추출 실패 시 빈 조건으로 검색을 이어 갈 수 있으며 trace.parse_error에 오류 코드를 남긴다.

```json
{
  "detail": {
    "code": "not_configured",
    "message": "AI 모델이 환경변수에 설정되어 있지 않아요."
  }
}
```
