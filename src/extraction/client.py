"""Cliente assíncrono Gemini com Structured Outputs, retry exponencial e telemetria."""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol
from xml.sax.saxutils import escape

from google import genai
from google.genai import errors, types

from src.config import settings
from src.extraction.models import ExtractedEntities, PendingRequest
from src.extraction.prompts import load_extraction_prompt

logger = logging.getLogger(__name__)
_RETRY_IN_RE = re.compile(r"retry in (\d+(?:\.\d+)?)s", re.IGNORECASE)


def _extract_retry_after_seconds(exc: Exception) -> float | None:
    """Extrai tempo de espera sugerido pela API Gemini em erros 429, se presente."""
    match = _RETRY_IN_RE.search(str(exc))
    if match:
        return float(match.group(1))
    return None


@dataclass(frozen=True)
class ExtractionCallResult:
    """Resultado de uma chamada individual de extração com métricas de uso."""

    extracted: ExtractedEntities
    tokens_in: int
    tokens_out: int
    latency_ms: int


class ExtractionClientProtocol(Protocol):
    """Contrato assíncrono para clientes de extração (real ou mock em testes)."""

    @property
    def model_name(self) -> str: ...

    @property
    def prompt_version(self) -> str: ...

    async def extract(self, request: PendingRequest) -> ExtractionCallResult: ...

    async def aclose(self) -> None: ...


def build_user_message(request: PendingRequest) -> str:
    """Serializa apenas os 4 campos permitidos (sem PII) em XML para o LLM."""
    return (
        "<request>\n"
        f"  <request_id>{escape(request.request_id)}</request_id>\n"
        f"  <channel>{escape(request.channel)}</channel>\n"
        f"  <timestamp>{escape(request.timestamp)}</timestamp>\n"
        f"  <body>{escape(request.body)}</body>\n"
        "</request>"
    )


def _is_retryable_error(exc: Exception) -> bool:
    """Identifica erros transitórios elegíveis para retry (429, 5xx ou timeout)."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, errors.APIError):
        code = getattr(exc, "code", None)
        if isinstance(code, int) and (code == 429 or 500 <= code < 600):
            return True
    return False


def _resolve_vertex_config(
    project: str | None = None,
    location: str | None = None,
) -> tuple[str, str]:
    """Resolve `google_cloud_project` e `google_cloud_location` via Dynaconf."""
    raw_project = (
        project if project is not None else settings.get("google_cloud_project", "")
    )
    raw_location = (
        location if location is not None else settings.get("google_cloud_location", "")
    )
    resolved_project = str(raw_project or "").strip()
    resolved_location = str(raw_location or "").strip()
    if not resolved_project:
        raise ValueError(
            "Projeto GCP não configurado. Defina `GOOGLE_CLOUD_PROJECT` no `.env`."
        )
    if not resolved_location:
        raise ValueError(
            "Região GCP não configurada. Defina `google_cloud_location` em "
            "`settings.toml` ou `GOOGLE_CLOUD_LOCATION` no `.env`."
        )
    return resolved_project, resolved_location


def _parse_entities_from_response(response: Any) -> ExtractedEntities:
    """Extrai e valida `ExtractedEntities` aplicando pós-normalização determinística."""
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, ExtractedEntities):
        return ExtractedEntities.model_validate(parsed.model_dump())
    if isinstance(parsed, dict):
        return ExtractedEntities.model_validate(parsed)

    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return ExtractedEntities.model_validate_json(text)

    raise ValueError("Resposta do modelo não contém JSON estruturado válido.")


class GeminiExtractionClient:
    """Cliente assíncrono `google-genai` com Structured Outputs e thinking_budget=0."""

    def __init__(
        self,
        *,
        model_name: str | None = None,
        prompt_version: str | None = None,
        temperature: float | None = None,
        timeout_seconds: float | None = None,
        max_retries: int = 4,
        base_retry_delay: float = 1.0,
        project: str | None = None,
        location: str | None = None,
        genai_client: genai.Client | None = None,
    ) -> None:
        self._model_name = str(
            model_name
            or settings.get("gemini_model")
            or settings.get("extraction.model_name", "gemini-2.5-flash-lite")
        )
        self._prompt_version = str(
            prompt_version or settings.get("extraction.prompt_version", "v1")
        )
        self._temperature = float(
            settings.get("extraction.temperature", 0.0)
            if temperature is None
            else temperature
        )
        self._timeout_seconds = float(
            settings.get("extraction.timeout_seconds", 30.0)
            if timeout_seconds is None
            else timeout_seconds
        )
        self._max_retries = max_retries
        self._base_retry_delay = base_retry_delay
        self._system_prompt = load_extraction_prompt(self._prompt_version)

        if genai_client is not None:
            self._client = genai_client
        else:
            resolved_project, resolved_location = _resolve_vertex_config(
                project=project,
                location=location,
            )
            self._client = genai.Client(
                vertexai=True,
                project=resolved_project,
                location=resolved_location,
            )

    @property
    def model_name(self) -> str:
        """Nome do modelo Gemini configurado."""
        return self._model_name

    @property
    def prompt_version(self) -> str:
        """Versão do prompt XML utilizada."""
        return self._prompt_version

    @property
    def system_prompt(self) -> str:
        """Conteúdo carregado do prompt de sistema."""
        return self._system_prompt

    def _build_config(self) -> types.GenerateContentConfig:
        """Monta configuração de geração com Structured Outputs e thinking_budget=0."""
        return types.GenerateContentConfig(
            system_instruction=self._system_prompt,
            temperature=self._temperature,
            response_mime_type="application/json",
            response_schema=ExtractedEntities,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )

    async def extract(self, request: PendingRequest) -> ExtractionCallResult:
        """Executa extração estruturada para um pedido com retry exponencial."""
        user_payload = build_user_message(request)
        config = self._build_config()

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            started = time.perf_counter()
            try:
                response = await asyncio.wait_for(
                    self._client.aio.models.generate_content(
                        model=self._model_name,
                        contents=user_payload,
                        config=config,
                    ),
                    timeout=self._timeout_seconds,
                )
                latency_ms = max(0, int((time.perf_counter() - started) * 1000))
                entities = _parse_entities_from_response(response)

                usage = getattr(response, "usage_metadata", None)
                tokens_in = int(getattr(usage, "prompt_token_count", 0) or 0)
                tokens_out = int(getattr(usage, "candidates_token_count", 0) or 0)

                return ExtractionCallResult(
                    extracted=entities,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    latency_ms=latency_ms,
                )
            except Exception as exc:
                last_error = exc
                if attempt >= self._max_retries or not _is_retryable_error(exc):
                    raise

                backoff = self._base_retry_delay * (2**attempt)
                suggested = _extract_retry_after_seconds(exc)
                if suggested is not None:
                    backoff = max(backoff, suggested)
                jitter = random.uniform(0.0, min(backoff * 0.25, 2.0))
                delay = backoff + jitter
                logger.warning(
                    "Erro transitório em %s (tentativa %d/%d): %s. "
                    "Aguardando %.2fs antes do retry.",
                    request.request_id,
                    attempt + 1,
                    self._max_retries + 1,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        assert last_error is not None
        raise last_error

    async def aclose(self) -> None:
        """Encerra recursos assíncronos do cliente `google-genai`."""
        aio_client = getattr(self._client, "aio", None)
        aclose_fn = getattr(aio_client, "aclose", None)
        if callable(aclose_fn):
            maybe_coro = aclose_fn()
            if inspect.isawaitable(maybe_coro):
                await maybe_coro
