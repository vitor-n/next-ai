"""Repositório SQLite para cache idempotente de extrações em `olx.db`."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from src.extraction.models import (
    ExtractedEntities,
    ExtractionRecord,
    PendingRequest,
    SplitName,
)

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS request_extractions (
    request_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model_name TEXT NOT NULL,
    extracted_json TEXT NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (request_id, prompt_version, model_name),
    FOREIGN KEY (request_id) REFERENCES requests(request_id)
)
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_extractions_version
    ON request_extractions(prompt_version, model_name)
"""


def _split_where_clause(split: SplitName, alias: str = "r") -> str:
    """Retorna a cláusula SQL de filtro para o split solicitado."""
    if split == "train":
        return f"{alias}.is_train = 1"
    if split == "eval":
        return f"{alias}.is_train = 0"
    if split == "all":
        return "1 = 1"
    raise ValueError(f"Split inválido: {split!r}")


class ExtractionRepository:
    """Gerencia leitura de pendentes e persistência em `request_extractions`."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._write_lock = threading.Lock()

    @property
    def db_path(self) -> Path:
        """Caminho do banco SQLite utilizado pelo repositório."""
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        """Abre conexão SQLite configurada com WAL, busy_timeout e foreign keys."""
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def ensure_schema(self) -> None:
        """Cria a tabela `request_extractions` e seu índice de forma idempotente."""
        with self._write_lock, self._connect() as conn:
            conn.execute(_CREATE_TABLE_SQL)
            conn.execute(_CREATE_INDEX_SQL)
            conn.commit()

    def count_requests_in_split(self, split: SplitName) -> int:
        """Retorna a quantidade total de pedidos existentes no split informado."""
        where_sql = _split_where_clause(split, alias="r")
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS total FROM requests r WHERE {where_sql}"
            ).fetchone()
            return int(row["total"]) if row is not None else 0

    def fetch_pending_requests(
        self,
        *,
        split: SplitName,
        prompt_version: str,
        model_name: str,
        limit: int | None = None,
    ) -> list[PendingRequest]:
        """Lista pedidos ainda sem cache para `(prompt_version, model_name)` sem PII."""
        where_sql = _split_where_clause(split, alias="r")
        query = f"""
            SELECT r.request_id, r.channel, r.timestamp, r.body
            FROM requests r
            LEFT JOIN request_extractions e
                ON e.request_id = r.request_id
                AND e.prompt_version = ?
                AND e.model_name = ?
            WHERE {where_sql}
              AND e.request_id IS NULL
            ORDER BY r.request_id ASC
        """
        params: list[object] = [prompt_version, model_name]
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()

        return [
            PendingRequest(
                request_id=str(row["request_id"]),
                channel=str(row["channel"]),
                timestamp=str(row["timestamp"]),
                body=str(row["body"]),
            )
            for row in rows
        ]

    def save_extraction(self, record: ExtractionRecord) -> None:
        """Persiste uma extração individual com commit imediato para retomada segura."""
        payload_json = record.extracted.model_dump_json()
        with self._write_lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO request_extractions (
                    request_id,
                    prompt_version,
                    model_name,
                    extracted_json,
                    tokens_in,
                    tokens_out,
                    latency_ms,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id, prompt_version, model_name) DO UPDATE SET
                    extracted_json = excluded.extracted_json,
                    tokens_in = excluded.tokens_in,
                    tokens_out = excluded.tokens_out,
                    latency_ms = excluded.latency_ms,
                    created_at = excluded.created_at
                """,
                (
                    record.request_id,
                    record.prompt_version,
                    record.model_name,
                    payload_json,
                    record.tokens_in,
                    record.tokens_out,
                    record.latency_ms,
                    record.created_at,
                ),
            )
            conn.commit()

    def get_extraction(
        self,
        *,
        request_id: str,
        prompt_version: str,
        model_name: str,
    ) -> ExtractionRecord | None:
        """Recupera uma extração específica do cache, ou None se não existir."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    request_id,
                    prompt_version,
                    model_name,
                    extracted_json,
                    tokens_in,
                    tokens_out,
                    latency_ms,
                    created_at
                FROM request_extractions
                WHERE request_id = ?
                  AND prompt_version = ?
                  AND model_name = ?
                """,
                (request_id, prompt_version, model_name),
            ).fetchone()

        if row is None:
            return None

        return ExtractionRecord(
            request_id=str(row["request_id"]),
            prompt_version=str(row["prompt_version"]),
            model_name=str(row["model_name"]),
            extracted=ExtractedEntities.model_validate_json(str(row["extracted_json"])),
            tokens_in=int(row["tokens_in"]),
            tokens_out=int(row["tokens_out"]),
            latency_ms=int(row["latency_ms"]),
            created_at=str(row["created_at"]),
        )
