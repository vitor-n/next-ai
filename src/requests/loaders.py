"""Parsers de pedidos de comprovantes para CSV, Slack JSON e arquivos `.eml`."""

from __future__ import annotations

import email
import email.policy
import json
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

import polars as pl

from src.config import PROJECT_ROOT, settings
from src.policy.catalog import PolicyCatalog
from src.requests.models import PaymentRequest

_REQUEST_ID_NUM_RE = re.compile(r"(\d+)$")


def _default_timezone() -> timezone:
    """Retorna o fuso horário padrão configurado em `settings.toml`."""
    offset_hours = int(settings.default_timezone_offset_hours)
    return timezone(timedelta(hours=offset_hours))


def _resolve_path(path: Path | str | None, setting_value: str) -> Path:
    """Resolve caminho explícito ou usa o padrão configurado relativo à raiz."""
    if path is not None:
        return Path(path)
    return PROJECT_ROOT / setting_value


def _parse_csv_datetime(raw_value: str) -> datetime:
    """Converte data/hora textual do CSV para `datetime` com fuso horário."""
    cleaned = raw_value.strip()
    tz = _default_timezone()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    parsed = datetime.fromisoformat(cleaned)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=tz)


def _parse_slack_timestamp(raw_ts: str | float | int) -> datetime:
    """Converte Unix epoch do Slack (`ts`) para `datetime` no fuso padrão."""
    epoch_seconds = float(raw_ts)
    return datetime.fromtimestamp(epoch_seconds, tz=_default_timezone())


def _parse_email_datetime(raw_date: str | None, source_name: str) -> datetime:
    """Converte cabeçalho `Date` RFC 2822 para `datetime` com fuso horário."""
    if not raw_date or not raw_date.strip():
        raise ValueError(f"Cabeçalho Date ausente no e-mail {source_name}.")
    parsed = parsedate_to_datetime(raw_date.strip())
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_default_timezone())
    return parsed


def _extract_email_body(message: EmailMessage) -> str:
    """Extrai o corpo textual de um `EmailMessage` preservando UTF-8."""
    body_part = message.get_body(preferencelist=("plain", "html"))
    if body_part is not None:
        content = body_part.get_content()
        if isinstance(content, str):
            return content
    payload = message.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = message.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    raw_payload = message.get_payload()
    return raw_payload if isinstance(raw_payload, str) else ""


def _request_sort_key(request: PaymentRequest) -> tuple[int, str]:
    """Chave de ordenação natural por `request_id` (ex.: PED-0001 .. PED-8000)."""
    match = _REQUEST_ID_NUM_RE.search(request.request_id)
    if match:
        return (int(match.group(1)), request.request_id)
    return (0, request.request_id)


def load_csv_requests(
    catalog: PolicyCatalog,
    path: Path | str | None = None,
) -> list[PaymentRequest]:
    """Carrega pedidos de `pedidos.csv` e reconcilia a área via e-mail."""
    csv_path = _resolve_path(path, str(settings.requests_csv_path))
    df = pl.read_csv(csv_path, encoding="utf8")

    requests: list[PaymentRequest] = []
    for row in df.iter_rows(named=True):
        requester = catalog.resolver_solicitante(
            email=str(row["email"]),
            name=str(row["solicitante"]),
            declared_area=str(row["area"]) if row["area"] is not None else None,
        )
        requests.append(
            PaymentRequest(
                request_id=str(row["id_pedido"]),
                channel="csv",
                timestamp=_parse_csv_datetime(str(row["data_hora"])),
                requester=requester,
                subject=None,
                body=str(row["texto"]),
                source_file=csv_path.name,
            )
        )
    return requests


def load_slack_requests(
    catalog: PolicyCatalog,
    path: Path | str | None = None,
) -> list[PaymentRequest]:
    """Carrega pedidos de `slack_export.json` e resolve a área via `id_slack`."""
    slack_path = _resolve_path(path, str(settings.requests_slack_path))
    raw_data: Any = json.loads(slack_path.read_text(encoding="utf-8"))

    messages: list[dict[str, Any]]
    if isinstance(raw_data, dict):
        messages = list(raw_data.get("messages", []))
    elif isinstance(raw_data, list):
        messages = list(raw_data)
    else:
        raise ValueError(f"Formato inesperado em {slack_path.name}.")

    requests: list[PaymentRequest] = []
    for msg in messages:
        request_id = str(msg.get("pedido_id") or msg.get("id_pedido") or "").strip()
        if not request_id:
            raise ValueError(
                f"Mensagem sem identificador de pedido em {slack_path.name}."
            )
        requester = catalog.resolver_solicitante(
            slack_id=str(msg.get("user") or ""),
            name=str(msg.get("user_name") or ""),
        )
        requests.append(
            PaymentRequest(
                request_id=request_id,
                channel="slack",
                timestamp=_parse_slack_timestamp(msg["ts"]),
                requester=requester,
                subject=None,
                body=str(msg.get("text") or ""),
                source_file=slack_path.name,
            )
        )
    return requests


def load_email_requests(
    catalog: PolicyCatalog,
    directory: Path | str | None = None,
) -> list[PaymentRequest]:
    """Carrega arquivos `*.eml` com `email.policy.default` preservando UTF-8."""
    emails_dir = _resolve_path(directory, str(settings.requests_emails_dir))
    eml_files = sorted(emails_dir.glob("*.eml"))

    requests: list[PaymentRequest] = []
    for eml_path in eml_files:
        message = email.message_from_bytes(
            eml_path.read_bytes(),
            policy=email.policy.default,
        )
        display_name, email_address = parseaddr(str(message["From"] or ""))
        requester = catalog.resolver_solicitante(
            email=email_address,
            name=display_name,
        )
        raw_subject = message["Subject"]
        subject = str(raw_subject) if raw_subject is not None else None
        requests.append(
            PaymentRequest(
                request_id=eml_path.stem,
                channel="email",
                timestamp=_parse_email_datetime(
                    str(message["Date"]) if message["Date"] is not None else None,
                    eml_path.name,
                ),
                requester=requester,
                subject=subject,
                body=_extract_email_body(message),
                source_file=eml_path.name,
            )
        )
    return requests


def load_all_requests(
    catalog: PolicyCatalog | None = None,
    *,
    csv_path: Path | str | None = None,
    slack_path: Path | str | None = None,
    emails_dir: Path | str | None = None,
) -> list[PaymentRequest]:
    """Carrega e unifica todos os canais de pedidos ordenados por `request_id`."""
    resolved_catalog = catalog if catalog is not None else PolicyCatalog.from_excel()

    all_requests = [
        *load_csv_requests(resolved_catalog, path=csv_path),
        *load_slack_requests(resolved_catalog, path=slack_path),
        *load_email_requests(resolved_catalog, directory=emails_dir),
    ]

    seen_ids: set[str] = set()
    duplicates: list[str] = []
    for req in all_requests:
        if req.request_id in seen_ids:
            duplicates.append(req.request_id)
        seen_ids.add(req.request_id)
    if duplicates:
        sample = ", ".join(sorted(duplicates)[:10])
        raise ValueError(f"Pedidos duplicados detectados entre canais: {sample}")

    all_requests.sort(key=_request_sort_key)
    return all_requests
