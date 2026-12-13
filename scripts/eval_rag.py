"""고정된 행사 스냅샷으로 검색·답변·거절 기준을 비교한다. 키는 환경변수로만 받는다."""
import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
import hashlib
import math
import json
from pathlib import Path
import re
from statistics import mean, median
import sys
from time import perf_counter, sleep
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
BASE_DATE = date(2026, 12, 6)


class CachedEmbedder:
    """설정 이름 대신 실제 API 입력을 키로 삼아 문서·질문 벡터를 재사용한다."""
    def __init__(self, embedder, path, identity, *, embed_sleep=3.0):
        from app.ai.embed import GeminiEmbedder

        self.embedder = embedder
        self.path = Path(path)
        self.identity = dict(identity)
        self.real = isinstance(embedder, GeminiEmbedder)
        self.embed_sleep = embed_sleep
        self.called = False
        self.dirty = False
        self.vectors = {}
        if self.real:
            # Gemini 내부 재시도만 사용해 재시도가 겹치지 않게 한다 (총 4회 시도).
            embedder.retry_delays = (30, 60, 90)
        if self.path.exists():
            with np.load(self.path, allow_pickle=False) as data:
                keys, vectors = data["keys"], data["vectors"]
                self._validate(vectors, len(keys))
                self.vectors = {str(key): vector.tolist() for key, vector in zip(keys, vectors)}

    def key(self, final_input, kind):
        raw = f"{self.identity['model']}|{self.identity['dimension']}|{kind}|{final_input}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _validate(self, vectors, count):
        array = np.asarray(vectors, dtype=np.float64)
        if array.shape != (count, self.identity["dimension"]) or not np.isfinite(array).all():
            raise ValueError("캐시 벡터의 개수·차원·숫자가 맞지 않아요.")
        return array

    def save(self):
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".npz.tmp")
        with temporary.open("wb") as handle:
            np.savez_compressed(handle, keys=np.asarray(list(self.vectors)),
                                vectors=np.asarray(list(self.vectors.values()), dtype=np.float64))
        temporary.replace(self.path)
        self.dirty = False

    def seed_index(self, path):
        """기존 색인의 원문·제목으로 document 접두어를 정확히 복원한다."""
        from app.ai.embed import _inputs

        path = Path(path)
        stamp = path.with_suffix(".json")
        if not path.exists() or (stamp.exists() and json.loads(stamp.read_text(encoding="utf-8")) != self.identity):
            return 0
        added = 0
        with np.load(path, allow_pickle=False) as data:
            if not {"metadata", "vectors"}.issubset(data.files):
                return 0
            metadata = json.loads(str(data["metadata"]))
            vectors = self._validate(data["vectors"], len(metadata))
            for row, vector in zip(metadata, vectors):
                chunk = row.get("chunk", {})
                if not {"content", "kind", "title"}.issubset(chunk):
                    continue
                final_input = _inputs([chunk["content"]], "document", [chunk["title"]])[0]
                key = self.key(final_input, "document")
                if key not in self.vectors:
                    self.vectors[key] = vector.tolist()
                    added += 1
        self.dirty = self.dirty or bool(added)
        self.save()
        return added

    def embed_texts(self, texts, kind, titles=None):
        from app.ai.embed import _inputs

        keys = [self.key(text, kind) for text in _inputs(texts, kind, titles)]
        missing = {}
        for index, key in enumerate(keys):
            if key not in self.vectors:
                missing.setdefault(key, index)
        pending = list(missing.items())
        for start in range(0, len(pending), 50):
            batch = pending[start:start+50]
            if self.real and self.called and self.embed_sleep:
                sleep(self.embed_sleep)
            batch_titles = [titles[i] for _, i in batch] if titles is not None else None
            vectors = self.embedder.embed_texts([texts[i] for _, i in batch], kind, batch_titles)
            vectors = self._validate(vectors, len(batch))
            self.called = True
            for (key, _), vector in zip(batch, vectors):
                self.vectors[key] = vector.tolist()
            self.dirty = True
            # 질문도 성공한 묶음마다 다음 요청 전에 디스크에 남긴다.
            self.save()
        return [list(self.vectors[key]) for key in keys]


def empty_conditions():
    from app.ai.schemas import ParseLLMOut
    return ParseLLMOut(city=None, region=None, activity_type=None, date_preset=None)


@contextmanager
def corpus_session(path):
    """목록 번호와 상세 칸을 보존하고 운영 DB와 분리된 SQLite에 넣는다."""
    from sqlalchemy import DateTime, create_engine
    from sqlalchemy.orm import Session
    from app.database import Base
    from app.models import Activity

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            for raw in json.loads(Path(path).read_text(encoding="utf-8")):
                row = dict(raw.get("activity", raw))
                detail = raw.get("detail") or row.pop("detail", None) or {}
                row.update(detail)
                values = {}
                for column in Activity.__table__.columns:
                    if column.name not in row:
                        continue
                    value = row[column.name]
                    if value is not None and isinstance(column.type, DateTime) and isinstance(value, str):
                        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if column.name == "intro_images" and isinstance(value, list):
                        value = json.dumps(value, ensure_ascii=False)
                    values[column.name] = value
                db.add(Activity(**values))
            db.commit()
            yield db
    finally:
        engine.dispose()


def prepare_index(db, config, embedder, directory, identity, progress=print):
    from app.ai.indexer import index_activities
    from app.ai.store import MemoryStore
    from app.models import Activity

    directory = Path(directory)
    path = directory / f"{config}.npz"
    stamp = path.with_suffix(".json")
    compatible = path.exists() and (not stamp.exists() or json.loads(stamp.read_text(encoding="utf-8")) == identity)
    store = MemoryStore.load(path) if compatible else MemoryStore()
    progress(f"색인 {config}: {'저장본 불러옴' if compatible else '새로 만듦'} ({path})")
    activities = db.query(Activity).order_by(Activity.activity_id).all()
    def checkpoint():
        if isinstance(embedder, CachedEmbedder):
            embedder.save()
        directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".npz.tmp")
        store.save(temporary)
        temporary.replace(path)
        temporary_stamp = stamp.with_suffix(".json.tmp")
        temporary_stamp.write_text(json.dumps(identity, ensure_ascii=False), encoding="utf-8")
        temporary_stamp.replace(stamp)

    # 모델이 바뀐 경우에도 빈 색인과 새 모델 기록을 먼저 함께 남긴다.
    checkpoint()
    try:
        stats = index_activities(activities, store, embedder, config, progress=progress, on_batch=checkpoint)
    finally:
        checkpoint()
    keep = {a.activity_id for a in activities}
    stale = {h.activity_id for h in store.search(config, [0.0]*768, None, store.count(config))} - keep
    for aid in stale:
        stats["deleted"] += store.delete_missing(config, aid, [])
    checkpoint()
    progress(f"색인 {config} 완료: 조각 {stats['chunks_total']}, 새 임베딩 {stats['embedded']}, "
             f"같은 내용 건너뜀 {stats['skipped_same']}, 삭제 {stats['deleted']}")
    return store, stats


def retrieval_metrics(ranking, expected):
    expected = set(expected)
    if not expected:
        return dict(hit_at_1=None, hit_at_3=None, mrr=None, first_rank=None)
    first = next((i for i, aid in enumerate(ranking[:10], 1) if aid in expected), None)
    return dict(hit_at_1=int(first == 1), hit_at_3=int(first is not None and first <= 3),
                mrr=1/first if first else 0.0, first_rank=first)


def retrieve(db, store, embedder, config, questions, today=BASE_DATE, progress=print):
    """조건 추출 호출 없이 종료 여부만 거르고 행사별 최고 조각 점수로 순위를 매긴다."""
    from app.ai.ask import build_sources
    from app.ai.filters import allowed_ids

    rows = []
    for question in questions:
        ids = allowed_ids(db, empty_conditions(), question.get("include_ended", False), today)
        vector = embedder.embed_texts([question["question"]], "query")[0]
        hits = store.search(config, vector, ids, store.count(config))
        ranking, scores = [], []
        for hit in hits:
            if hit.activity_id not in ranking:
                ranking.append(hit.activity_id)
                scores.append(hit.score)
        # API가 받는 상위 15개 조각으로 같은 메타 + 상세 최대 2개 문맥을 만든다.
        sources, docs = build_sources(db, hits[:15], config, 3)
        context_chars = sum(len(d.text) for d in docs)
        row = dict(question, ranking=ranking[:10], scores=scores[:10], top_score=scores[0] if scores else None,
                   context_chars=context_chars, context_activity_ids=[s["activity"]["activity_id"] for s in sources],
                   **retrieval_metrics(ranking, question.get("expected_activity_ids", [])))
        rows.append(row)
        progress(f"검색 {config} {question['id']}: 순위 {ranking[:3]}, 첫 정답 {row['first_rank'] or '-'}")
    return rows


def summarize_retrieval(rows):
    scored = [row for row in rows if row["hit_at_3"] is not None]
    result = {name: mean(row[name] for row in scored) if scored else None
              for name in ("hit_at_1", "hit_at_3", "mrr")}
    result.update(scored=len(scored), context_chars=mean(r["context_chars"] for r in scored) if scored else None)
    result["by_type"] = {}
    for kind in ("detail", "condition", "compare", "trap"):
        group = [r for r in scored if r["type"] == kind]
        result["by_type"][kind] = dict(count=len(group), hit_at_3=mean(r["hit_at_3"] for r in group) if group else None)
    return result


DATE_FORMS = re.compile(r"(\d{4})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*일?")


def same_dates(text):
    """'2026년 12월 10일'과 '2026.12.10'을 같은 날짜로 본다."""
    return DATE_FORMS.sub(lambda m: f"{int(m[1])}.{int(m[2])}.{int(m[3])}", text)


def diagnose(question, result):
    from app.ai.verify import norm

    expected = set(question.get("expected_activity_ids", []))
    source_ids = {s["activity"]["activity_id"] for s in result["sources"]}
    text = norm(same_dates(" ".join(s["text"] for s in result["sentences"])))
    values = question.get("expect_contains", [])
    # 행사명 끝의 지역 꼬리표('[대전]')는 답에서 생략해도 같은 행사로 본다.
    matched = [v for v in values if norm(same_dates(re.sub(r"\s*\[[^\[\]]+\]\s*$", "", v))) in text]
    search_ok = bool(expected & source_ids) if expected else None
    forbidden = [v for v in question.get("must_not_contain", []) if norm(v) in text]
    # 정식 거절은 검증 실패가 아니다. 문장이 드롭되었거나, 답했는데 검증에서 막힌 경우만 실패.
    refused = result["noEvidence"] and not result.get("dropped")
    verify_ok = refused or (not result.get("dropped") and result.get("trace", {}).get("reason") != "verification_failed")
    if forbidden:
        diagnosis = "생성 문제"
    elif not expected and not question.get("should_refuse", False) and question.get("must_not_contain"):
        diagnosis = "정상" if verify_ok else "생성 문제"
    elif question.get("should_refuse", False):
        diagnosis = "정상" if result["noEvidence"] else "생성 문제"
    elif not expected:
        diagnosis = "판단 보류"
    elif not search_ok:
        diagnosis = "검색 문제"
    elif result["noEvidence"] or len(matched) != len(values):
        diagnosis = "생성 문제"
    else:
        diagnosis = "정상"
    return dict(diagnosis=diagnosis, search_ok=search_ok, answered=not result["noEvidence"],
                contains_count=len(matched), contains_total=len(values), contains_matched=matched, forbidden_matched=forbidden, verify_ok=verify_ok,
                correct=None if diagnosis == "판단 보류" else diagnosis == "정상")


def eval_provider(settings, name):
    """고른 모델만 사용한다. 예비 모델 단독 설정도 허용한다."""
    from app.ai.llm import LLMError, Provider
    prefix = "llm_fallback_" if name == "fallback" else "llm_"
    values = [getattr(settings, prefix + field) for field in ("base_url", "api_key", "model", "reasoning")]
    if not all(values[:3]):
        raise LLMError("not_configured", f"{name} 모델이 환경변수에 설정되어 있지 않아요.")
    return Provider(name, *values)


def fake_structured(schema, system, user, **kwargs):
    """정답표를 보지 않는 단순 대역. 실제 품질 대신 전체 연결을 확인한다."""
    from app.ai.schemas import ParseLLMOut
    from app.ai.verify import REFUSAL
    from app.collectors.common import AREAS

    meta = dict(provider="fake", model="fake-llm", latency_ms=0, prompt_tokens=0,
                completion_tokens=0, fallback_used=False, retried=False)
    if schema is ParseLLMOut:
        user = re.sub(r"^오늘: [^\n]*\n", "", user)
        out = empty_conditions()
        for city, area in AREAS.items():
            if city in user:
                out.city = city
            for region in area["gu"]:
                if region in user:
                    out.region = region
        out.activity_type = next((kind for kind in ("러닝", "전시", "축제", "공연") if kind in user), None)
        out.free_only = "무료" in user
        for token, preset in (("다음 주말", "nextweekend"), ("다음 주", "nextweek"), ("이번 주말", "weekend"), ("내일", "tomorrow"),
                              ("오늘", "today"), ("이번 달", "month")):
            if token in user:
                out.date_preset = preset
                break
        return out, meta
    documents = re.findall(r"<자료 (\d+)>\n(.*?)\n</자료 \1>", user, re.S)
    sentences, evidence = [], []
    for ref, text in documents[:3]:
        quote = text.split("\n", 1)[0]
        sentences.append(dict(text=quote, refs=[int(ref)]))
        evidence.append(dict(ref=int(ref), quote=quote))
    return schema(sentences=sentences or [dict(text=REFUSAL, refs=[])], grounded=bool(documents), evidence=evidence), meta


def answer(db, store, embedder, questions, *, repeat=1, delay=8.0, today=BASE_DATE):
    from app.ai import ask as pipeline, llm

    rows = []
    with patch.object(pipeline, "get_store", return_value=store), patch.object(pipeline, "get_embedder", return_value=embedder):
        for index, question in enumerate(questions):
            for iteration in range(1, repeat+1):
                if (index or iteration > 1) and delay:
                    sleep(delay)
                # 반복마다 조건 추출과 생성도 다시 실행해 모델의 흔들림을 측정한다.
                llm.cache_clear()
                started = perf_counter()
                result, error = None, None
                for attempt in range(2):
                    try:
                        result = pipeline.ask(db, question["question"], question.get("include_ended", False),
                                              today=today, strict_rate_limit=True)
                        break
                    except llm.LLMError as exc:
                        if exc.code in ("rate_limit", "upstream") and attempt == 0:
                            print(f"답변 {question['id']}: {exc.code}, 30초 뒤 한 번 재시도", flush=True)
                            sleep(30)
                            llm.cache_clear()
                            continue
                        error = dict(code=exc.code, message="한도 초과" if exc.code == "rate_limit" else exc.message,
                                     meta=exc.meta)
                        break
                row = dict(question, repeat=iteration, result=result, error=error,
                           latency_ms=round((perf_counter()-started)*1000, 3))
                if result is not None:
                    row.update(diagnose(question, result), tokens=result["trace"]["tokens"])
                else:
                    row.update(diagnosis=error["message"], correct=None, tokens=error["meta"])
                rows.append(row)
                print(f"답변 {question['id']} {iteration}/{repeat}: {row['diagnosis']}", flush=True)
    for question in questions:
        group = [r for r in rows if r["id"] == question["id"]]
        count = max(Counter(r["diagnosis"] for r in group).values())
        for row in group:
            row["consistency"] = count / repeat
            row["consistency_count"] = count
    return rows


def threshold_report(rows):
    def distribution(group):
        values = [r["top_score"] for r in group if r["top_score"] is not None]
        return dict(count=len(group), no_hits=len(group)-len(values), min=min(values) if values else None,
                    median=median(values) if values else None, max=max(values) if values else None)

    refuse = [r for r in rows if r.get("should_refuse", False)]
    others = [r for r in rows if not r.get("should_refuse", False)]
    candidates = []
    for hundredth in range(50, 76):
        value = hundredth/100
        blocked = lambda r: r["top_score"] is None or r["top_score"] < value
        candidates.append(dict(threshold=value,
                               refuse_recall=mean(blocked(r) for r in refuse) if refuse else None,
                               false_refusal=mean(blocked(r) for r in others) if others else None))
    safe = [c["threshold"] for c in candidates if c["false_refusal"] == 0]
    return dict(refuse=distribution(refuse), answer=distribution(others), candidates=candidates,
                recommended=max(safe) if safe else None)


def table(headers, rows):
    def cell(value):
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.4f}"
        return str(value).replace("|", "\\|").replace("\n", "<br>")
    return "\n".join(["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"]*len(headers)) + " |"] +
                     ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows])


def save_results(directory, mode, config, prompt, run, rows, report):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(run["executed_at"]).strftime("%Y%m%d_%H%M%S_%f")
    path = directory / f"{stamp}_{mode}_{config}_{prompt}.md"
    title = {"retrieval": "행사 검색 평가", "answer": "행사 답변 평가", "threshold": "답변 거절 기준 비교"}[mode]
    text = f"# {title}\n\n" + table(["실행 조건", "값"], run.items()) + "\n\n"
    if run["fake"]:
        text += "가짜 임베딩·LLM으로 연결을 점검한 결과입니다. 실제 모델의 품질 평가로 쓰지 마세요.\n\n"
    if mode == "retrieval":
        text += table(["설정", "채점 문항", "hit@1", "hit@3", "MRR", "평균 문맥 글자 수"],
                      [[config, report["scored"], report["hit_at_1"], report["hit_at_3"], report["mrr"], report["context_chars"]]])
        text += "\n\n" + table(["유형", "채점 문항", "hit@3"],
                                [[k, v["count"], v["hit_at_3"]] for k, v in report["by_type"].items()])
        text += "\n\n" + table(["문항", "유형", "상위 10개 행사", "첫 정답 순위", "hit@1", "hit@3", "MRR", "문맥 글자 수"],
                                [[r["id"], r["type"], r["ranking"], r["first_rank"], r["hit_at_1"], r["hit_at_3"], r["mrr"], r["context_chars"]] for r in rows])
    elif mode == "threshold":
        text += table(["문항 구분", "문항 수", "검색 없음", "최소", "중앙", "최대"],
                      [[label, *report[key].values()] for label, key in (("거절해야 함", "refuse"), ("나머지", "answer"))])
        text += "\n\n" + table(["기준값", "거절해야 할 문항 거절률", "답해야 할 문항 오차단율"],
                                [[r["threshold"], r["refuse_recall"], r["false_refusal"]] for r in report["candidates"]])
        recommendation = report["recommended"]
        text += f"\n\n추천: {recommendation if recommendation is not None else '후보 중 없음 (답해야 할 문항을 막지 않는 값이 없어요)'}\n"
        text += "\n" + table(["문항", "거절 대상", "1위 행사", "1위 점수"],
                               [[r["id"], r["should_refuse"], r["ranking"][:1], r["top_score"]] for r in rows])
    else:
        text += table(["판정", "횟수"], Counter(r["diagnosis"] for r in rows).items())
        text += "\n\n" + table(["문항", "반복", "판정", "검색 성공", "답변함", "값 포함 수", "일관성", "토큰", "지연(ms)", "답 문장·refs", "출처 행사", "제거 문장·이유"],
            [[r["id"], r["repeat"], r["diagnosis"], r.get("search_ok"), r.get("answered"),
              f"{r.get('contains_count', 0)}/{r.get('contains_total', 0)}", f"{r['consistency_count']}/{run['repeat']}", r["tokens"], r["latency_ms"],
              (r["result"] or {}).get("sentences", []),
              [s["activity"]["activity_id"] for s in (r["result"] or {}).get("sources", [])],
              (r["result"] or {}).get("dropped", [])] for r in rows])
    path.write_bytes((text+"\n").replace("\n", "\r\n").encode("utf-8"))
    with path.with_suffix(".jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(dict(run=run, **row), ensure_ascii=False)+"\n")
    print(f"결과 저장: {path}")
    return path


def parser():
    from app.ai.chunking import CONFIGS

    command = argparse.ArgumentParser(description="기준일 2026-12-06의 RAG 평가 (환경변수만 사용)")
    # --fake는 모드 앞과 뒤 어느 쪽에도 쓸 수 있다.
    def common(target, sub=False):
        default = argparse.SUPPRESS if sub else False
        target.add_argument("--fake", action="store_true", default=default)
        target.add_argument("--embed-sleep", type=float, default=argparse.SUPPRESS if sub else 3.0,
                            help="실제 임베딩 요청 묶음 사이 대기 시간 (기본 3초)")
        for name, value in (("corpus", ROOT/"eval/corpus_20261206.json"), ("golden", ROOT/"eval/golden.jsonl"),
                            ("index-dir", ROOT/"eval/index"), ("results-dir", ROOT/"eval/results")):
            target.add_argument(f"--{name}", type=Path, default=argparse.SUPPRESS if sub else value)
    common(command)
    sub = command.add_subparsers(dest="mode", required=True)
    retrieval = sub.add_parser("retrieval", help="LLM 없이 검색 순위 비교")
    retrieval.add_argument("--configs", default="A,B,C,D,E")
    answering = sub.add_parser("answer", help="조건 추출·답변·검증 파이프라인 실행")
    answering.add_argument("--config", choices=CONFIGS, default="A")
    answering.add_argument("--prompt", choices=("v0", "v1", "v2", "v3", "v4", "v5"), default="v3",
                           help="답변(ask) 프롬프트 버전")
    answering.add_argument("--parse-prompt", choices=("v0", "v1", "v2", "v3"), default="v3",
                           help="조건 추출 프롬프트 버전 (답변 프롬프트 비교 때는 고정)")
    answering.add_argument("--repeat", type=int, default=1)
    answering.add_argument("--provider", choices=("primary", "fallback"), default="primary")
    answering.add_argument("--ids", help="예: q01,q05")
    answering.add_argument("--min-sim", type=float, default=0.0)
    answering.add_argument("--sleep", type=float, default=8.0)
    threshold = sub.add_parser("threshold", help="LLM 없이 점수 분포와 거절 기준 비교")
    threshold.add_argument("--config", choices=CONFIGS, default="A")
    for target in (retrieval, answering, threshold):
        common(target, sub=True)
    return command


def main(argv=None):
    command = parser()
    args = command.parse_args(argv)
    configs = list(dict.fromkeys(args.configs.split(","))) if args.mode == "retrieval" else [args.config]
    from app.ai.chunking import CONFIGS
    if any(c not in CONFIGS for c in configs):
        command.error("설정은 A,B,C,D,E 중에서 골라 주세요.")
    if args.mode == "answer" and (args.repeat < 1 or args.sleep < 0 or not -1 <= args.min_sim <= 1):
        command.error("반복은 1 이상, 대기는 0 이상, 유사도는 -1~1이어야 해요.")
    if not math.isfinite(args.embed_sleep) or args.embed_sleep < 0:
        command.error("임베딩 대기는 0 이상의 유한한 숫자여야 해요.")
    questions = [json.loads(line) for line in args.golden.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.mode == "answer" and args.ids:
        ids = set(args.ids.split(","))
        unknown = ids - {q["id"] for q in questions}
        if unknown:
            command.error(f"없는 문항 번호: {', '.join(sorted(unknown))}")
        questions = [q for q in questions if q["id"] in ids]
    if not questions:
        command.error("평가할 문항이 없어요.")

    # 앱의 import 과정에서도 .env를 열지 않고, DB 엔진은 메모리만 쓰게 한다.
    from app.config import Settings, get_settings
    with ExitStack() as stack:
        stack.enter_context(patch.object(Settings, "model_config", dict(Settings.model_config, env_file=None)))
        get_settings.cache_clear()
        settings = get_settings()
        original = settings.model_dump()
        stack.callback(lambda: [setattr(settings, k, v) for k, v in original.items()])
        stack.callback(get_settings.cache_clear)
        settings.use_memory = True
        settings.rag_top_k = 3
        from app.ai import llm
        from app.ai.embed import FakeEmbedder, get_embedder
        stack.callback(llm.cache_clear)
        embedder = FakeEmbedder() if args.fake else get_embedder()
        if not args.fake:
            embedder.progress = lambda message: print(message, flush=True)
        prompt = getattr(args, "prompt", "none")
        if args.mode == "answer":
            settings.prompt_version = prompt
            from app.ai import parse as parse_module
            from app.ai.prompts import get_prompt_version as _version
            parse_version = args.parse_prompt
            settings.ask_parse_version = parse_version
            stack.enter_context(patch.object(parse_module, "get_prompt_version",
                                             side_effect=lambda task, version=None: _version(task, version or parse_version)))
            settings.rag_min_sim = args.min_sim
            if args.fake:
                stack.enter_context(patch.object(llm, "call_structured", side_effect=fake_structured))
            else:
                try:
                    providers = [eval_provider(settings, args.provider)]
                except llm.LLMError as exc:
                    command.error(exc.message)
                stack.enter_context(patch.object(llm, "get_providers", return_value=providers))
        identity = dict(model="FakeEmbedder" if args.fake else settings.embed_model,
                        dimension=768 if args.fake else settings.embed_dim)
        if identity["dimension"] != 768:
            command.error("기존 검색 저장소는 임베딩 768차원을 사용해요.")
        index_dir = args.index_dir / "fake" if args.fake else args.index_dir
        embedder = CachedEmbedder(embedder, index_dir / "emb_cache.npz", identity, embed_sleep=args.embed_sleep)
        seeded = embedder.seed_index(index_dir / "A.npz")
        print(f"임베딩 캐시: {len(embedder.vectors)}개 (기존 A 색인에서 {seeded}개 추가)", flush=True)
        summaries = []
        with corpus_session(args.corpus) as db:
            print(f"기준일: {BASE_DATE} | 문항: {len(questions)} | 가짜 실행: {args.fake}")
            for config in configs:
                settings.rag_config = config
                store, stats = prepare_index(db, config, embedder, index_dir, identity)
                size, overlap, header = CONFIGS[config]
                run = dict(baseline=str(BASE_DATE), config=config, chunk_size=size, overlap=overlap, header=header,
                           embedding_model=identity["model"], embedding_dimension=identity["dimension"],
                           llm_model=("fake-llm" if args.fake else providers[0].model) if args.mode == "answer" else "호출 없음",
                           provider=("fake" if args.fake else args.provider) if args.mode == "answer" else "없음", prompt_version=prompt, parse_prompt_version=getattr(args, "parse_prompt", None), repeat=getattr(args, "repeat", 1),
                           executed_at=datetime.now().astimezone().isoformat(), fake=args.fake,
                           min_sim=getattr(args, "min_sim", None), sleep=getattr(args, "sleep", None), embed_sleep=args.embed_sleep,
                           corpus=str(args.corpus), golden=str(args.golden), index_stats=stats)
                if args.mode == "answer":
                    rows = answer(db, store, embedder, questions, repeat=args.repeat, delay=args.sleep)
                    report = {}
                    print(table(["판정", "횟수"], Counter(r["diagnosis"] for r in rows).items()))
                else:
                    rows = retrieve(db, store, embedder, config, questions)
                    report = summarize_retrieval(rows) if args.mode == "retrieval" else threshold_report(rows)
                    if args.mode == "retrieval":
                        summaries.append([config, report["scored"], report["hit_at_1"], report["hit_at_3"], report["mrr"], report["context_chars"]])
                        print(table(["유형", "채점 문항", "hit@3"], [[k, v["count"], v["hit_at_3"]] for k, v in report["by_type"].items()]))
                    else:
                        print(table(["구분", "수", "검색 없음", "최소", "중앙", "최대"],
                                    [[key, *report[key].values()] for key in ("refuse", "answer")]))
                        print(table(["기준값", "거절 대상 거절률", "답변 대상 오차단율"], [r.values() for r in report["candidates"]]))
                        print(f"추천 기준값: {report['recommended'] if report['recommended'] is not None else '후보 중 없음'}")
                save_results(args.results_dir, args.mode, config, prompt, run, rows, report)
        if summaries:
            print(table(["설정", "채점 문항", "hit@1", "hit@3", "MRR", "평균 문맥 글자 수"], summaries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
