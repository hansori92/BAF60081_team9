from typing import Literal

from pydantic import BaseModel, Field

DatePreset = Literal["today", "tomorrow", "weekend", "nextweekend", "thisweek", "nextweek", "month"]


class ParseLLMOut(BaseModel):
    city: Literal["서울", "대전"] | None
    region: str | None
    activity_type: Literal["공연", "축제", "전시", "러닝"] | None
    date_preset: DatePreset | None
    date_from: str | None = None
    date_to: str | None = None
    max_cost: int | None = Field(None, ge=0)
    free_only: bool = False
    age_months: int | None = Field(None, ge=0, le=300)
    max_runtime: int | None = Field(None, ge=1, le=600)
    unsupported_preferences: list[str] = Field(default_factory=list)


class ParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class ParseResponse(BaseModel):
    conditions: ParseLLMOut
    confidence: float
    recognized: int
    server_fixes: list[str]
    log_id: int | None = None
    meta: dict


class DraftRequest(BaseModel):
    activity_id: int
    tone: Literal["friendly", "short", "polite"] = "friendly"


class DraftLLMOut(BaseModel):
    name: str = Field(max_length=60)
    intro: str = Field(max_length=400)


class DraftResponse(BaseModel):
    draft: dict
    ai_fields: list[str]
    warnings: list[str]
    log_id: int | None = None
    meta: dict


class FeedbackRequest(BaseModel):
    log_id: int
    score: Literal[1, -1]
    reason: str | None = Field(None, max_length=200)


class ImageTextOut(BaseModel):
    readable: bool
    text: str = Field(max_length=3000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=300)
    include_ended: bool = False


class RankRequest(BaseModel):
    """취향어 의미 순위. terms는 조건으로 처리하지 못한 취향어, ids는 화면이 이미 조건으로 거른 후보."""
    terms: list[str] = Field(min_length=1, max_length=10)
    ids: list[int] = Field(min_length=1, max_length=2000)


class AskSentence(BaseModel):
    text: str
    refs: list[int]


class AskEvidence(BaseModel):
    ref: int
    quote: str


class AskLLMOut(BaseModel):
    sentences: list[AskSentence] = Field(max_length=5)
    grounded: bool
    evidence: list[AskEvidence]
