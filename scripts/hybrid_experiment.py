"""하이브리드 검색(키워드 BM25 + 벡터) 오프라인 실험 — 지호

5주차 RAG 딥다이브 6장(Hybrid·RRF)을 우리 골든셋에 적용해 본다. 운영 코드는 바꾸지 않는다.
- 벡터 순위: 12/06 검색 실험(설정 C)의 결과 파일에 저장된 상위 10개 순위를 그대로 쓴다 (API 호출 0건).
- 키워드 순위: 행사 글(행사명 + 설명 + 상세 설명)을 Kiwi로 형태소 분석해 BM25로 점수를 매긴다.
- 합치기: RRF(Reciprocal Rank Fusion) 점수 = Σ 1 / (k + 순위), k=60.
- 평가: 정답 행사가 있는 22문항의 hit@1, hit@3, MRR (검색 실험과 같은 지표).

실행: .venv-analysis/bin/python scripts/hybrid_experiment.py [벡터 결과 jsonl 경로]
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_text import STOPWORDS, analysis_text, clean  # noqa: E402
from kiwipiepy import Kiwi  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "eval" / "corpus_20261206.json"
DEFAULT_VECTOR = ROOT / "eval" / "results" / "20261206_170601_693756_retrieval_C_none.jsonl"
OUT = ROOT / "eval" / "analysis" / "hybrid_20261206.json"
K_RRF = 60
TOP = 10

kiwi = Kiwi()


def bigrams(text):
    """띄어쓰기를 지운 뒤 글자 2개씩 자른다. 형태소 분석이 질문·문서를 다르게 자를 때의 대안."""
    s = clean(text).replace(" ", "")
    return [s[i:i + 2] for i in range(len(s) - 1)]


def tokens(text):
    return [t.form for t in kiwi.tokenize(clean(text))
            if t.tag in ("NNG", "NNP", "SL", "SN", "XR") and t.form not in STOPWORDS and len(t.form) > 1]


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.avg = sum(len(d) for d in docs) / len(docs)
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self.tf = [Counter(d) for d in docs]

    def scores(self, query):
        out = []
        for d, tf in zip(self.docs, self.tf):
            s = 0.0
            for t in query:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / self.avg))
            out.append(s)
        return out


def metrics(rankings, expected):
    hit1 = hit3 = mrr = 0.0
    for ranking, gold in zip(rankings, expected):
        pos = next((i for i, a in enumerate(ranking) if a in gold), None)
        hit1 += pos == 0
        hit3 += pos is not None and pos < 3
        mrr += 1 / (pos + 1) if pos is not None else 0
    n = len(rankings)
    return {"hit@1": round(hit1 / n, 3), "hit@3": round(hit3 / n, 3), "MRR": round(mrr / n, 3)}


def rrf(*rankings):
    score = Counter()
    for ranking in rankings:
        for i, aid in enumerate(ranking):
            score[aid] += 1 / (K_RRF + i + 1)
    return [aid for aid, _ in score.most_common(TOP)]


def main():
    vector_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_VECTOR
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    ids = [a["activity_id"] for a in corpus]
    rows = [json.loads(line) for line in vector_path.read_text(encoding="utf-8").splitlines()]
    rows = [r for r in rows if r.get("expected_activity_ids")]

    variants = {}
    for name, tok, b in (("morph_b0.75", tokens, 0.75), ("morph_b0.3", tokens, 0.3),
                         ("bigram_b0.75", bigrams, 0.75), ("bigram_b0.3", bigrams, 0.3)):
        model = BM25([tok(analysis_text(a)) for a in corpus], b=b)
        kws = []
        for r in rows:
            s = model.scores(tok(r["question"]))
            kws.append([ids[i] for i in sorted(range(len(ids)), key=lambda i: -s[i])[:TOP] if s[i] > 0])
        variants[name] = kws
    exp = [set(r["expected_activity_ids"]) for r in rows]
    grid = {name: {"keyword": metrics(kws, exp), "hybrid": metrics([rrf(r["ranking"], k) for r, k in zip(rows, kws)], exp)}
            for name, kws in variants.items()}
    print(json.dumps(grid, ensure_ascii=False, indent=1))

    vec, kw, hyb, per_q = [], [], [], []
    best = max(grid, key=lambda n: grid[n]["hybrid"]["MRR"])
    for r, keyword in zip(rows, variants[best]):
        fused = rrf(r["ranking"], keyword)
        vec.append(r["ranking"]); kw.append(keyword); hyb.append(fused)
        gold = set(r["expected_activity_ids"])
        rank = lambda rk: next((i + 1 for i, a in enumerate(rk) if a in gold), None)  # noqa: E731
        per_q.append({"id": r["id"], "type": r["type"], "question": r["question"],
                      "vector_rank": rank(r["ranking"]), "keyword_rank": rank(keyword), "hybrid_rank": rank(fused)})

    expected = [set(r["expected_activity_ids"]) for r in rows]
    report = {
        "questions": len(rows), "vector_source": vector_path.name, "k_rrf": K_RRF,
        "grid": grid, "best_variant": best,
        "vector": metrics(vec, expected), "keyword_bm25": metrics(kw, expected), "hybrid_rrf": metrics(hyb, expected),
        "by_type": {}, "changed": [q for q in per_q if q["vector_rank"] != q["hybrid_rank"]], "per_question": per_q,
    }
    for typ in sorted({r["type"] for r in rows}):
        idx = [i for i, r in enumerate(rows) if r["type"] == typ]
        report["by_type"][typ] = {name: metrics([rk[i] for i in idx], [expected[i] for i in idx])
                                  for name, rk in (("vector", vec), ("keyword", kw), ("hybrid", hyb))}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("vector", "keyword_bm25", "hybrid_rrf", "by_type", "changed")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
