"""AI의 출처·인용·숫자·이름을 원문과 대조한다."""

import re
import unicodedata
from dataclasses import dataclass

from app.ai.chunking import value
from app.ai.schemas import AskSentence, AskEvidence
from app.collectors.common import unescape_text

REFUSAL = "제공된 자료에서 확인할 수 없어요."
# 정해진 거절 문장 대신 돌려 말한 거절 ("가격 정보는 자료에서 확인할 수 없습니다").
HEDGE = r"확인(?:할|하실)\s*수\s*없|(?:자료|정보)에\s*(?:는\s*)?없|(?<!개인)정보(?:가|는)\s*없|정보\s*없음|나와\s*있지\s*않|알\s*수\s*없"
# 금액 숫자는 _number_reason이 대조하지만 '무료'라는 말은 숫자가 없어 빠져 있었다 (12/10 로컬 모델 실측 q27).
# '무료가 아니라', '무료는 아니고', '무료 여부·무료인지'처럼 무료를 부정하거나 묻는 표현은 주장이 아니다.
FREE_CLAIM = r"(?:무료|공짜)(?!\s*(?:가|는|이|도)?\s*아니)(?!\s*(?:여부|인지))"
# 축제 소개글은 '입장료 없음·관람료는 없습니다·별도 참가비 없이'처럼 쓰기도 한다. '입장료 정보 없음'은 근거가 아니다.
FREE_SOURCE = r"무료|공짜|(?<!\d)0\s*원|free|(?:입장료|관람료|참가비|참가료|이용료|입장권)\s*(?:는|가|은|도)?\s*:?\s*(?:없[이음었습다고]|필요\s*없|안\s*받)"
FULL_DATE = r"(?<!\d)(\d{4})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})일?(?!\d)"
SHORT_DATE = r"(?<!\d)(\d{1,2})월\s*(\d{1,2})일"
FACT = r"(?:만\s*)?\d[\d,]*\s*(?:개월|시간|세|살|분|원)|(?<!\d)\d[\d,]*(?!\d)"
NAMES = r"""「([^」]+)」|『([^』]+)』|《([^》]+)》|〈([^〉]+)〉|<([^>]+)>|"([^"\n]+)"|'([^'\n]+)'|‘([^’\n]+)’|“([^”\n]+)”"""
# 한국어 금액 표기("3만원", "2만 5천 원", "1.5만원")를 숫자로 바꿔 원문 숫자와 대조한다.
MAN_WON = r"(\d+(?:\.\d+)?)\s*만\s*(?:(\d+)\s*천)?\s*원"


def _man_won(text):
    def to_won(m):
        won = round(float(m[1]) * 10000) + (int(m[2]) * 1000 if m[2] else 0)
        return f"{won}원"
    return re.sub(MAN_WON, to_won, text)


@dataclass
class SourceDoc:
    ref: int
    activity: object
    text: str


@dataclass
class VerifyResult:
    kept: list[AskSentence]
    dropped: list[dict]
    grounded: bool
    valid_evidence: list[AskEvidence]


def norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", unescape_text(s)).replace(",", "")).lower()


def _dates(s):
    return {(int(m[2]), int(m[3])) for m in re.finditer(FULL_DATE, s)} | {
        (int(m[1]), int(m[2])) for m in re.finditer(SHORT_DATE, s)}


def _number_reason(sentence, source, question=None):
    sentence = _man_won(unicodedata.normalize("NFKC", sentence))
    source = _man_won(unicodedata.normalize("NFKC", source))
    question = _man_won(unicodedata.normalize("NFKC", question or ""))
    question_numbers = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", question)}
    full_dates = {tuple(map(int, m.groups())) for m in re.finditer(FULL_DATE, source)}
    # 연도가 붙은 날짜의 월·일은 연도 없는 날짜로 취급하지 않는다.
    short_source = re.sub(FULL_DATE, "", source)
    short_dates = {tuple(map(int, m.groups())) for m in re.finditer(SHORT_DATE, short_source)}
    covered = []
    for pattern in (FULL_DATE, SHORT_DATE):
        for match in re.finditer(pattern, sentence):
            month, day = (int(match[2]), int(match[3])) if pattern == FULL_DATE else (int(match[1]), int(match[2]))
            if pattern == FULL_DATE:
                present = (int(match[1]), month, day) in full_dates or (month, day) in short_dates
            else:
                present = (month, day) in _dates(source)
            if not present:
                return f"자료에 없는 숫자 '{match[0]}'"
            covered.append(match.span())
    numbers = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", source)} | question_numbers
    won_numbers = {int(n.replace(",", "")) for n in re.findall(r"(\d[\d,]*)\s*원", source)} | question_numbers
    for match in re.finditer(FACT, sentence):
        if any(start <= match.start() < end for start, end in covered):
            continue
        token = match[0]
        number = re.search(r"\d[\d,]*", token)[0].replace(",", "")
        if not re.search(r"원|세|살|개월|분|시간", token) and len(number) < 2:
            continue
        allowed = won_numbers if "원" in token else numbers
        if int(number) not in allowed:
            return f"자료에 없는 숫자 '{token.strip()}'"
    return None


def title_norm(title):
    title = unicodedata.normalize("NFKC", unescape_text(title))
    return norm(re.sub(r"(?:\s*\[[^\[\]]+\])+\s*$", "", title))


def verify(out, sources, other_titles: list[str] | None = None, question: str | None = None):
    by_ref = {source.ref: source for source in sources}
    valid = [e for e in out.evidence if e.ref in by_ref and norm(e.quote)
             and norm(e.quote) in norm(by_ref[e.ref].text)]
    source_titles = {title_norm(value(source.activity, "title", "")) for source in sources}
    other_names = [(title, title_norm(title)) for title in (other_titles or [])]
    other_names = [(title, name) for title, name in other_names if len(name) >= 6 and not any(name in title for title in source_titles)]
    kept, dropped = [], []
    for sentence in out.sentences:
        refs = list(dict.fromkeys(ref for ref in sentence.refs if ref in by_ref))
        reason = None
        if not sentence.text.strip():
            reason = "빈 문장"
        elif sentence.text.strip() != REFUSAL and re.search(HEDGE, sentence.text):
            reason = "돌려 말한 거절"
        elif not refs and sentence.text.strip() != REFUSAL:
            reason = "출처 번호 없음"
        else:
            raw = "\n".join(by_ref[ref].text for ref in refs)
            reason = _number_reason(sentence.text, raw, question)
            if reason is None and re.search(FREE_CLAIM, sentence.text) and not re.search(FREE_SOURCE, raw, re.I):
                reason = "자료에 없는 '무료'"
            if reason is None:
                names = "\n".join(value(by_ref[ref].activity, "title", "") for ref in refs)
                for match in re.finditer(NAMES, unicodedata.normalize("NFKC", unescape_text(sentence.text))):
                    name = next(g for g in match.groups() if g is not None)
                    if norm(name) and norm(name) not in norm(names) and norm(name) not in norm(raw):
                        reason = f"자료에 없는 이름 '{name}'"
                        break
            if reason is None:
                for title, name in other_names:
                    if name in norm(sentence.text) and name not in norm(raw):
                        reason = f"출처에 없는 행사 '{unescape_text(title)}'"
                        break
        if reason:
            dropped.append({"text": sentence.text, "reason": reason})
        else:
            kept.append(AskSentence(text=sentence.text, refs=refs))
    grounded = bool(out.grounded and valid and kept and any(s.text.strip() != REFUSAL for s in kept))
    if not grounded:
        kept = [AskSentence(text=REFUSAL, refs=[])]
    return VerifyResult(kept, dropped, grounded, valid)
