"""조건 추출부터 자료 검색·답변 검증·호출 기록까지 연결한다."""
import re
from datetime import date, datetime, time
from time import perf_counter

from sqlalchemy import func, or_

from app.ai import guard, llm
from app.ai.chunking import build_chunks, value
from app.ai.embed import get_embedder
from app.ai.filters import allowed_ids, min_cost
from app.ai.logs import record_log
from app.ai.parse import parse_text
from app.ai.prompts import get_prompt, get_prompt_version
from app.ai.schemas import AskLLMOut, ParseLLMOut, ParseResponse
from app.ai.store import get_store
from app.ai.verify import REFUSAL, SourceDoc, verify
from app.collectors.common import unescape_text
from app.config import get_settings
from app.models import Activity, KST, now_kst
from app.schemas import ActivityOut


def ask(db, question, include_ended=False, today: date | None = None, *, strict_rate_limit=False):
    settings = get_settings()
    today = today or now_kst().date()
    if isinstance(today, datetime):
        today = today.astimezone(KST).date() if today.tzinfo else today.date()
    question = " ".join(question.split())
    include_ended = include_ended or bool(re.search(r"예전|지난|작년|과거|했었|끝난|열렸던|열렸어|했던|였어", question))
    version = get_prompt_version("ask")
    key = ("ask", version, settings.rag_config, question, include_ended, today,
           settings.rag_min_sim, settings.rag_top_k, settings.llm_model, settings.llm_fallback_model)
    cached = llm.cache_get(key)
    if cached is not None:
        meta = dict(cache_hit=True, model=cached["trace"]["model"])
        cached["trace"]["cache_hit"] = True
        cached["trace"]["tokens"] = {"prompt_tokens": 0, "completion_tokens": 0}
        cached["trace"]["timings_ms"] = {stage: 0 for stage in cached["trace"]["timings_ms"]}
        cached["log_id"] = record_log(db, "/ai/ask", question, version, meta, ok=True,
                                      grounded=not cached["noEvidence"], dropped_count=len(cached["dropped"]))
        return cached
    trace = dict(conditions={}, candidates=0, retrieved=[], prompt_version=version, model=None,
                 tokens={"prompt_tokens": 0, "completion_tokens": 0},
                 timings_ms={stage: 0 for stage in ("parse", "filter", "embed", "search", "generate", "verify")},
                 reason=None, cache_hit=False)
    total_started = perf_counter()
    meta = {}

    def timed(stage, fn):
        started = perf_counter()
        try:
            return fn()
        finally:
            trace["timings_ms"][stage] = round((perf_counter()-started)*1000, 3)

    def finish(sentences, sources, no_evidence, dropped=None, reason=None):
        trace["reason"] = reason
        result = dict(sentences=sentences, sources=sources, noEvidence=no_evidence,
                      parsed={"conditions": parsed.conditions.model_dump(), "confidence": parsed.confidence},
                      dropped=dropped or [], trace=trace, log_id=None)
        log_meta = dict(meta, latency_ms=round((perf_counter()-total_started)*1000),
                        prompt_tokens=trace["tokens"]["prompt_tokens"], completion_tokens=trace["tokens"]["completion_tokens"])
        result["log_id"] = record_log(db, "/ai/ask", question, version, log_meta, ok=True,
                                      grounded=not no_evidence, dropped_count=len(result["dropped"]))
        if "parse_error" not in trace and reason != "verification_failed":
            llm.cache_put(key, result)
        return result

    try:
        # 조건 추출은 실패해도 빈 조건으로 이어 가므로, 답변 생성 몫을 남기도록 짧은 마감을 준다.
        with guard.deadline(settings.ai_parse_budget):
            parsed = timed("parse", lambda: parse_text(question, settings.ask_parse_version, today=today))
    except llm.LLMError as exc:
        # 하루 예산이 바닥났으면 답변 생성도 못 하므로 임베딩을 낭비하지 않고 바로 멈춘다.
        if exc.code == "daily_budget" or (strict_rate_limit and exc.code == "rate_limit"):
            raise
        trace["parse_error"] = exc.code
        parsed = ParseResponse(conditions=ParseLLMOut(city=None, region=None, activity_type=None, date_preset=None),
                               confidence=0.35, recognized=0, server_fixes=[], meta={})
    trace["conditions"] = parsed.conditions.model_dump()
    trace["tokens"] = {key: parsed.meta.get(key, 0) for key in trace["tokens"]}
    ids = timed("filter", lambda: allowed_ids(db, parsed.conditions, include_ended, today, trace=trace))
    trace["candidates"] = len(ids) if ids is not None else db.query(Activity).count()
    if ids == []:
        return finish([{"text": "조건에 맞는 진행 중 행사가 없어요", "refs": []}], [], True, reason="no_candidates")
    qvec = timed("embed", lambda: get_embedder(retry_delays=(3,)).embed_texts([question], "query")[0])
    store = get_store()
    hits = timed("search", lambda: store.search(settings.rag_config, qvec, ids, settings.rag_top_k*5))
    trace["retrieved"] = [dict(chunk_id=h.chunk_id, score=h.score) for h in hits]
    if not hits or hits[0].score < settings.rag_min_sim:
        return finish([{"text": REFUSAL, "refs": []}], [], True, reason="low_similarity" if hits else "no_hits")
    sources, docs = build_sources(db, hits, settings.rag_config, settings.rag_top_k)
    if not docs:
        return finish([{"text": REFUSAL, "refs": []}], [], True, reason="no_hits")
    prompt = get_prompt("ask", version)
    context = "\n\n".join(f"<자료 {d.ref}>\n{d.text}\n</자료 {d.ref}>" for d in docs)
    out, meta = timed("generate", lambda: llm.call_structured(
        AskLLMOut, prompt["system"], prompt["user_template"].format(question=question, sources=context),
        temperature=prompt["temperature"], max_tokens=1500,
    ))
    trace["model"] = meta.get("model")
    for name in trace["tokens"]:
        trace["tokens"][name] += meta.get(name, 0)
    result = timed("verify", lambda: verify(out, docs, other_titles=active_titles(db, today), question=question))
    normal_refusal = bool(out.sentences) and not result.dropped and all(
        s.text.strip() == REFUSAL for s in out.sentences)
    reason = None if result.grounded else "no_evidence" if normal_refusal else "verification_failed"
    if not result.grounded:
        unknown = price_unknown_answer(parsed.conditions, trace.get("price_unknown", 0), [d.activity for d in docs])
        if unknown:
            return finish(unknown, sources, False, result.dropped, reason="price_unknown")
    return finish([s.model_dump() for s in result.kept], sources, not result.grounded, result.dropped, reason=reason)


def _josa(word, with_final, without_final):
    last = word[-1] if word else ""
    has_final = "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 > 0
    return word + (with_final if has_final else without_final)


def price_unknown_answer(conditions, unknown, activities):
    """무료·예산 조건인데 자료에 가격이 없어 거절된 경우, '없다'가 아니라 '가격을 모른다'고 코드가 알려 준다.

    공공 API(특히 한국문화정보원 전시)는 관람료를 주지 않는 경우가 많다. 문장은 DB 값만으로 만들어
    지어낼 여지가 없다."""
    if not (conditions.free_only or conditions.max_cost is not None) or not unknown or not activities:
        return None
    if any(min_cost(a) is not None for a in activities):
        return None
    kind = conditions.activity_type or "행사"
    where = f"{conditions.city} " if conditions.city else ""
    condition = "무료로" if conditions.free_only or conditions.max_cost == 0 else f"{conditions.max_cost:,}원 이하로"
    examples = []
    for a in activities[:3]:
        start, end = (value(a, "starts_at"), value(a, "ends_at"))
        period = " ~ ".join(dict.fromkeys(d.strftime("%Y.%m.%d") for d in (start, end) if d))
        detail = ", ".join(x for x in (value(a, "place"), period) if x)
        examples.append(f"'{unescape_text(value(a, 'title', ''))}'" + (f"({detail})" if detail else ""))
    refs = list(range(1, len(examples) + 1))
    return [
        {"text": f"{condition} 확인된 {_josa(where + kind, '은', '는')} 자료에 없어요.", "refs": []},
        {"text": f"다만 가격 정보가 없는 {where}{_josa(kind, '이', '가')} {unknown}건 있어요. 예: {', '.join(examples)}.", "refs": refs},
        {"text": "관람료는 각 행사 안내에서 꼭 확인해 주세요.", "refs": []},
    ]


def active_titles(db, today):
    """다른 행사명 대조 목록은 DB·기준일별로 60초 동안 재사용한다."""
    key = ("active_titles", db.get_bind(), today)
    cached = llm.cache_get(key)
    if cached is not None and perf_counter() - cached[0] < 60:
        return cached[1]
    last = func.coalesce(Activity.ends_at, Activity.starts_at)
    titles = [title for (title,) in db.query(Activity.title).filter(
        or_(last.is_(None), last >= datetime.combine(today, time.min))).all()]
    llm.cache_put(key, (perf_counter(), titles))
    return titles


def build_sources(db, hits, config, top_k=3):
    """API와 실험에서 같은 메타·상세 조각을 문맥에 넣는다."""
    grouped = {}
    for hit in sorted(hits, key=lambda h: -h.score):
        grouped.setdefault(hit.activity_id, []).append(hit)
    sources, docs = [], []
    for aid, group in grouped.items():
        activity = db.get(Activity, aid)
        if activity is None:
            continue
        meta_chunk = build_chunks(activity, config)[0]
        chunks = [dict(chunk_id=meta_chunk.chunk_id, kind="meta", content=meta_chunk.content)]
        chunks.extend(dict(chunk_id=h.chunk_id, kind=h.kind, content=h.content)
                      for h in [h for h in group if h.kind != "meta"][:2])
        activity_out = ActivityOut.model_validate(activity).model_dump(mode="json")
        activity_out["title"] = unescape_text(activity_out["title"])
        sources.append(dict(activity=activity_out,
                            score=group[0].score, chunks=chunks))
        docs.append(SourceDoc(len(sources), activity, "\n".join(c["content"] for c in chunks)))
        if len(sources) >= top_k:
            break
    return sources, docs
