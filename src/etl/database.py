"""Persistência unificada no banco SQLite `olx.db`."""

from __future__ import annotations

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

_COMPROVANTES_DB_COLUMNS: tuple[str, ...] = (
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
                "id_pedido": str(row["id_pedido"]).strip(),
                "acao": str(row["acao"]).strip(),
                "protocolo": (
                    str(row["protocolo"]).strip()
                    if row.get("protocolo") is not None
                    and str(row["protocolo"]).strip()
                    else None
                ),
                "arquivo": (
                    str(row["arquivo"]).strip()
                    if row.get("arquivo") is not None and str(row["arquivo"]).strip()
                    else None
                ),
                "motivo": (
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
    for table in (
        "comprovantes",
        "centros_de_custo",
        "solicitantes",
        "fornecedores",
        "pedidos",
        "treino_gabarito",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")

    conn.execute(
        """
        CREATE TABLE comprovantes (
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
    conn.execute("CREATE INDEX idx_comprovantes_protocol ON comprovantes(protocol)")
    conn.execute(
        "CREATE INDEX idx_comprovantes_payment_date ON comprovantes(payment_date)"
    )
    conn.execute("CREATE INDEX idx_comprovantes_cnpj ON comprovantes(cnpj)")
    conn.execute(
        "CREATE INDEX idx_comprovantes_cost_center ON comprovantes(cost_center)"
    )
    conn.execute(
        "CREATE INDEX idx_comprovantes_beneficiary_norm "
        "ON comprovantes(beneficiary_norm)"
    )

    conn.execute(
        """
        CREATE TABLE centros_de_custo (
            codigo TEXT PRIMARY KEY,
            descricao TEXT NOT NULL,
            area_dona TEXT NOT NULL,
            restrito TEXT NOT NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE solicitantes (
            email TEXT PRIMARY KEY,
            nome TEXT NOT NULL,
            area TEXT NOT NULL,
            id_slack TEXT NOT NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE fornecedores (
            cnpj TEXT NOT NULL,
            razao_social TEXT NOT NULL,
            centro_custo_padrao TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_fornecedores_cnpj ON fornecedores(cnpj)")

    conn.execute(
        """
        CREATE TABLE pedidos (
            id_pedido TEXT PRIMARY KEY,
            canal TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            solicitante_nome TEXT NOT NULL,
            solicitante_email TEXT,
            id_slack TEXT,
            area_informada TEXT,
            area_oficial TEXT,
            area_divergente INTEGER NOT NULL,
            texto TEXT NOT NULL,
            is_train INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_pedidos_is_train ON pedidos(is_train)")
    conn.execute("CREATE INDEX idx_pedidos_area_oficial ON pedidos(area_oficial)")

    conn.execute(
        """
        CREATE TABLE treino_gabarito (
            id_pedido TEXT PRIMARY KEY,
            acao TEXT NOT NULL,
            protocolo TEXT,
            arquivo TEXT,
            motivo TEXT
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
        receipt_records = winners_to_write.select(_COMPROVANTES_DB_COLUMNS).rows()
    else:
        receipt_records = []

    train_ids = {row["id_pedido"] for row in train_answers}
    pedido_records = [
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
        (cc.code, cc.description, cc.owner_area, cc.restricted_raw) for cc in cc_rows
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
            row["id_pedido"],
            row["acao"],
            row["protocolo"],
            row["arquivo"],
            row["motivo"],
        )
        for row in train_answers
    ]

    placeholders = ", ".join("?" for _ in _COMPROVANTES_DB_COLUMNS)
    cols_sql = ", ".join(_COMPROVANTES_DB_COLUMNS)

    with sqlite3.connect(db_file) as conn:
        _create_schema(conn)
        conn.executemany(
            f"INSERT INTO comprovantes ({cols_sql}) VALUES ({placeholders})",
            receipt_records,
        )
        conn.executemany(
            "INSERT INTO centros_de_custo (codigo, descricao, area_dona, restrito) "
            "VALUES (?, ?, ?, ?)",
            cc_records,
        )
        conn.executemany(
            "INSERT INTO solicitantes (email, nome, area, id_slack) "
            "VALUES (?, ?, ?, ?)",
            requester_records,
        )
        conn.executemany(
            "INSERT INTO fornecedores (cnpj, razao_social, centro_custo_padrao) "
            "VALUES (?, ?, ?)",
            supplier_records,
        )
        conn.executemany(
            "INSERT INTO pedidos ("
            "id_pedido, canal, timestamp, solicitante_nome, solicitante_email, "
            "id_slack, area_informada, area_oficial, area_divergente, texto, is_train"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            pedido_records,
        )
        conn.executemany(
            "INSERT INTO treino_gabarito (id_pedido, acao, protocolo, arquivo, motivo) "
            "VALUES (?, ?, ?, ?, ?)",
            train_records,
        )
        conn.commit()

    return {
        "comprovantes": len(receipt_records),
        "centros_de_custo": len(cc_records),
        "solicitantes": len(requester_records),
        "fornecedores": len(supplier_records),
        "pedidos": len(pedido_records),
        "treino_gabarito": len(train_records),
    }
