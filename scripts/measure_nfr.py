"""비기능 측정: 배포(또는 로컬) 서버의 응답 시간·첫 요청 지연·캐시 효과·보호 장치를 재서 표로 남긴다.

기본 측정은 GET 요청만 보내서 AI 무료 한도를 쓰지 않는다.
--ai를 켜면 질문 답변(/ai/ask)을 질문마다 2번(처음·캐시) 불러 AI 한도를 질문 수만큼 쓴다.
--burst를 켜면 분당 한도를 확인하려고 조건 추출(/ai/parse)을 한도+2번 빠르게 부른다 (AI 한도를 최대 한도 수만큼 씀).
발표 당일(12/15)에는 --ai·--burst를 쓰지 않는다 (docs/ai/NFR.md).

사용 예 (저장소 루트에서):
  python scripts/measure_nfr.py                                  # 배포 서버, GET만 5번씩
  python scripts/measure_nfr.py --base http://127.0.0.1:8000 --runs 10
  python scripts/measure_nfr.py --ai --questions "이번 주말 서울 공연 알려줘" "대전 무료 전시 있어?"

결과는 eval/results/<날짜시각>_nfr.md(사람이 읽는 표)와 .json(원자료)에 저장한다.
"""

import argparse
import json
import math
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE = "https://baf60081-team9-1.onrender.com"
# 데이터에 있는 특정 행사명을 넣지 않은 일반 질문 (지어낸 행사 없음)
DEFAULT_QUESTIONS = ["이번 주말 서울에서 볼 만한 공연 알려줘", "대전에서 무료로 갈 수 있는 전시 있어?"]


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(len(ordered) * q)) - 1]


def timed(client, method, url, **kwargs):
    started = time.perf_counter()
    try:
        response = client.request(method, url, **kwargs)
        return response, round((time.perf_counter() - started) * 1000, 1), None
    except httpx.HTTPError as exc:
        return None, round((time.perf_counter() - started) * 1000, 1), type(exc).__name__


def summarize(name, samples):
    ok = [s["ms"] for s in samples if s["status"] == 200]
    return {
        "name": name,
        "count": len(samples),
        "ok": len(ok),
        "p50_ms": percentile(ok, 0.5),
        "p95_ms": percentile(ok, 0.95),
        "max_ms": max(ok) if ok else None,
        "statuses": sorted({str(s["status"]) for s in samples}),
    }


def repeat(client, name, method, path, runs, **kwargs):
    samples = []
    for _ in range(runs):
        response, ms, error = timed(client, method, path, **kwargs)
        samples.append({"status": response.status_code if response is not None else error, "ms": ms,
                        "bytes": len(response.content) if response is not None else 0})
    row = summarize(name, samples)
    row["avg_kb"] = round(statistics.mean(s["bytes"] for s in samples) / 1024, 1) if samples else 0
    return row


def measure(args):
    report = {"base": args.base, "started_at": datetime.now().isoformat(timespec="seconds"), "runs": args.runs}
    with httpx.Client(base_url=args.base, timeout=args.timeout, headers={"user-agent": "team9-nfr-measure"}) as client:
        # 1) 첫 요청: 서버가 잠들어 있었다면 깨어나는 시간이 그대로 보인다.
        response, ms, error = timed(client, "GET", "/health")
        report["first_request"] = {"status": response.status_code if response is not None else error, "ms": ms,
                                   "note": "서버가 잠들어 있었다면 깨어나는 시간 포함"}
        # 2) 깨어 있을 때 반복
        rows = [
            repeat(client, "GET /health (서버만)", "GET", "/health", args.runs),
            repeat(client, "GET /health/deep (DB·자료 확인)", "GET", "/health/deep", args.runs),
            repeat(client, "GET /activities?limit=2000 (첫 화면 자료)", "GET", "/activities", args.runs, params={"limit": 2000}),
            repeat(client, "GET /ai/status", "GET", "/ai/status", args.runs),
        ]
        report["endpoints"] = rows
        deep, _, _ = timed(client, "GET", "/health/deep")
        if deep is not None and deep.status_code in (200, 503):
            body = deep.json()
            report["health"] = {k: body.get(k) for k in ("status", "db", "data", "warnings")}
            report["health"]["usage_today"] = (body.get("ai") or {}).get("usage_today")
        else:
            report["health"] = {"note": f"/health/deep 없음 (HTTP {deep.status_code if deep is not None else '오류'}) — 이 기능이 배포되기 전 서버"}

        # 3) AI 질문: 처음과 같은 질문 다시(캐시)
        if args.ai:
            asks = []
            for question in args.questions:
                for attempt in ("처음", "캐시"):
                    response, ms, error = timed(client, "POST", "/ai/ask", json={"question": question})
                    body = response.json() if response is not None and response.headers.get("content-type", "").startswith("application/json") else {}
                    trace = body.get("trace") or {}
                    asks.append({"question": question, "attempt": attempt, "ms": ms,
                                 "status": response.status_code if response is not None else error,
                                 "cache_hit": trace.get("cache_hit"), "timings_ms": trace.get("timings_ms"),
                                 "code": (body.get("detail") or {}).get("code") if isinstance(body.get("detail"), dict) else None})
                    time.sleep(args.sleep)
            report["ask"] = asks
            report["ask_summary"] = {
                "live": summarize("질문 답변 (처음)", [a for a in asks if a["attempt"] == "처음"]),
                "cache": summarize("질문 답변 (캐시)", [a for a in asks if a["attempt"] == "캐시"]),
            }

        # 4) 분당 한도: 한도+2번 빠르게 → 429가 나와야 정상
        if args.burst:
            status = client.get("/ai/status").json()
            limit = (status.get("limits") or {}).get("per_ip_per_minute", 10)
            codes = []
            for i in range(limit + 2):
                response, ms, error = timed(client, "POST", "/ai/parse", json={"text": f"서울 공연 {i}"})
                codes.append(response.status_code if response is not None else error)
            report["burst"] = {"limit": limit, "codes": codes, "blocked": codes.count(429)}
    report["finished_at"] = datetime.now().isoformat(timespec="seconds")
    return report


def fmt(ms):
    return "–" if ms is None else (f"{ms / 1000:.2f}초" if ms >= 1000 else f"{ms:.0f}ms")


def to_markdown(r):
    lines = [f"# 비기능 측정 결과 ({r['started_at']})", "", f"- 대상: `{r['base']}` · 반복 {r['runs']}번", ""]
    f = r["first_request"]
    lines += ["## 첫 요청", "", f"- `GET /health` → {f['status']} · **{fmt(f['ms'])}** ({f['note']})", ""]
    lines += ["## 깨어 있을 때 응답 시간", "", "| 요청 | 성공 | p50 | p95 | 최대 | 평균 크기 | 상태 |", "|---|---|---|---|---|---|---|"]
    for row in r["endpoints"]:
        lines.append(f"| {row['name']} | {row['ok']}/{row['count']} | {fmt(row['p50_ms'])} | {fmt(row['p95_ms'])} | "
                     f"{fmt(row['max_ms'])} | {row['avg_kb']}KB | {', '.join(row['statuses'])} |")
    h = r.get("health") or {}
    lines += ["", "## 서버 상태 (/health/deep)", ""]
    if "note" in h:
        lines.append(f"- {h['note']}")
    else:
        data = h.get("data") or {}
        lines += [f"- 상태: **{h.get('status')}** · DB {fmt((h.get('db') or {}).get('latency_ms'))}",
                  f"- 마지막 수집: {data.get('last_collect_at')} ({data.get('age_hours')}시간 전) · 진행 중 {data.get('ongoing')}건",
                  f"- 오늘 AI 사용량(추정): {(h.get('usage_today') or {}).get('used')} / {(h.get('usage_today') or {}).get('public_limit')}건",
                  f"- 설정 경고: {', '.join(h.get('warnings') or []) or '없음'}"]
    if "ask_summary" in r:
        s = r["ask_summary"]
        lines += ["", "## 질문 답변: 처음 vs 캐시", "", "| 구분 | 성공 | p50 | p95 |", "|---|---|---|---|"]
        for key in ("live", "cache"):
            lines.append(f"| {s[key]['name']} | {s[key]['ok']}/{s[key]['count']} | {fmt(s[key]['p50_ms'])} | {fmt(s[key]['p95_ms'])} |")
        lines += ["", "| 질문 | 구분 | 상태 | 시간 | 캐시 | 단계별(ms) |", "|---|---|---|---|---|---|"]
        for a in r["ask"]:
            lines.append(f"| {a['question']} | {a['attempt']} | {a['status']}{' ' + a['code'] if a.get('code') else ''} | "
                         f"{fmt(a['ms'])} | {a['cache_hit']} | {a['timings_ms']} |")
    if "burst" in r:
        b = r["burst"]
        lines += ["", "## 분당 한도 확인", "", f"- 한도 {b['limit']}번 → {len(b['codes'])}번 보냄: {b['codes']} (429 {b['blocked']}번)"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="비기능 측정 (응답 시간·첫 요청·캐시·분당 한도)")
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=90.0, help="요청 하나를 기다리는 최대 초 (서버 깨우기 포함)")
    parser.add_argument("--ai", action="store_true", help="질문 답변도 잰다 (AI 한도 사용)")
    parser.add_argument("--questions", nargs="+", default=DEFAULT_QUESTIONS)
    parser.add_argument("--sleep", type=float, default=2.0, help="AI 질문 사이 대기 초")
    parser.add_argument("--burst", action="store_true", help="분당 한도가 429로 막는지 확인 (AI 한도 사용)")
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "results")
    args = parser.parse_args()
    if not 1 <= args.runs <= 50:
        sys.exit("--runs는 1~50 사이로 주세요.")
    report = measure(args)
    args.out.mkdir(parents=True, exist_ok=True)
    stem = datetime.now().strftime("%Y%m%d_%H%M%S") + "_nfr"
    (args.out / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = to_markdown(report)
    (args.out / f"{stem}.md").write_text(markdown, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(markdown)
    print(f"저장: {args.out / (stem + '.md')}")


if __name__ == "__main__":
    main()
