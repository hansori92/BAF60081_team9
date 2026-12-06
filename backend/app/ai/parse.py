"""자연어 검색 조건을 뽑고 서버가 아는 지역과 값으로 정리한다."""

from app.ai import llm
from app.ai.prompts import get_prompt, get_prompt_version
from app.ai.schemas import ParseLLMOut, ParseResponse
from app.collectors.common import AREAS


def parse_text(text: str, version: str | None = None) -> ParseResponse:
    version = get_prompt_version("parse", version)
    text = " ".join(text.split())
    key = ("parse", version, text)
    cached = llm.cache_get(key)
    if cached is not None:
        cached.meta.update(cache_hit=True, latency_ms=0, prompt_tokens=0, completion_tokens=0)
        return cached
    prompt = get_prompt("parse", version)
    conditions, meta = llm.call_structured(
        ParseLLMOut, prompt["system"], prompt["user_template"].format(text=text),
        temperature=prompt["temperature"],
    )
    fixes = []
    if conditions.region is not None:
        cities = [city for city, area in AREAS.items() if conditions.region in area["gu"]]
        if not cities:
            fixes.append(f"목록에 없는 구 '{conditions.region}' 제거")
            conditions.region = None
        elif len(cities) == 1 and conditions.city != cities[0]:
            fixes.append(f"'{conditions.region}'에 맞춰 도시를 '{cities[0]}'로 설정")
            conditions.city = cities[0]
    if conditions.free_only and conditions.max_cost != 0:
        fixes.append("무료 조건에 맞춰 최대 비용을 0원으로 설정")
        conditions.max_cost = 0
    recognized = sum((
        bool(conditions.city or conditions.region),
        conditions.activity_type is not None,
        conditions.date_preset is not None,
        conditions.free_only or conditions.max_cost is not None,
        conditions.age_months is not None,
        conditions.max_runtime is not None,
    ))
    confidence = 0.35 if recognized == 0 else 0.7 if recognized == 1 else 0.92
    if conditions.unsupported_preferences:
        confidence -= 0.1
    meta.update(cache_hit=False, prompt_version=version)
    result = ParseResponse(
        conditions=conditions, confidence=round(max(0.1, confidence), 2),
        recognized=recognized, server_fixes=fixes, meta=meta,
    )
    llm.cache_put(key, result)
    return result
