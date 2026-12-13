"""취향어 의미 순위: 조건으로 거른 후보 안에서 취향어와 의미가 가까운 행사를 위로 올린다.

- 거르는 일은 하지 않는다. 화면이 이미 조건으로 거른 후보 번호를 받아 순서만 정한다.
- AI 답변 생성(LLM)은 부르지 않는다. 취향어를 임베딩 1건으로 바꿔 이미 색인된 조각과 비교할 뿐이다.
- 같은 취향어는 질문 벡터를 캐시해 임베딩 한도를 아낀다.
"""

from app.ai import llm
from app.ai.embed import get_embedder
from app.ai.store import get_store
from app.config import get_settings

MAX_TERMS = 5
MAX_IDS = 2000
SNIPPET = 80


def clean_terms(terms):
    """빈 말·중복을 빼고 앞에서부터 최대 5개만 쓴다."""
    out = []
    for term in terms:
        term = " ".join(str(term).split())[:30]
        if term and term not in out:
            out.append(term)
    return out[:MAX_TERMS]


def query_vector(terms, config):
    key = ("rank-qvec", config, tuple(terms))
    cached = llm.cache_get(key)
    if cached is not None:
        return cached, True
    # 화면은 이 결과를 기다리지 않고 먼저 그린다. 그래도 한도에 걸리면 오래 기다리지 않고 바로 포기한다.
    vector = get_embedder(retry_delays=()).embed_texts([" ".join(terms)], "query")[0]
    llm.cache_put(key, list(vector))
    return list(vector), False


def rank(terms, activity_ids):
    """후보 번호마다 가장 가까운 조각의 유사도와 그 조각 일부를 돌려준다 (가까운 순)."""
    settings = get_settings()
    terms = clean_terms(terms)
    ids = list(dict.fromkeys(int(i) for i in activity_ids))[:MAX_IDS]
    if not terms or not ids:
        return dict(terms=terms, scores=[], cache_hit=False)
    qvec, cache_hit = query_vector(terms, settings.rag_config)
    # 행사 하나에 조각이 여러 개(메타·상세·이미지 글)라 넉넉히 받아 행사별 최고 점수만 남긴다.
    hits = get_store().search(settings.rag_config, qvec, ids, min(len(ids) * 4, 4000))
    best = {}
    for hit in hits:
        if hit.activity_id not in best or hit.score > best[hit.activity_id].score:
            best[hit.activity_id] = hit
    scores = [dict(activity_id=h.activity_id, score=round(float(h.score), 4), kind=h.kind,
                   snippet=" ".join(h.content.split())[:SNIPPET])
              for h in sorted(best.values(), key=lambda h: (-h.score, h.activity_id))]
    return dict(terms=terms, scores=scores, cache_hit=cache_hit)
