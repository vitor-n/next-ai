"""Pipeline assíncrono e CLI para extração de entidades com cache em `olx.db`."""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from src.config import PROJECT_ROOT, settings
from src.extraction.client import ExtractionClientProtocol, GeminiExtractionClient
from src.extraction.models import (
    ExtractionBatchSummary,
    ExtractionRecord,
    PendingRequest,
    SplitName,
)
from src.extraction.repository import ExtractionRepository

logger = logging.getLogger(__name__)


def _resolve_db_path(db_path: Path | None = None) -> Path:
    """Resolve o caminho do banco `olx.db` a partir do argumento ou de `settings`."""
    if db_path is not None:
        return db_path
    configured = Path(str(settings.db_path))
    if configured.is_absolute():
        return configured
    return PROJECT_ROOT / configured


async def run_extraction_pipeline(
    *,
    split: SplitName = "train",
    repository: ExtractionRepository | None = None,
    client: ExtractionClientProtocol | None = None,
    max_concurrency: int | None = None,
    limit: int | None = None,
    prompt_version: str | None = None,
    model_name: str | None = None,
    db_path: Path | None = None,
) -> ExtractionBatchSummary:
    """Executa a extração em lote com semáforo assíncrono e commit unitário."""
    repo = repository or ExtractionRepository(_resolve_db_path(db_path))
    repo.ensure_schema()

    resolved_concurrency = int(
        settings.get("extraction.max_concurrency", 8)
        if max_concurrency is None
        else max_concurrency
    )
    if resolved_concurrency < 1:
        raise ValueError("`max_concurrency` deve ser maior ou igual a 1.")

    owns_client = client is None
    active_client: ExtractionClientProtocol = (
        client
        if client is not None
        else GeminiExtractionClient(
            model_name=model_name,
            prompt_version=prompt_version,
        )
    )

    effective_prompt = active_client.prompt_version
    effective_model = active_client.model_name

    total_in_split = repo.count_requests_in_split(split)
    pending = repo.fetch_pending_requests(
        split=split,
        prompt_version=effective_prompt,
        model_name=effective_model,
        limit=limit,
    )
    all_pending_count = (
        len(pending)
        if limit is None
        else len(
            repo.fetch_pending_requests(
                split=split,
                prompt_version=effective_prompt,
                model_name=effective_model,
            )
        )
    )
    already_cached = max(0, total_in_split - all_pending_count)

    summary = ExtractionBatchSummary(
        split=split,
        prompt_version=effective_prompt,
        model_name=effective_model,
        total_in_split=total_in_split,
        already_cached=already_cached,
        attempted=len(pending),
    )

    if not pending:
        if owns_client:
            await active_client.aclose()
        return summary

    semaphore = asyncio.Semaphore(resolved_concurrency)

    async def _process_one(req: PendingRequest) -> None:
        async with semaphore:
            try:
                result = await active_client.extract(req)
                record = ExtractionRecord(
                    request_id=req.request_id,
                    prompt_version=effective_prompt,
                    model_name=effective_model,
                    extracted=result.extracted,
                    tokens_in=result.tokens_in,
                    tokens_out=result.tokens_out,
                    latency_ms=result.latency_ms,
                    created_at=datetime.now(UTC).isoformat(),
                )
                repo.save_extraction(record)
                summary.succeeded += 1
                summary.total_tokens_in += result.tokens_in
                summary.total_tokens_out += result.tokens_out
                summary.total_latency_ms += result.latency_ms
            except Exception as exc:
                summary.failed += 1
                logger.error(
                    "Falha ao extrair pedido %s: %s",
                    req.request_id,
                    exc,
                )

    try:
        tasks = [asyncio.create_task(_process_one(req)) for req in pending]
        await asyncio.gather(*tasks)
    finally:
        if owns_client:
            await active_client.aclose()

    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos da CLI de extração."""
    parser = argparse.ArgumentParser(
        description=(
            "Extrai intenção e entidades estruturadas dos pedidos em `olx.db` "
            "com cache idempotente na tabela `request_extractions`."
        )
    )
    parser.add_argument(
        "--split",
        choices=("train", "eval", "all"),
        default="train",
        help="Subconjunto de pedidos a processar (padrão: train).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limite máximo de pedidos pendentes nesta execução.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Número máximo de chamadas simultâneas ao LLM.",
    )
    parser.add_argument(
        "--prompt-version",
        type=str,
        default=None,
        help="Versão do prompt XML (ex.: v1).",
    )
    parser.add_argument(
        "--model-name",
        type=str,
        default=None,
        help="Nome do modelo Gemini (ex.: gemini-2.5-flash).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Caminho alternativo para o banco SQLite.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do pipeline de extração de entidades."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)
    split = cast(SplitName, args.split)

    summary = asyncio.run(
        run_extraction_pipeline(
            split=split,
            max_concurrency=args.concurrency,
            limit=args.limit,
            prompt_version=args.prompt_version,
            model_name=args.model_name,
            db_path=args.db_path,
        )
    )

    print(
        f"[Extração] split={summary.split} model={summary.model_name} "
        f"prompt={summary.prompt_version} total_split={summary.total_in_split} "
        f"cached={summary.already_cached} attempted={summary.attempted} "
        f"succeeded={summary.succeeded} failed={summary.failed} "
        f"tokens_in={summary.total_tokens_in} tokens_out={summary.total_tokens_out} "
        f"avg_latency_ms={summary.avg_latency_ms:.2f}"
    )
    return 0 if summary.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
