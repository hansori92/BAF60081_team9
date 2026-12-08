"""LLM 호출, 오류 정리, 예비 모델 전환을 한곳에서 처리한다."""

import base64
import math
import re
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from threading import RLock
from time import perf_counter, sleep

import openai
from pydantic import BaseModel, ValidationError

from app.ai import guard
from app.config import get_settings


class LLMError(Exception):
    def __init__(self, code: str, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after
        # 실패한 호출도 어느 모델에서 얼마나 걸렸는지 기록한다.
        self.meta: dict = {}


@dataclass
class Provider:
    name: str
    base_url: str
    api_key: str
    model: str
    reasoning: str


def get_providers() -> list[Provider]:
    settings = get_settings()
    if not all((settings.llm_base_url, settings.llm_api_key, settings.llm_model)):
        return []
    providers = [Provider(
        "primary", settings.llm_base_url, settings.llm_api_key,
        settings.llm_model, settings.llm_reasoning,
    )]
    if all((settings.llm_fallback_base_url, settings.llm_fallback_api_key, settings.llm_fallback_model)):
        providers.append(Provider(
            "fallback", settings.llm_fallback_base_url, settings.llm_fallback_api_key,
            settings.llm_fallback_model, settings.llm_fallback_reasoning,
        ))
    return providers


def make_client(provider: Provider):
    return openai.OpenAI(
        base_url=provider.base_url, api_key=provider.api_key,
        timeout=get_settings().llm_timeout, max_retries=0,
    )


def _retry_after(exc: openai.RateLimitError) -> float | None:
    try:
        seconds = float(exc.response.headers.get("retry-after", ""))
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except (TypeError, ValueError):
        return None


def _read_output(response, schema: type[BaseModel]) -> BaseModel:
    if not response.choices:
        raise LLMError("bad_output", "AI가 답변을 비워서 보냈어요. 다시 시도해 주세요.")
    choice = response.choices[0]
    content = choice.message.content
    if choice.finish_reason == "length" or not isinstance(content, str) or not content.strip():
        raise LLMError("bad_output", "AI 답변이 비었거나 중간에 끊겼어요. 다시 시도해 주세요.")
    try:
        return schema.model_validate_json(content)
    except ValidationError:
        # 일부 모델은 JSON 앞뒤에 코드블록 표시를 붙인다. 한 번만 벗겨 본다.
        wrapped = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, re.DOTALL | re.IGNORECASE)
        if wrapped:
            try:
                return schema.model_validate_json(wrapped.group(1))
            except ValidationError:
                pass
        raise LLMError("bad_output", "AI 답변의 형식이 맞지 않아요. 다시 시도해 주세요.") from None


def call_structured(
    schema: type[BaseModel], system: str, user: str, *, temperature: float, max_tokens: int = 900,
    images: list[tuple[bytes, str]] | None = None, fallback: bool = True,
) -> tuple[BaseModel, dict]:
    content = user
    if images:
        content = [{"type": "text", "text": user}] + [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
            for data, mime in images
        ]
    providers = get_providers()
    if not fallback:
        providers = providers[:1]
    if not providers:
        raise LLMError("not_configured", "AI 설정이 아직 준비되지 않았어요.")
    # 하루 예산을 넘었으면 외부 AI를 부르지 않는다 (guard.budget_scope 안에서만 확인).
    guard.check_budget()
    started = perf_counter()
    retried = False
    prompt_tokens = completion_tokens = 0
    for index, provider in enumerate(providers):
        # 요청 전체 마감(guard.deadline)이 있으면 남은 시간만큼만 기다린다.
        # 남은 시간이 거의 없으면 예비 모델을 부르지 않고 지금까지의 오류로 끝낸다.
        timeout = guard.call_timeout(get_settings().llm_timeout)
        if timeout is None:
            if index == 0:
                error = LLMError("timeout", "AI 응답을 기다릴 시간이 남지 않았어요. 다시 시도해 주세요.")
                error.meta = {
                    "provider": provider.name, "model": provider.model, "latency_ms": 0,
                    "prompt_tokens": 0, "completion_tokens": 0, "fallback_used": False, "retried": False,
                }
            break
        client = None
        try:
            client = make_client(provider)
            for attempt in range(2):
                try:
                    options = {
                        "model": provider.model,
                        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()},
                        },
                    }
                    if provider.reasoning:
                        options["reasoning_effort"] = provider.reasoning
                    if guard.time_left() is not None:
                        # 재시도 뒤라면 남은 시간이 더 줄었을 수 있어 다시 잰다.
                        options["timeout"] = guard.call_timeout(timeout, minimum=0.1) or 0.1
                    response = client.chat.completions.create(**options)
                    usage = getattr(response, "usage", None)
                    prompt_tokens += (getattr(usage, "prompt_tokens", 0) or 0)
                    completion_tokens += (getattr(usage, "completion_tokens", 0) or 0)
                    output = _read_output(response, schema)
                    return output, {
                        "provider": provider.name, "model": provider.model,
                        "latency_ms": round((perf_counter() - started) * 1000),
                        "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                        "fallback_used": index > 0, "retried": retried,
                    }
                except openai.RateLimitError as exc:
                    retry_after = _retry_after(exc)
                    left = guard.time_left()
                    enough_time = retry_after is not None and (left is None or left > retry_after + 2)
                    if attempt == 0 and retry_after is not None and retry_after <= 5 and enough_time:
                        retried = True
                        sleep(retry_after)
                        continue
                    raise LLMError("rate_limit", "AI 요청이 많아요. 잠시 뒤 다시 시도해 주세요.", retry_after) from None
        except openai.APITimeoutError:
            error = LLMError("timeout", "AI 응답을 기다리는 시간이 길어졌어요. 다시 시도해 주세요.")
        except openai.APIConnectionError:
            error = LLMError("upstream", "AI 서버에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
        except openai.APIStatusError as exc:
            body = exc.body if isinstance(exc.body, dict) else {}
            detail = body.get("error", body) if isinstance(body.get("error", body), dict) else {}
            reason = detail.get("code") or detail.get("type") or ""
            # 예: Groq는 모델이 만든 JSON이 스키마에 안 맞으면 400 json_validate_failed를 보낸다.
            error = LLMError("upstream", f"AI 서버가 오류를 보냈어요 (상태코드 {exc.status_code}{', ' + str(reason) if reason else ''}).")
        except LLMError as exc:
            error = exc
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                close()
        error.meta = {
            "provider": provider.name, "model": provider.model,
            "latency_ms": round((perf_counter() - started) * 1000),
            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
            "fallback_used": index > 0, "retried": retried,
        }
    raise error


_CACHE: OrderedDict = OrderedDict()
_CACHE_LOCK = RLock()


def cache_get(key):
    with _CACHE_LOCK:
        if key not in _CACHE:
            return None
        _CACHE.move_to_end(key)
        return deepcopy(_CACHE[key])


def cache_put(key, value):
    with _CACHE_LOCK:
        _CACHE[key] = deepcopy(value)
        _CACHE.move_to_end(key)
        while len(_CACHE) > 256:
            _CACHE.popitem(last=False)


def cache_size() -> int:
    with _CACHE_LOCK:
        return len(_CACHE)


def cache_clear() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
