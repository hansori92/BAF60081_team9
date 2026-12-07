"""모임 이름·소개만 AI에 맡기고 시간·장소·정원은 코드로 정한다."""

import json
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.ai import llm
from app.ai.prompts import get_prompt, get_prompt_version
from app.ai.schemas import DraftLLMOut, DraftResponse
from app.models import Activity

KST = ZoneInfo("Asia/Seoul")


def _as_kst(value: datetime) -> datetime:
    return value.replace(tzinfo=KST) if value.tzinfo is None else value.astimezone(KST)


def suggest_time(activity: Activity, now: datetime | None = None) -> datetime:
    now = _as_kst(now) if now is not None else datetime.now(KST)
    start = _as_kst(activity.starts_at) if activity.starts_at else now
    end = _as_kst(activity.ends_at) if activity.ends_at else None
    # 시작일과 내일 중 늦은 날부터 행사 종료 전 시간을 찾는다.
    first = datetime.combine(max(start.date(), now.date() + timedelta(days=1)), time(14), KST)
    candidate = first
    for _ in range(14):
        if candidate.weekday() == 5 and (end is None or candidate <= end):
            return candidate
        candidate += timedelta(days=1)
    if end is None or first <= end:
        return first
    last = datetime.combine(end.date(), time(14), KST)
    if now < last <= end:
        return last
    return first


# 쉼표와 소수점이 있는 숫자는 한 덩어리로 비교한다. 30,000과 30000은 같은 값이다.
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")


def _numbers(text: str) -> list[str]:
    return _NUMBER.findall(text)


def draft_activity(db: Session, activity_id: int, tone: str = "friendly", version: str | None = None) -> DraftResponse:
    activity = db.get(Activity, activity_id)
    if activity is None:
        raise HTTPException(status_code=404, detail="활동을 찾을 수 없습니다.")
    version = get_prompt_version("draft", version)
    prompt = get_prompt("draft", version)
    facts = {
        "행사명": activity.title, "종류": activity.activity_type, "장소": activity.place,
        "기간": {
            "시작": activity.starts_at.isoformat() if activity.starts_at else None,
            "종료": activity.ends_at.isoformat() if activity.ends_at else None,
        },
        "가격": activity.cost,
    }
    fact_text = json.dumps(facts, ensure_ascii=False)
    output, meta = llm.call_structured(
        DraftLLMOut, prompt["system"], prompt["user_template"].format(tone=tone, activity=fact_text),
        temperature=prompt["temperature"],
    )
    warnings = []
    name = output.name
    if len(name) > 40:
        name = name[:40]
        warnings.append("모임 이름이 길어서 40자로 줄였어요.")
    known_numbers = {value.replace(",", "") for value in _numbers(fact_text)}
    for value in dict.fromkeys(_numbers(output.intro)):
        if value.replace(",", "") not in known_numbers:
            warnings.append(f"소개글에 행사 정보에 없는 숫자 '{value}'가 있어요. 확인 후 저장하세요")
    meta.update(cache_hit=False, prompt_version=version)
    return DraftResponse(
        draft={
            "name": name, "meetAt": suggest_time(activity).isoformat(),
            "place": f"{activity.place} 입구" if activity.place else activity.title,
            "capacity": 4, "intro": output.intro,
        },
        ai_fields=["name", "intro"], warnings=warnings, meta=meta,
    )
