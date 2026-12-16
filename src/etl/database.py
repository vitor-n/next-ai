"""Persistência unificada no banco SQLite `olx.db` com schema padronizado em inglês."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import polars as pl

from src.policy.catalog import CostCenterRecord, PolicyCatalog, SupplierRecord
from src.requests.models import PaymentRequest, RequesterIdentity

_WHITESPACE_RE = re.compile(r"\s+")

_RECEIPTS_DB_COLUMNS: tuple[str, ...] = (
    "protocol",
    "payment_date",
    "amount_cents",
    "cnpj",
    "beneficiary_name",
    "beneficiary_norm",
    "cost_center",
    "version",
    "masked_account",
    "source_file",
    "quality_flags",
)

_ALL_TABLES_TO_DROP: tuple[str, ...] = (
    "receipts",
    "cost_centers",
    "requesters",
    "suppliers",
    "requests",
    "train_labels",
    # Limpeza de tabelas legadas em PT-BR para garantir idempotência total
    "comprovantes",
    "centros_de_custo",
    "solicitantes",
    "fornecedores",
    "pedidos",
    "treino_gabarito",
)


def normalize_search_text(text: str | None) -> str | None:
    """Normaliza texto para busca SQL case-insensitive e sem acentos."""
    if not text:
        return None
    decomposed = unicodedata.normalize("NFKD", text.strip())
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = _WHITESPACE_RE.sub(" ", without_accents).casefold()
    return cleaned or None


def load_train_answers(path: Path) -> list[dict[str, Any]]:
    """Carrega o gabarito de treino (`respostas_treino.csv`) via Polars."""
    if not path.exists():
        return []
    df = pl.read_csv(path, encoding="utf8")
    records: list[dict[str, Any]] = []
    for row in df.iter_rows(named=True):
        records.append(
            {
                "request_id": str(row["id_pedido"]).strip(),
                "action": str(row["acao"]).strip(),
                "protocol": (
                    str(row["protocolo"]).strip()
                    if row.get("protocolo") is not None
                    and str(row["protocolo"]).strip()
                    else None
                ),
                "source_file": (
                    str(row["arquivo"]).strip()
                    if row.get("arquivo") is not None and str(row["arquivo"]).strip()
                    else None
                ),
                "reason": (
                    str(row["motivo"]).strip()
                    if row.get("motivo") is not None and str(row["motivo"]).strip()
                    else None
                ),
            }
        )
    return records


def _is_divergent_area(declared: str | None, official: str | None) -> int:
    """Retorna 1 quando a área informada diverge da área oficial, senão 0."""
    if not declared or not official:
        return 0
    return int(
        (normalize_search_text(declared) or "")
        != (normalize_search_text(official) or "")
    )


def _create_schema(conn: sqlite3.Connection) -> None:
    """Recria de forma idempotente todas as tabelas e índices de `olx.db`."""
    for table in _ALL_TABLES_TO_DROP:
        conn.execute(f"DROP TABLE IF EXISTS {table}")

    conn.execute(
        """
        CREATE TABLE receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            protocol TEXT,
            payment_date TEXT,
            amount_cents INTEGER,
            cnpj TEXT,
            beneficiary_name TEXT,
            beneficiary_norm TEXT,
            cost_center TEXT,
            version INTEGER NOT NULL,
            masked_account TEXT,
            source_file TEXT NOT NULL,
            quality_flags TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_receipts_protocol ON receipts(protocol)")
    conn.execute("CREATE INDEX idx_receipts_payment_date ON receipts(payment_date)")
    conn.execute("CREATE INDEX idx_receipts_cnpj ON receipts(cnpj)")
    conn.execute("CREATE INDEX idx_receipts_cost_center ON receipts(cost_center)")
    conn.execute(
        "CREATE INDEX idx_receipts_beneficiary_norm ON receipts(beneficiary_norm)"
    )

    conn.execute(
        """
        CREATE TABLE cost_centers (
            code TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            owner_area TEXT NOT NULL,
            is_restricted INTEGER NOT NULL,
            allowed_areas TEXT
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE requesters (
            email TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            area TEXT NOT NULL,
            slack_id TEXT NOT NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE suppliers (
            cnpj TEXT NOT NULL,
            legal_name TEXT NOT NULL,
            default_cost_center TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_suppliers_cnpj ON suppliers(cnpj)")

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
    conn.execute("CREATE INDEX idx_requests_is_train ON requests(is_train)")
    conn.execute("CREATE INDEX idx_requests_official_area ON requests(official_area)")

    conn.execute(
        """
        CREATE TABLE train_labels (
            request_id TEXT PRIMARY KEY,
            action TEXT NOT NULL,
            protocol TEXT,
            source_file TEXT,
            reason TEXT
        )
        """
    )


def write_unified_sqlite(
    *,
    db_file: Path,
    winners_df: pl.DataFrame,
    policy_catalog: PolicyCatalog | None = None,
    cost_centers: Sequence[CostCenterRecord] | None = None,
    suppliers: Sequence[SupplierRecord] | None = None,
    requesters: Sequence[RequesterIdentity] | None = None,
    requests: Sequence[PaymentRequest] = (),
    train_answers: Sequence[dict[str, Any]] = (),
) -> dict[str, int]:
    """Recria o banco `olx.db` e grava comprovantes, cadastros, pedidos e treino."""
    db_file.parent.mkdir(parents=True, exist_ok=True)

    cc_rows = (
        list(cost_centers)
        if cost_centers is not None
        else (
            list(policy_catalog.cost_centers.values())
            if policy_catalog is not None
            else []
        )
    )
    supplier_rows = (
        list(suppliers)
        if suppliers is not None
        else (policy_catalog.suppliers if policy_catalog is not None else [])
    )
    requester_rows = (
        list(requesters)
        if requesters is not None
        else (policy_catalog.requesters if policy_catalog is not None else [])
    )

    if winners_df.height > 0:
        if "beneficiary_norm" not in winners_df.columns:
            winners_to_write = winners_df.with_columns(
                pl.col("beneficiary_name")
                .map_elements(normalize_search_text, return_dtype=pl.String)
                .alias("beneficiary_norm")
            )
        else:
            winners_to_write = winners_df
        receipt_records = winners_to_write.select(_RECEIPTS_DB_COLUMNS).rows()
    else:
        receipt_records = []

    train_ids = {row["request_id"] for row in train_answers}
    request_records = [
        (
            req.request_id,
            req.channel,
            req.timestamp.isoformat(),
            req.requester.name,
            req.requester.email,
            req.requester.slack_id,
            req.requester.declared_area,
            req.requester.area,
            _is_divergent_area(req.requester.declared_area, req.requester.area),
            req.full_text,
            1 if req.request_id in train_ids else 0,
        )
        for req in requests
    ]

    cc_records = [
        (
            cc.code,
            cc.description,
            cc.owner_area,
            int(cc.is_restricted),
            (
                json.dumps(list(cc.allowed_areas), ensure_ascii=False)
                if cc.allowed_areas
                else None
            ),
        )
        for cc in cc_rows
    ]
    requester_records = [
        (req.email, req.name, req.area, req.slack_id)
        for req in requester_rows
        if req.email and req.area and req.slack_id
    ]
    supplier_records = [
        (sup.cnpj, sup.legal_name, sup.default_cost_center) for sup in supplier_rows
    ]
    train_records = [
        (
            row["request_id"],
            row["action"],
            row["protocol"],
            row["source_file"],
            row["reason"],
        )
        for row in train_answers
    ]

    placeholders = ", ".join("?" for _ in _RECEIPTS_DB_COLUMNS)
    cols_sql = ", ".join(_RECEIPTS_DB_COLUMNS)

    with sqlite3.connect(db_file) as conn:
        _create_schema(conn)
        conn.executemany(
            f"INSERT INTO receipts ({cols_sql}) VALUES ({placeholders})",
            receipt_records,
        )
        conn.executemany(
            "INSERT INTO cost_centers "
            "(code, description, owner_area, is_restricted, allowed_areas) "
            "VALUES (?, ?, ?, ?, ?)",
            cc_records,
        )
        conn.executemany(
            "INSERT INTO requesters (email, name, area, slack_id) VALUES (?, ?, ?, ?)",
            requester_records,
        )
        conn.executemany(
            "INSERT INTO suppliers (cnpj, legal_name, default_cost_center) "
            "VALUES (?, ?, ?)",
            supplier_records,
        )
        conn.executemany(
            "INSERT INTO requests ("
            "request_id, channel, timestamp, requester_name, requester_email, "
            "slack_id, declared_area, official_area, is_area_divergent, body, is_train"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            request_records,
        )
        conn.executemany(
            "INSERT INTO train_labels "
            "(request_id, action, protocol, source_file, reason) "
            "VALUES (?, ?, ?, ?, ?)",
            train_records,
        )
        conn.commit()

    return {
        "receipts": len(receipt_records),
        "cost_centers": len(cc_records),
        "requesters": len(requester_records),
        "suppliers": len(supplier_records),
        "requests": len(request_records),
        "train_labels": len(train_records),
    }
