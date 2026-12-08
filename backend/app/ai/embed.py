"""Gemini 임베딩과 인터넷 없는 실험용 임베딩."""

import hashlib
from time import sleep

import numpy as np
from google import genai
from google.genai import types, errors

from app.ai import guard
from app.ai.llm import LLMError
from app.config import get_settings


def _inputs(texts, kind, titles):
    if kind not in {"query", "document"}:
        raise ValueError("kind는 query 또는 document여야 해요.")
    if titles is not None and len(titles) != len(texts):
        raise ValueError("제목 수와 글 수가 달라요.")
    return [f"task: search result | query: {text}" if kind == "query" else
            f"title: {titles[i] or 'none' if titles else 'none'} | text: {text}" for i, text in enumerate(texts)]


class GeminiEmbedder:
    def __init__(self, progress=None, *, retry_delays=(20, 20, 20)):
        self.progress = progress
        self.retry_delays = retry_delays

    def embed_texts(self, texts, kind, titles=None):
        settings = get_settings()
        inputs = _inputs(texts, kind, titles)
        if not inputs:
            return []
        vectors = []
        # 요청 전체 마감(guard.deadline)이 있으면 남은 시간만큼만 기다린다.
        timeout = guard.call_timeout(settings.llm_timeout)
        if timeout is None:
            raise LLMError("timeout", "검색을 준비할 시간이 남지 않았어요. 다시 시도해 주세요.")
        with genai.Client(api_key=settings.gemini_api_key,
                          http_options=types.HttpOptions(timeout=int(timeout * 1000))) as client:
            for start in range(0, len(inputs), 50):
                batch = inputs[start:start+50]
                for attempt in range(len(self.retry_delays) + 1):
                    try:
                        response = client.models.embed_content(
                            model=settings.embed_model,
                            contents=[types.Content(parts=[types.Part.from_text(text=t)]) for t in batch],
                            config=types.EmbedContentConfig(output_dimensionality=settings.embed_dim),
                        )
                        break
                    except errors.APIError as exc:
                        left = guard.time_left()
                        delay = self.retry_delays[attempt] if attempt < len(self.retry_delays) else None
                        if exc.code == 429 and delay is not None and (left is None or left > delay + 2):
                            if self.progress:
                                self.progress(f"임베딩 요청 제한: {delay}초 뒤 재시도해요.")
                            sleep(delay)
                            continue
                        code = "rate_limit" if exc.code == 429 else "upstream"
                        # 원인 파악용으로 상태코드와 사유만 남긴다 (키 값은 오류 문구에 없다).
                        reason = " ".join(str(x) for x in (getattr(exc, "status", ""), (getattr(exc, "message", "") or "")[:160]) if x)
                        raise LLMError(code, f"임베딩 요청을 처리하지 못했어요 (상태코드 {exc.code}{', ' + reason if reason else ''}).") from None
                    except Exception as exc:
                        raise LLMError("upstream", f"임베딩 서버에 연결하지 못했어요 ({type(exc).__name__}).") from None
                embeddings = response.embeddings or []
                if len(embeddings) != len(batch):
                    raise LLMError("bad_output", "임베딩 개수와 입력 개수가 달라요.")
                for item in embeddings:
                    vector = item.values or []
                    if len(vector) != settings.embed_dim or not np.isfinite(vector).all():
                        raise LLMError("bad_output", "임베딩 차원이나 숫자가 맞지 않아요.")
                    vectors.append(list(vector))
        return vectors


class FakeEmbedder:
    def embed_texts(self, texts, kind, titles=None):
        # 질문·문서 접두어는 빼서 공통 글자의 검색 효과를 비교한다.
        _inputs(texts, kind, titles)
        vectors = []
        for text in texts:
            text = " ".join(text.lower().split())
            vector = np.zeros(768, dtype=np.float64)
            for i in range(max(1, len(text)-1)):
                gram = text[i:i+2]
                index = int.from_bytes(hashlib.sha256(gram.encode()).digest()[:4], "big") % 768
                vector[index] += 1
            length = np.linalg.norm(vector)
            vectors.append((vector / length if length else vector).tolist())
        return vectors


def get_embedder(*, retry_delays=(20, 20, 20)):
    if not get_settings().gemini_api_key:
        raise LLMError("not_configured", "임베딩 설정이 아직 준비되지 않았어요.")
    return GeminiEmbedder(retry_delays=retry_delays)


def embed_texts(texts, kind, titles=None):
    return get_embedder().embed_texts(texts, kind, titles)
