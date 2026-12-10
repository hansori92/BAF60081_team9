"""행사 설명 텍스트 분석 (2주차: 텍스트 애널리틱스) — 지호

2주차 워크북 순서 그대로 우리 데이터에 적용한다.
  1 코퍼스·품질 진단 → 2 정제 → 3 형태소 분석(Kiwi) → 4 단어 빈도·TF-IDF 핵심어
  → 5 임베딩 코사인 유사도 → 6 K-Means 군집과 해석(실루엣으로 K 정하기)

외부 API를 부르지 않는다. 임베딩은 RAG 실험 때 만든 색인(eval/index/C.npz,
gemini-embedding-2 768차원)을 다시 쓰므로 무료 한도를 쓰지 않는다.

실행 (분석용 패키지는 백엔드와 따로 설치):
  python -m venv .venv-analysis && .venv-analysis/bin/pip install -r scripts/requirements-analysis.txt
  .venv-analysis/bin/python scripts/analyze_text.py
결과: eval/analysis/text_analytics_20261206.json, eval/analysis/TEXT_ANALYTICS.md
"""
from __future__ import annotations

import collections
import html
import json
import re
from pathlib import Path

import numpy as np
from kiwipiepy import Kiwi
from sklearn.cluster import KMeans
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import silhouette_score

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "eval" / "corpus_20261206.json"
INDEX = ROOT / "eval" / "index" / "C.npz"
OUT_DIR = ROOT / "eval" / "analysis"
SEED = 42
K_RANGE = range(4, 11)

# 행사 소개에 늘 붙는 상투어·수집기가 붙인 꼬리말. 빈도 상위를 직접 읽고 골랐다.
STOPWORDS = set("""
공연 축제 전시 행사 기간 출처 문의 장소 시간 관람 정보 가격 원 석 전석 일반 예매 회 년 월 일 시 분
한국관광공사 TourAPI KOPIS 한국문화정보원 공연시간 요일 화요일 수요일 목요일 금요일 토요일 일요일
이상 이하 가능 진행 운영 개최 참여 프로그램 소개 내용 경우 등 및 수 것 곳 때 중 후 전 내 외 위
서울 대전 서울특별시 대전광역시 구 동 로 길 번지 층 관 홀 센터 문화 예술 작품 작가 무료 유료
""".split())

HTML_ENTITY = re.compile(r"&[a-zA-Z]+;|&#\d+;")
TAG = re.compile(r"<[^>]+>")
URL = re.compile(r"https?://\S+|www\.\S+")
SPECIAL = re.compile(r"[^0-9A-Za-z가-힣\s]")
SPACES = re.compile(r"\s+")
# 수집기가 만든 설명은 "항목 값 · 항목 값" 구조다. 장르처럼 뜻이 있는 조각만 남기고 아래 항목은 버린다.
BOILER_FIELDS = ("기간", "문의", "출처", "공연시간", "관람료", "관람연령", "러닝타임", "예매", "상설")


def load():
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    corpus = [a for a in corpus if a["activity_type"] in ("공연", "축제", "전시")]  # 러닝 2건(사용자 등록)은 제외
    return corpus


def raw_text(a):
    detail = (a.get("detail") or {}).get("detail_text") or ""
    return " ".join([a.get("title") or "", a.get("description") or "", detail])


def strip_description(description):
    parts = [p.strip() for p in (description or "").split("·")]
    return " ".join(p for p in parts if p and not p.startswith(BOILER_FIELDS))


def analysis_text(a):
    detail = (a.get("detail") or {}).get("detail_text") or ""
    return " ".join([a.get("title") or "", strip_description(a.get("description")), detail])


def clean(text):
    """2주차 순서: HTML 태그 → URL → 특수문자 → 연속 공백 (HTML 기호는 먼저 원래 글자로)."""
    text = html.unescape(html.unescape(text))
    text = TAG.sub(" ", text)
    text = URL.sub(" ", text)
    text = SPECIAL.sub(" ", text)
    return SPACES.sub(" ", text).strip()


def diagnose(corpus):
    raws = [raw_text(a) for a in corpus]
    titles = collections.Counter((a.get("title") or "").strip() for a in corpus)
    lengths = np.array([len(clean(analysis_text(a))) for a in corpus])
    return {
        "documents": len(corpus),
        "by_type": dict(collections.Counter(a["activity_type"] for a in corpus)),
        "with_long_detail": sum(1 for a in corpus if (a.get("detail") or {}).get("detail_text")),
        "duplicate_titles": sum(c - 1 for c in titles.values() if c > 1),
        "html_entity_docs": sum(1 for t in raws if HTML_ENTITY.search(t)),
        "clean_length": {"min": int(lengths.min()), "median": int(np.median(lengths)),
                         "p90": int(np.percentile(lengths, 90)), "max": int(lengths.max())},
        "short_docs_under_80": int((lengths < 80).sum()),
    }


def tokenize_all(texts):
    kiwi = Kiwi()
    docs = []
    for text in texts:
        nouns = [t.form for t in kiwi.tokenize(text)
                 if t.tag in ("NNG", "NNP", "SL") and len(t.form) > 1 and t.form not in STOPWORDS]
        docs.append(nouns)
    return docs


def top_tfidf_by_group(tokens, groups, n=10):
    """그룹(유형·군집)별 문서의 TF-IDF 평균이 큰 단어. 빈도만 쓰면 흔한 말이 위로 온다."""
    vec = TfidfVectorizer(analyzer=lambda x: x, min_df=2, max_df=0.5, sublinear_tf=True)
    matrix = vec.fit_transform(tokens)
    vocab = np.array(vec.get_feature_names_out())
    out = {}
    for g in sorted(set(groups)):
        idx = [i for i, x in enumerate(groups) if x == g]
        mean = np.asarray(matrix[idx].mean(axis=0)).ravel()
        out[g] = [(vocab[j], round(float(mean[j]), 4)) for j in mean.argsort()[::-1][:n] if mean[j] > 0]
    return out, matrix, vocab


def activity_vectors(corpus):
    """조각(메타·상세) 벡터를 행사별로 평균 → 정규화. 색인에 없는 행사는 뺀다."""
    data = np.load(INDEX)
    meta = json.loads(str(data["metadata"]))
    vectors = data["vectors"]
    by_act = collections.defaultdict(list)
    for row, vec in zip(meta, vectors):
        by_act[row["chunk"]["activity_id"]].append(vec)
    ids, mat = [], []
    for a in corpus:
        if a["activity_id"] in by_act:
            v = np.mean(by_act[a["activity_id"]], axis=0)
            ids.append(a["activity_id"])
            mat.append(v / np.linalg.norm(v))
    return ids, np.array(mat)


def main():
    corpus = load()
    report = {"corpus": CORPUS.name, "embedding": "gemini-embedding-2 (768차원, 설정 C 색인 재사용)"}

    # 1 품질 진단
    report["diagnosis"] = diagnose(corpus)

    # 2~3 정제·형태소
    cleaned = [clean(analysis_text(a)) for a in corpus]
    tokens = tokenize_all(cleaned)
    report["example_cleaning"] = {"before": raw_text(corpus[0])[:160], "after": cleaned[0][:160],
                                  "nouns": tokens[0][:15]}

    # 4 단어 빈도 vs TF-IDF (유형별)
    types = [a["activity_type"] for a in corpus]
    freq = collections.Counter(t for doc in tokens for t in doc)
    report["top_frequency"] = freq.most_common(20)
    report["tfidf_by_type"], tfidf_matrix, vocab = top_tfidf_by_group(tokens, types)

    # 5 임베딩 코사인 유사도 — 상세 설명이 있는 행사에서 가장 비슷한 행사 예시
    ids, emb = activity_vectors(corpus)
    by_id = {a["activity_id"]: a for a in corpus}
    sims = emb @ emb.T
    examples = []
    for title_key in ("서안화차", "사물놀이", "크리스마스"):
        hits = [i for i, aid in enumerate(ids) if title_key in (by_id[aid]["title"] or "")]
        if not hits:
            continue
        i = hits[0]
        order = [j for j in sims[i].argsort()[::-1] if j != i][:3]
        examples.append({"query": by_id[ids[i]]["title"],
                         "similar": [(by_id[ids[j]]["title"], round(float(sims[i, j]), 3)) for j in order]})
    report["similar_examples"] = examples

    # 6 K-Means: K를 실루엣 점수로 고르고, 군집마다 대표 키워드·대표 행사를 함께 읽는다
    scores = {}
    for k in K_RANGE:
        labels = KMeans(n_clusters=k, n_init=10, random_state=SEED).fit_predict(emb)
        scores[k] = round(float(silhouette_score(emb, labels, metric="cosine")), 4)
    best_k = max(scores, key=scores.get)
    km = KMeans(n_clusters=best_k, n_init=10, random_state=SEED).fit(emb)
    report["silhouette_by_k"] = scores
    report["chosen_k"] = best_k

    pos = {aid: i for i, aid in enumerate(a["activity_id"] for a in corpus)}
    cluster_tokens = [tokens[pos[aid]] for aid in ids]
    cluster_kw, _, _ = top_tfidf_by_group(cluster_tokens, list(km.labels_), n=8)
    clusters = []
    for c in range(best_k):
        member = np.where(km.labels_ == c)[0]
        centroid = km.cluster_centers_[c] / np.linalg.norm(km.cluster_centers_[c])
        closest = member[np.argsort(emb[member] @ centroid)[::-1][:4]]
        acts = [by_id[ids[i]] for i in member]
        clusters.append({
            "cluster": c,
            "size": int(len(member)),
            "type_mix": dict(collections.Counter(a["activity_type"] for a in acts).most_common()),
            "city_mix": dict(collections.Counter(("대전" if a["region"] in ("유성구", "대덕구", "서구", "동구") or
                                                  "[대전]" in (a["title"] or "") or "대전" in (a["place"] or "")
                                                  else "서울") for a in acts)),
            "keywords": [w for w, _ in cluster_kw.get(c, [])],
            "representatives": [by_id[ids[i]]["title"] for i in closest],
        })
    report["clusters"] = sorted(clusters, key=lambda x: -x["size"])

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "text_analytics_20261206.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1)[:6000])


if __name__ == "__main__":
    main()
