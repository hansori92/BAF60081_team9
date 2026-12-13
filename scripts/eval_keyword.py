"""키워드형 검색 평가: 지금(v3 조건 추출 + 기본 순서)과 개선(v4 + 취향어 의미 순위)을 같은 스냅샷으로 비교한다.

골든셋 30문항은 모두 문장형이라, 실사용자처럼 "크리스마스 데이트" 식으로 키워드만 넣는 검색을 잴 수 없었다.
- 문항: eval/keyword.jsonl (31개). rule = 제목·설명 규칙으로 정답, manual = 사람이 고른 정답.
  manual은 확실(expected_ids)과 애매(partial_ids)를 나눠, 엄격 점수(p@10)와 너그러운 점수(p@10 너그럽게)를 함께 낸다.
- 스냅샷: 12/06 코퍼스에는 이미지에서 읽은 소개 글(12/07~)이 없어 의미 순위가 낮게 나온다. 운영 DB에서 새로 받은
  스냅샷을 --corpus로 넘기는 것을 권한다 (정답 번호는 같은 activity_id라 그대로 쓸 수 있다).
- 기본 실행은 AI 답변 호출 없이 문항 파일의 '가정한 조건 추출'을 쓰고, 임베딩만 부른다 (스냅샷 색인은 eval/index 캐시 재사용).
- --llm 을 붙이면 조건 추출을 v3·v4로 실제 호출한다 (문항당 2건, 31문항이면 약 62건). 발표 당일에는 돌리지 않는다.
- 화면의 낱말 선호 점수(prefs.ts)는 빼고, 백엔드 의미 순위만 잰다.

예) python scripts/eval_keyword.py --fake      # 키 없이 흐름만 확인
    python scripts/eval_keyword.py             # 실제 임베딩, 가정한 조건 추출
    python scripts/eval_keyword.py --llm       # 조건 추출까지 실제 호출
"""
import argparse
import json
import re
import sys
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_rag import BASE_DATE, ROOT, CachedEmbedder, corpus_session, prepare_index, table  # noqa: E402

# web/src/ai.ts 의 NO_DATA 와 같아야 한다: 시설 유무처럼 설명이 비슷해도 보장할 수 없는 말은 의미 순위에서 뺀다
NO_DATA = re.compile(r"(반려견|강아지|주차)")
CONDITION_KEYS = ("city", "region", "activity_type", "date_preset", "date_from", "date_to", "max_cost", "free_only", "age_months", "max_runtime")


def meaning_terms(conditions):
    words = [w.strip() for w in conditions.get("unsupported_preferences", []) if w.strip() and not NO_DATA.search(w)]
    return list(dict.fromkeys(words))[:5]


def text_of(a):
    return " ".join(str(getattr(a, k, None) or "") for k in ("title", "description", "detail_text", "image_text", "place"))


def relevant_ids(item, activities):
    if item["kind"] == "manual":
        return set(item.get("expected_ids", []))
    if item["kind"] != "rule":
        return set()
    rx = re.compile(item["rule"], re.I)
    return {a.activity_id for a in activities if rx.search(text_of(a)) and (not item.get("type") or a.activity_type == item["type"])}


def default_order(activities, today):
    """/activities 정렬과 같게: 진행 중이면 오늘로 보고 시작 순 → 끝나는 날 순 → 번호 순"""
    base = datetime.combine(today, datetime.min.time())
    far = datetime.max
    def key(a):
        start = a.starts_at.replace(tzinfo=None) if a.starts_at else far
        end = a.ends_at.replace(tzinfo=None) if a.ends_at else far
        return (max(start, base), end, a.activity_id)
    return [a.activity_id for a in sorted(activities, key=key)]


def ranked(store, embedder, config, terms, ids, fallback):
    if not terms or not ids:
        return fallback, None
    qvec = embedder.embed_texts([" ".join(terms)], "query")[0]
    best = {}
    for hit in store.search(config, qvec, ids, min(len(ids) * 4, 4000)):
        if hit.activity_id not in best or hit.score > best[hit.activity_id]:
            best[hit.activity_id] = hit.score
    order = sorted(best, key=lambda i: (-best[i], i))
    order += [i for i in fallback if i not in best]
    return order, (max(best.values()) if best else None)


def metrics(order, relevant, trap, partial=frozenset()):
    top = order[:10]
    first = next((n for n, i in enumerate(top, 1) if i in relevant), None)
    lenient = relevant | partial
    return dict(
        candidates=len(order),
        p_at_10=round(sum(i in relevant for i in top) / len(top), 3) if top and relevant else None,
        p_at_10_lenient=round(sum(i in lenient for i in top) / len(top), 3) if top and lenient and partial else None,
        hit_at_3=int(first is not None and first <= 3) if relevant else None,
        first_rank=first,
        trap_in_top10=sum(i in trap for i in top) if trap else None,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description="키워드형 검색 평가 (기준일 2026-12-06 스냅샷)")
    ap.add_argument("--keywords", type=Path, default=ROOT / "eval/keyword.jsonl")
    ap.add_argument("--corpus", type=Path, default=ROOT / "eval/corpus_20261206.json")
    ap.add_argument("--index-dir", type=Path, default=ROOT / "eval/index")
    ap.add_argument("--results-dir", type=Path, default=ROOT / "eval/results")
    ap.add_argument("--config", default="C")
    ap.add_argument("--base-date", type=date.fromisoformat, default=BASE_DATE,
                    help="진행 중 여부를 가를 기준일. 새 스냅샷을 쓰면 그 스냅샷을 받은 날로 맞춘다 (예: 2026-12-12)")
    ap.add_argument("--fake", action="store_true", help="가짜 임베딩으로 흐름만 확인 (키·인터넷 필요 없음)")
    ap.add_argument("--llm", action="store_true", help="조건 추출 v3·v4를 실제로 호출")
    ap.add_argument("--embed-sleep", type=float, default=3.0)
    args = ap.parse_args(argv)

    items = [json.loads(l) for l in args.keywords.read_text(encoding="utf-8").splitlines() if l.strip()]
    from app.config import Settings, get_settings
    with ExitStack() as stack:
        stack.enter_context(patch.object(Settings, "model_config", dict(Settings.model_config, env_file=None)))
        get_settings.cache_clear()
        stack.callback(get_settings.cache_clear)
        settings = get_settings()
        settings.use_memory = True
        settings.rag_config = args.config
        from app.ai import llm
        from app.ai.embed import FakeEmbedder, get_embedder
        from app.ai.filters import allowed_ids
        from app.ai.parse import parse_text
        from app.ai.schemas import ParseLLMOut
        from app.models import Activity
        stack.callback(llm.cache_clear)
        if args.llm and args.fake:
            ap.error("--llm 과 --fake 는 같이 쓸 수 없어요.")
        identity = dict(model="FakeEmbedder" if args.fake else settings.embed_model, dimension=768)
        index_dir = args.index_dir / "fake" if args.fake else args.index_dir
        embedder = CachedEmbedder(FakeEmbedder() if args.fake else get_embedder(), index_dir / "emb_cache.npz", identity,
                                  embed_sleep=0 if args.fake else args.embed_sleep)
        embedder.seed_index(index_dir / "A.npz")
        rows = []
        with corpus_session(args.corpus) as db:
            store, _ = prepare_index(db, args.config, embedder, index_dir, identity)
            everything = db.query(Activity).all()
            by_id = {a.activity_id: a for a in everything}
            live = set(allowed_ids(db, ParseLLMOut(city=None, region=None, activity_type=None, date_preset=None), False, args.base_date))
            for item in items:
                relevant = relevant_ids(item, everything) & live
                partial = set(item.get("partial_ids", [])) & live
                trap = {a.activity_id for a in everything if item.get("trap_rule") and re.search(item["trap_rule"], a.title)} & live
                trap = (trap | (set(item.get("trap_ids", [])) & live)) - relevant - partial
                row = dict(id=item["id"], query=item["query"], axis=item["axis"], kind=item["kind"], relevant=len(relevant))
                for arm, version in (("before", "v3"), ("after", "v4")):
                    if args.llm:
                        parsed = parse_text(item["query"], version, today=args.base_date).conditions.model_dump()
                        source = "실측"
                    else:
                        parsed = item[f"assumed_{version}"]
                        source = "가정"
                    cond = ParseLLMOut(**parsed)
                    ids = allowed_ids(db, cond, False, args.base_date)
                    fallback = default_order([by_id[i] for i in ids], args.base_date)
                    terms = meaning_terms(parsed) if arm == "after" else []
                    # 화면과 같게: 조건도 취향어도 없으면(행사 이름·처음 보는 말) 입력 전체를 의미 검색어로
                    if arm == "after" and not terms and not parsed.get("unsupported_preferences") and not any(parsed.get(k) for k in CONDITION_KEYS):
                        terms = [item["query"][:30]]
                    order, top_sim = ranked(store, embedder, args.config, terms, ids, fallback)
                    m = metrics(order, relevant, trap, partial)
                    m.update(lost_by_filter=len(relevant - set(ids)) if relevant else None, terms=terms, top_sim=top_sim,
                             date=[parsed.get("date_from"), parsed.get("date_to")], parse=source,
                             top3=[by_id[i].title[:30] for i in order[:3]])
                    row[arm] = m
                expect = item.get("expect") or {}
                after = row["after"]
                checks = []
                if expect.get("no_terms"):
                    checks.append(not after["terms"])
                if "ignored" in expect:
                    said = item["assumed_v4"]["unsupported_preferences"] if not args.llm else parsed.get("unsupported_preferences", [])
                    checks.append(all(w in " ".join(said) and w not in " ".join(after["terms"]) for w in expect["ignored"]))
                if "date_from" in expect:
                    checks.append(after["date"] == [expect["date_from"], expect["date_to"]])
                row["check"] = None if not checks else all(checks)
                rows.append(row)
                print(f"{item['id']} {item['query']}: 전 p@10={row['before']['p_at_10']} → 후 {after['p_at_10']}, "
                      f"필터로 빠짐 {row['before']['lost_by_filter']}→{after['lost_by_filter']}", flush=True)
            embedder.save()

    def fmt(v):
        return "-" if v is None else v
    print(table(["문항", "키워드", "정답", "전 p@10", "후 p@10", "후 너그럽게", "전 hit@3", "후 hit@3", "빠짐 전→후", "함정 전→후", "확인"],
                [[r["id"], r["query"], r["relevant"], fmt(r["before"]["p_at_10"]), fmt(r["after"]["p_at_10"]), fmt(r["after"]["p_at_10_lenient"]),
                  fmt(r["before"]["hit_at_3"]), fmt(r["after"]["hit_at_3"]),
                  f"{fmt(r['before']['lost_by_filter'])}→{fmt(r['after']['lost_by_filter'])}",
                  f"{fmt(r['before']['trap_in_top10'])}→{fmt(r['after']['trap_in_top10'])}",
                  {None: "-", True: "통과", False: "실패"}[r["check"]]] for r in rows]))
    scored = [r for r in rows if r["relevant"]]
    avg = lambda arm, k: round(sum(r[arm][k] for r in scored) / len(scored), 3) if scored else None
    summary = dict(scored=len(scored), p_at_10=dict(before=avg("before", "p_at_10"), after=avg("after", "p_at_10")),
                   hit_at_3=dict(before=avg("before", "hit_at_3"), after=avg("after", "hit_at_3")),
                   lost_by_filter=dict(before=sum(r["before"]["lost_by_filter"] for r in scored),
                                       after=sum(r["after"]["lost_by_filter"] for r in scored)),
                   controls=[(r["id"], r["check"]) for r in rows if r["check"] is not None])
    print(json.dumps(summary, ensure_ascii=False))
    args.results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{stamp}_keyword_{'fake' if args.fake else ('llm' if args.llm else 'assumed')}"
    (args.results_dir / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (args.results_dir / f"{name}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
