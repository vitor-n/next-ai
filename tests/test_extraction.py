"""Testes unitários da Fase 3 (extração de intenção e entidades sem rede)."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors

from src.extraction.client import (
    ExtractionCallResult,
    GeminiExtractionClient,
    build_user_message,
)
from src.extraction.models import ExtractedEntities, PendingRequest
from src.extraction.pipeline import run_extraction_pipeline
from src.extraction.prompts import load_extraction_prompt
from src.extraction.repository import ExtractionRepository


def _create_sample_olx_db(db_path: Path) -> None:
    """Cria um banco `olx.db` mínimo com tabela `requests` e dados com PII."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE requests (
                request_id TEXT PRIMARY KEY,
                channel TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                requester_name TEXT NOT NULL,
                requester_email TEXT,
                slack_id TEXT,
                declared_area TEXT,
                official_area TEXT,
                is_area_divergent INTEGER NOT NULL,
                body TEXT NOT NULL,
                is_train INTEGER NOT NULL
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO requests (
                request_id, channel, timestamp, requester_name, requester_email,
                slack_id, declared_area, official_area, is_area_divergent,
                body, is_train
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "PED-0001",
                    "slack",
                    "2026-08-15T10:00:00-03:00",
                    "Ana Silva",
                    "ana.silva@olxbr.com",
                    "U12345678",
                    "Marketing",
                    "Marketing",
                    0,
                    "Preciso do comprovante da Ribeiro & Cavalcanti de ontem.",
                    1,
                ),
                (
                    "PED-0002",
                    "email",
                    "2026-08-16T11:30:00-03:00",
                    "Bruno Costa",
                    "bruno.costa@olxbr.com",
                    "U87654321",
                    "TI",
                    "TI",
                    0,
                    "Consegue o comprovante da Fornecedor Alfa de R$ 1.250,90?",
                    1,
                ),
                (
                    "PED-0003",
                    "csv",
                    "2026-08-17T09:00:00-03:00",
                    "Carla Souza",
                    "carla.souza@olxbr.com",
                    "U99999999",
                    "RH",
                    "RH",
                    0,
                    "Comprovante da folha de julho, valor R$ 1.292.830,71.",
                    0,
                ),
            ],
        )
        conn.commit()


class FakeExtractionClient:
    """Cliente fake em memória para testar pipeline, cache e retomada parcial."""

    def __init__(
        self,
        *,
        model_name: str = "gemini-2.5-flash",
        prompt_version: str = "v1",
        fail_ids: set[str] | None = None,
    ) -> None:
        self._model_name = model_name
        self._prompt_version = prompt_version
        self._fail_ids = set(fail_ids or set())
        self.calls: list[PendingRequest] = []

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def prompt_version(self) -> str:
        return self._prompt_version

    async def extract(self, request: PendingRequest) -> ExtractionCallResult:
        self.calls.append(request)
        if request.request_id in self._fail_ids:
            raise RuntimeError(f"Falha simulada para {request.request_id}")

        return ExtractionCallResult(
            extracted=ExtractedEntities(
                beneficiary_names=["Fornecedor Alfa"]
                if "Fornecedor Alfa" in request.body
                else [],
                amount_cents=125090 if "1.250,90" in request.body else None,
            ),
            tokens_in=250,
            tokens_out=60,
            latency_ms=120,
        )

    async def aclose(self) -> None:
        return None


def test_load_extraction_prompt_via_package() -> None:
    """Valida carregamento do prompt XML v1 via `importlib.resources`."""
    prompt_text = load_extraction_prompt("v1")
    assert '<prompt version="v1">' in prompt_text
    assert "1412656" in prompt_text
    assert "is_amount_approximate" in prompt_text
    assert "is_out_of_scope" in prompt_text

    with pytest.raises(FileNotFoundError):
        load_extraction_prompt("v999")

    with pytest.raises(ValueError):
        load_extraction_prompt("../evil")


def test_extracted_entities_deterministic_post_normalization() -> None:
    """Valida normalização determinística de favorecidos, valores e datas."""
    entities = ExtractedEntities(
        beneficiary_names=["  Fornecedor X  ", "", "Fornecedor X", "Fornecedor Y"],
        amount_cents=1412656,
        is_amount_approximate=False,
        exact_date="2026-08-14",
        date_range_start="data-invalida",
        date_range_end="2026-02-31",
        is_out_of_scope=False,
    )

    assert entities.beneficiary_names == ["Fornecedor X", "Fornecedor Y"]
    assert entities.amount_cents == 1412656
    assert entities.exact_date == "2026-08-14"
    assert entities.date_range_start is None
    assert entities.date_range_end is None

    zero_amount = ExtractedEntities(amount_cents=0)
    assert zero_amount.amount_cents is None


def test_pipeline_cache_hit_and_composite_key(tmp_path: Path) -> None:
    """Segunda execução no mesmo split/versão/modelo deve fazer 0 chamadas ao LLM."""
    db_path = tmp_path / "olx.db"
    _create_sample_olx_db(db_path)
    repo = ExtractionRepository(db_path)

    client_v1 = FakeExtractionClient(prompt_version="v1", model_name="gemini-2.5-flash")
    summary_first = asyncio.run(
        run_extraction_pipeline(
            split="train",
            repository=repo,
            client=client_v1,
            max_concurrency=2,
        )
    )
    assert summary_first.total_in_split == 2
    assert summary_first.already_cached == 0
    assert summary_first.attempted == 2
    assert summary_first.succeeded == 2
    assert summary_first.failed == 0
    assert len(client_v1.calls) == 2

    # Segunda execução: 100% cache hit -> 0 chamadas ao LLM
    client_v1_second = FakeExtractionClient(
        prompt_version="v1", model_name="gemini-2.5-flash"
    )
    summary_second = asyncio.run(
        run_extraction_pipeline(
            split="train",
            repository=repo,
            client=client_v1_second,
            max_concurrency=2,
        )
    )
    assert summary_second.total_in_split == 2
    assert summary_second.already_cached == 2
    assert summary_second.attempted == 0
    assert summary_second.succeeded == 0
    assert len(client_v1_second.calls) == 0

    # Mudança de versão do prompt deve reprocessar sem sobrescrever v1
    client_v2 = FakeExtractionClient(prompt_version="v2", model_name="gemini-2.5-flash")
    summary_v2 = asyncio.run(
        run_extraction_pipeline(
            split="train",
            repository=repo,
            client=client_v2,
            max_concurrency=2,
        )
    )
    assert summary_v2.attempted == 2
    assert summary_v2.succeeded == 2
    assert (
        repo.get_extraction(
            request_id="PED-0001",
            prompt_version="v1",
            model_name="gemini-2.5-flash",
        )
        is not None
    )
    assert (
        repo.get_extraction(
            request_id="PED-0001",
            prompt_version="v2",
            model_name="gemini-2.5-flash",
        )
        is not None
    )


def test_pipeline_partial_resume_after_failure(tmp_path: Path) -> None:
    """Falha em um pedido não perde os demais e retomada processa apenas o faltante."""
    db_path = tmp_path / "olx.db"
    _create_sample_olx_db(db_path)
    repo = ExtractionRepository(db_path)

    failing_client = FakeExtractionClient(fail_ids={"PED-0002"})
    summary_first = asyncio.run(
        run_extraction_pipeline(
            split="train",
            repository=repo,
            client=failing_client,
            max_concurrency=2,
        )
    )
    assert summary_first.succeeded == 1
    assert summary_first.failed == 1
    assert (
        repo.get_extraction(
            request_id="PED-0001",
            prompt_version="v1",
            model_name="gemini-2.5-flash",
        )
        is not None
    )
    assert (
        repo.get_extraction(
            request_id="PED-0002",
            prompt_version="v1",
            model_name="gemini-2.5-flash",
        )
        is None
    )

    recovery_client = FakeExtractionClient()
    summary_resume = asyncio.run(
        run_extraction_pipeline(
            split="train",
            repository=repo,
            client=recovery_client,
            max_concurrency=2,
        )
    )
    assert summary_resume.already_cached == 1
    assert summary_resume.attempted == 1
    assert summary_resume.succeeded == 1
    assert summary_resume.failed == 0
    assert [req.request_id for req in recovery_client.calls] == ["PED-0002"]


def test_no_pii_in_repository_or_llm_payload(tmp_path: Path) -> None:
    """Garante que `requester_email` e `slack_id` nunca entram no payload do LLM."""
    db_path = tmp_path / "olx.db"
    _create_sample_olx_db(db_path)
    repo = ExtractionRepository(db_path)
    repo.ensure_schema()

    pending = repo.fetch_pending_requests(
        split="all",
        prompt_version="v1",
        model_name="gemini-2.5-flash",
    )
    assert len(pending) == 3

    for req in pending:
        assert set(req.model_dump().keys()) == {
            "request_id",
            "channel",
            "timestamp",
            "body",
        }
        xml_payload = build_user_message(req)
        assert "ana.silva@olxbr.com" not in xml_payload
        assert "bruno.costa@olxbr.com" not in xml_payload
        assert "carla.souza@olxbr.com" not in xml_payload
        assert "U12345678" not in xml_payload
        assert "U87654321" not in xml_payload
        assert "U99999999" not in xml_payload


def test_gemini_client_config_retry_and_post_validation() -> None:
    """Valida thinking_budget=0, Structured Outputs, retry em 429 e sem PII."""
    captured_calls: list[dict[str, Any]] = []
    attempts = {"count": 0}

    async def fake_generate_content(
        *,
        model: str,
        contents: str,
        config: Any,
    ) -> Any:
        attempts["count"] += 1
        captured_calls.append({"model": model, "contents": contents, "config": config})
        if attempts["count"] == 1:
            raise errors.APIError(429, {"error": {"message": "rate limited"}})

        return SimpleNamespace(
            parsed=None,
            text=(
                '{"beneficiary_names": ["  Ribeiro & Cavalcanti  ", ""], '
                '"amount_cents": 1412656, '
                '"is_amount_approximate": false, '
                '"exact_date": "2026-08-14", '
                '"date_range_start": null, '
                '"date_range_end": "2026-02-31", '
                '"is_out_of_scope": false}'
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=320,
                candidates_token_count=85,
            ),
        )

    fake_sdk_client: Any = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=fake_generate_content)
        )
    )

    client = GeminiExtractionClient(
        model_name="gemini-2.5-flash",
        prompt_version="v1",
        temperature=0.0,
        timeout_seconds=10.0,
        max_retries=2,
        base_retry_delay=0.01,
        genai_client=fake_sdk_client,
    )

    request = PendingRequest(
        request_id="PED-0001",
        channel="slack",
        timestamp="2026-08-15T10:00:00-03:00",
        body="Preciso do comprovante PAG-2026-000123 da Ribeiro & Cavalcanti.",
    )
    result = asyncio.run(client.extract(request))

    assert attempts["count"] == 2
    assert result.tokens_in == 320
    assert result.tokens_out == 85
    assert result.extracted.beneficiary_names == ["Ribeiro & Cavalcanti"]
    assert result.extracted.amount_cents == 1412656
    assert result.extracted.exact_date == "2026-08-14"
    assert result.extracted.date_range_end is None

    config = captured_calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_schema is ExtractedEntities
    assert config.temperature == 0.0
    assert config.thinking_config.thinking_budget == 0
    assert "<request_id>PED-0001</request_id>" in captured_calls[0]["contents"]
    assert "requester_email" not in captured_calls[0]["contents"]
    assert "slack_id" not in captured_calls[0]["contents"]


def test_gemini_client_initializes_vertex_ai_via_adc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valida inicialização via Vertex AI ADC sem exigir GEMINI_API_KEY."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    captured_kwargs: dict[str, Any] = {}

    def fake_genai_client(**kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)
        return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace()))

    monkeypatch.setattr("src.extraction.client.genai.Client", fake_genai_client)

    client = GeminiExtractionClient(
        project="test-gcp-project",
        location="global",
    )
    assert client.model_name == "gemini-3.5-flash-lite"
    assert captured_kwargs == {
        "vertexai": True,
        "project": "test-gcp-project",
        "location": "global",
    }
    config = client._build_config()
    assert config.thinking_config is not None
    assert config.thinking_config.thinking_budget == 0
