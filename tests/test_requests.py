"""Testes unitários dos modelos e loaders de pedidos (CSV, Slack e EML)."""

import json
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.config import PROJECT_ROOT, settings
from src.policy.catalog import PolicyCatalog
from src.requests.loaders import (
    load_all_requests,
    load_csv_requests,
    load_email_requests,
    load_slack_requests,
)
from src.requests.models import PaymentRequest, RequesterIdentity

REAL_CSV_PATH = PROJECT_ROOT / str(settings.requests_csv_path)


@pytest.fixture
def sample_catalog() -> PolicyCatalog:
    """Catálogo mínimo com solicitantes para testes de ingestão."""
    return PolicyCatalog(
        cost_centers=[],
        suppliers=[],
        requesters=[
            RequesterIdentity(
                name="Sérgio Viana",
                email="sergio.viana@empresa-ficticia.example",
                slack_id="U020FICT20",
                area="Facilities",
                is_resolved=True,
            ),
            RequesterIdentity(
                name="Aline Barros",
                email="aline.barros@empresa-ficticia.example",
                slack_id="U005FICT05",
                area="Tech",
                is_resolved=True,
            ),
            RequesterIdentity(
                name="Renata Costa",
                email="renata.costa@empresa-ficticia.example",
                slack_id="U010FICT10",
                area="RH",
                is_resolved=True,
            ),
        ],
    )


def _write_sample_eml(
    directory: Path,
    filename: str,
    *,
    sender: str,
    date_header: str,
    subject: str,
    body: str,
) -> Path:
    """Cria arquivo `.eml` UTF-8 válido no diretório temporário."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "financeiro@empresa-ficticia.example"
    msg["Date"] = date_header
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")
    target = directory / filename
    target.write_bytes(msg.as_bytes())
    return target


def test_payment_request_model_forbids_extra_fields() -> None:
    """Garante contrato estrito dos DTOs Pydantic v2."""
    with pytest.raises(ValidationError):
        RequesterIdentity(
            name="Teste",
            area="Tech",
            extra_field="invalido",  # type: ignore[call-arg]
        )


def test_payment_request_full_text() -> None:
    """Combina assunto e corpo quando `subject` está presente."""
    req = PaymentRequest(
        request_id="PED-0001",
        channel="email",
        timestamp=datetime(2026, 11, 9, 15, 56, tzinfo=timezone(timedelta(hours=-3))),
        requester=RequesterIdentity(name="Renata Costa", area="RH", is_resolved=True),
        subject="Comprovante - urgente",
        body="Preciso do comprovante.\r\nObrigado.",
        source_file="PED-0001.eml",
    )
    assert req.full_text == "Comprovante - urgente\nPreciso do comprovante.\nObrigado."


def test_load_csv_requests_reconciles_area(
    tmp_path: Path,
    sample_catalog: PolicyCatalog,
) -> None:
    """Lê CSV UTF-8, converte data_hora e reconcilia área oficial via e-mail."""
    csv_file = tmp_path / "pedidos.csv"
    csv_file.write_text(
        "id_pedido,data_hora,solicitante,email,area,texto\n"
        "PED-0006,2026-11-24 17:34,Sérgio Viana,"
        "sergio.viana@empresa-ficticia.example,Finanças,"
        '"Bom dia! Comprovante de manutenção."\n',
        encoding="utf-8",
    )

    requests = load_csv_requests(sample_catalog, path=csv_file)
    assert len(requests) == 1
    req = requests[0]
    assert req.request_id == "PED-0006"
    assert req.channel == "csv"
    assert req.timestamp == datetime(
        2026, 11, 24, 17, 34, tzinfo=timezone(timedelta(hours=-3))
    )
    assert req.requester.area == "Facilities"
    assert req.requester.declared_area == "Finanças"
    assert req.requester.is_resolved is True
    assert "manutenção" in req.body


def test_load_slack_requests_parses_epoch_and_resolves_user(
    tmp_path: Path,
    sample_catalog: PolicyCatalog,
) -> None:
    """Lê export do Slack, converte `ts` Unix epoch e resolve área por `id_slack`."""
    slack_file = tmp_path / "slack_export.json"
    payload = {
        "channel": "#pedidos-financeiro",
        "messages": [
            {
                "pedido_id": "PED-0003",
                "ts": "1794859380.644030",
                "user": "U005FICT05",
                "user_name": "Aline Barros",
                "text": "bom dia, preciso do comprovante da ação de ontem.",
            }
        ],
    }
    slack_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    requests = load_slack_requests(sample_catalog, path=slack_file)
    assert len(requests) == 1
    req = requests[0]
    assert req.request_id == "PED-0003"
    assert req.channel == "slack"
    assert req.timestamp.tzinfo == timezone(timedelta(hours=-3))
    assert req.requester.area == "Tech"
    assert req.requester.slack_id == "U005FICT05"
    assert req.requester.is_resolved is True
    assert "ação" in req.body


def test_load_email_requests_preserves_utf8_without_mojibake(
    tmp_path: Path,
    sample_catalog: PolicyCatalog,
) -> None:
    """Lê `.eml` com `email.policy.default`, preservando UTF-8 e cabeçalhos RFC 2822."""
    _write_sample_eml(
        tmp_path,
        "PED-0001.eml",
        sender="Renata Costa <renata.costa@empresa-ficticia.example>",
        date_header="Mon, 09 Nov 2026 15:56:00 -0300",
        subject="Comprovante — Estrela Representações",
        body="Olá, time financeiro!\n\nPreciso do PIX de R$ 18.227,78.",
    )

    requests = load_email_requests(sample_catalog, directory=tmp_path)
    assert len(requests) == 1
    req = requests[0]
    assert req.request_id == "PED-0001"
    assert req.channel == "email"
    assert req.timestamp == datetime(
        2026, 11, 9, 15, 56, tzinfo=timezone(timedelta(hours=-3))
    )
    assert req.subject == "Comprovante — Estrela Representações"
    assert "Olá, time financeiro!" in req.body
    assert "Ã" not in req.body
    assert req.requester.area == "RH"
    assert req.requester.is_resolved is True


def test_load_all_requests_merges_and_sorts_by_id(
    tmp_path: Path,
    sample_catalog: PolicyCatalog,
) -> None:
    """Unifica os 3 canais e ordena por `request_id`."""
    csv_file = tmp_path / "pedidos.csv"
    csv_file.write_text(
        "id_pedido,data_hora,solicitante,email,area,texto\n"
        "PED-0010,2026-11-24 17:34,Sérgio Viana,"
        "sergio.viana@empresa-ficticia.example,Facilities,Pedido CSV\n",
        encoding="utf-8",
    )
    slack_file = tmp_path / "slack.json"
    slack_file.write_text(
        json.dumps(
            {
                "channel": "#financeiro",
                "messages": [
                    {
                        "pedido_id": "PED-0002",
                        "ts": "1794859380.0",
                        "user": "U005FICT05",
                        "user_name": "Aline Barros",
                        "text": "Pedido Slack",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    eml_dir = tmp_path / "emails"
    eml_dir.mkdir()
    _write_sample_eml(
        eml_dir,
        "PED-0001.eml",
        sender="Renata Costa <renata.costa@empresa-ficticia.example>",
        date_header="Mon, 09 Nov 2026 15:56:00 -0300",
        subject="Assunto",
        body="Pedido EML",
    )

    requests = load_all_requests(
        sample_catalog,
        csv_path=csv_file,
        slack_path=slack_file,
        emails_dir=eml_dir,
    )
    assert [r.request_id for r in requests] == ["PED-0001", "PED-0002", "PED-0010"]
    assert [r.channel for r in requests] == ["email", "slack", "csv"]


def test_load_all_requests_rejects_duplicate_ids(
    tmp_path: Path,
    sample_catalog: PolicyCatalog,
) -> None:
    """Levanta ValueError se houver `request_id` duplicado entre canais."""
    csv_file = tmp_path / "pedidos.csv"
    csv_file.write_text(
        "id_pedido,data_hora,solicitante,email,area,texto\n"
        "PED-0001,2026-11-24 17:34,Sérgio Viana,"
        "sergio.viana@empresa-ficticia.example,Facilities,Pedido CSV\n",
        encoding="utf-8",
    )
    slack_file = tmp_path / "slack.json"
    slack_file.write_text(
        json.dumps(
            {
                "channel": "#financeiro",
                "messages": [
                    {
                        "pedido_id": "PED-0001",
                        "ts": "1794859380.0",
                        "user": "U005FICT05",
                        "user_name": "Aline Barros",
                        "text": "Duplicado",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    eml_dir = tmp_path / "emails"
    eml_dir.mkdir()

    with pytest.raises(ValueError, match="Pedidos duplicados"):
        load_all_requests(
            sample_catalog,
            csv_path=csv_file,
            slack_path=slack_file,
            emails_dir=eml_dir,
        )


@pytest.mark.skipif(
    not Path(REAL_CSV_PATH).exists(),
    reason="Base bruta local não disponível no ambiente.",
)
def test_load_all_real_requests_volume_and_resolution() -> None:
    """Comprova leitura dos 8.000 pedidos reais com 100% de área resolvida."""
    requests = load_all_requests()
    assert len(requests) == 8000
    assert sum(1 for r in requests if r.channel == "csv") == 3000
    assert sum(1 for r in requests if r.channel == "slack") == 3000
    assert sum(1 for r in requests if r.channel == "email") == 2000
    assert all(r.requester.is_resolved and r.requester.area for r in requests)
    assert requests[0].request_id == "PED-0001"
    assert requests[-1].request_id == "PED-8000"
