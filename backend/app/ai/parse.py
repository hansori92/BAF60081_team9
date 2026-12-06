"""자연어 검색 조건을 뽑고 서버가 아는 지역과 값으로 정리한다."""

import calendar
import re
from datetime import date, datetime

from app.ai import llm
from app.ai.prompts import get_prompt, get_prompt_version
from app.ai.schemas import ParseLLMOut, ParseResponse
from app.collectors.common import AREAS
from app.models import KST, now_kst


def parse_text(text: str, version: str | None = None, *, today: date | None = None) -> ParseResponse:
    today = today or now_kst().date()
    if isinstance(today, datetime):
        today = today.astimezone(KST).date() if today.tzinfo else today.date()
    version = get_prompt_version("parse", version)
    text = " ".join(text.split())
    key = ("parse", version, text, today)
    cached = llm.cache_get(key)
    if cached is not None:
        cached.meta.update(cache_hit=True, latency_ms=0, prompt_tokens=0, completion_tokens=0)
        return cached
    prompt = get_prompt("parse", version)
    conditions, meta = llm.call_structured(
        ParseLLMOut, prompt["system"], prompt["user_template"].format(text=text, today=today.isoformat(), weekday="월화수목금토일"[today.weekday()]),
        temperature=prompt["temperature"],
    )
    fixes = []
    bounds = [date(today.year + offset, today.month,
                   min(today.day, calendar.monthrange(today.year + offset, today.month)[1]))
              for offset in (-1, 1)]
    for field in ("date_from", "date_to"):
        raw = getattr(conditions, field)
        if raw is None:
            continue
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                raise ValueError
            parsed_date = date.fromisoformat(raw)
        except ValueError:
            fixes.append(f"형식이 틀린 {field} '{raw}' 제거")
            setattr(conditions, field, None)
            continue
        if not bounds[0] <= parsed_date <= bounds[1]:
            fixes.append(f"오늘에서 1년 넘게 먼 {field} '{raw}' 제거")
            setattr(conditions, field, None)
    if conditions.date_from and conditions.date_to and conditions.date_from > conditions.date_to:
        conditions.date_from, conditions.date_to = conditions.date_to, conditions.date_from
        fixes.append("시작일이 종료일보다 늦어 날짜 순서를 바꿈")
    if (conditions.date_from or conditions.date_to) and conditions.date_preset:
        conditions.date_preset = None
        fixes.append("특정 날짜 조건에 맞춰 date_preset 제거")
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
        bool(conditions.date_preset or conditions.date_from),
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
