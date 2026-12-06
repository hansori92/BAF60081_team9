"""행사 정보를 메타·상세·이미지 조각으로 나눈다. 외부 호출은 없다."""

import re
from dataclasses import dataclass
from datetime import datetime

from app.collectors.common import unescape_text

CONFIGS = {"A": (500, 80, True), "B": (500, 0, True), "C": (500, 80, False),
           "D": (300, 80, True), "E": (800, 120, True)}


@dataclass
class Chunk:
    chunk_id: str
    activity_id: int
    kind: str
    seq: int
    content: str
    title: str


def value(activity, key, default=None):
    return activity.get(key, default) if isinstance(activity, dict) else getattr(activity, key, default)


def _pieces(text, size, level=0):
    if len(text) <= size:
        return [text]
    separators = [r"\n\s*\n", r"\n", r"(?<=[.!?。])\s+|(?<=[다요죠음함임까])\.\s*", r"\s+"]
    if level == len(separators):
        # 공백도 없는 긴 문자열만 마지막 수단으로 글자 수에 맞춘다.
        return [text[i:i+size] for i in range(0, len(text), size)]
    units = re.split(f"({separators[level]})", text)
    if len(units) == 1:
        return _pieces(text, size, level+1)
    out = []
    for i in range(0, len(units), 2):
        part = units[i] + (units[i+1] if i+1 < len(units) else "")
        if part.strip():
            out.extend(_pieces(part, size, level+1))
    return out


def split_text(text, size, overlap):
    if size < 1 or overlap < 0 or overlap >= size:
        raise ValueError("크기는 양수, 겹침은 크기보다 작아야 해요.")
    text = (text or "").strip()
    if not text:
        return []
    # 겹침 앞의 공백 한 칸도 전체 길이 제한 안에 넣는다.
    body_size = size-1 if overlap else size
    bodies, current = [], ""
    for piece in _pieces(text, body_size):
        if current and len(current + piece) > body_size:
            bodies.append(current.strip())
            current = ""
        current += piece
    if current.strip():
        bodies.append(current.strip())
    out = []
    for body in bodies:
        prefix = ""
        if out and overlap:
            previous = out[-1]
            start = max(0, len(previous)-overlap)
            # 단어 한가운데서 시작하면 다음 공백 이후부터 겹친다.
            if start and not previous[start-1].isspace():
                match = re.search(r"\s+", previous[start:])
                start = start + match.end() if match else len(previous)
            prefix = previous[start:].strip()
        out.append((prefix + " " + body).strip() if prefix else body)
    return out


def _date(raw):
    if not raw:
        return "기간 정보 없음"
    if isinstance(raw, str):
        raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return raw.strftime("%Y.%m.%d")


def build_chunks(activity, config="A"):
    size, overlap, header = CONFIGS[config]
    get = lambda key, default=None: value(activity, key, default)
    aid, title = get("activity_id"), unescape_text(get("title") or "")
    kind, place = get("activity_type") or "종류 미정", unescape_text(get("place") or "장소 미정")
    period = f"{_date(get('starts_at'))} ~ {_date(get('ends_at') or get('starts_at'))}"
    months = get("min_age_months")
    age = "관람연령 정보 없음" if months is None else "전체 관람가" if months == 0 else (
        f"만 {months // 12}세 이상" if months % 12 == 0 else f"{months}개월 이상")
    description = unescape_text(get("description") or "")
    price = get("cost")
    if not price:
        found = re.findall(r"무료|[\d,]+\s*원", description)
        price = ", ".join(found) or "가격 정보 없음"
    runtime = f"{get('runtime_min')}분" if get("runtime_min") is not None else "정보 없음"
    meta = f"행사명: {title} | 종류: {kind} | 장소: {place} | 지역: {get('region') or '정보 없음'} | 기간: {period} | 가격: {price} | 관람연령: {age} | 러닝타임: {runtime} | 출처: {get('source') or '정보 없음'}. {description}".strip()
    out = [Chunk(f"{aid}-meta-0", aid, "meta", 0, meta, title)]
    for chunk_kind, field in (("detail", "detail_text"), ("image", "image_text")):
        for seq, body in enumerate(split_text(unescape_text(get(field) or ""), size, overlap)):
            extra = " | 소개 이미지(AI 판독)" if chunk_kind == "image" else ""
            content = f"[{title} | {kind} | {place} | {period}{extra}]\n{body}" if header else body
            out.append(Chunk(f"{aid}-{chunk_kind}-{seq}", aid, chunk_kind, seq, content, title))
    return out
