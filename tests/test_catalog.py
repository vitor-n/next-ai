"""Testes unitários do catálogo de centros de custo, fornecedores e solicitantes."""

from pathlib import Path

import pytest

from src.config import PROJECT_ROOT, settings
from src.policy.catalog import CostCenterRecord, PolicyCatalog, SupplierRecord
from src.requests.models import RequesterIdentity

REAL_EXCEL_PATH = PROJECT_ROOT / str(settings.cost_centers_path)


@pytest.fixture
def sample_catalog() -> PolicyCatalog:
    """Cria um catálogo sintético representativo para testes determinísticos."""
    return PolicyCatalog(
        cost_centers=[
            CostCenterRecord(
                code="CC-MKT-01",
                description="Marketing de marca",
                owner_area="Marketing",
                restricted_raw="não",
                is_restricted=False,
            ),
            CostCenterRecord(
                code="CC-RH-02",
                description="Folha de pagamento",
                owner_area="RH",
                restricted_raw="sim (RH e Finanças)",
                is_restricted=True,
            ),
        ],
        suppliers=[
            SupplierRecord(
                legal_name="Agência Lumen Criativa Ltda",
                cnpj="99100200000100",
                default_cost_center="CC-MKT-01",
            ),
        ],
        requesters=[
            RequesterIdentity(
                name="Camila Rocha",
                email="camila.rocha@empresa-ficticia.example",
                slack_id="U001FICT01",
                area="Marketing",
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


@pytest.mark.parametrize(
    ("cost_center", "expected"),
    [
        ("CC-MKT-01", "Marketing"),
        ("cc-mkt-1", "Marketing"),
        ("CC-RH-02", "RH"),
        ("CC-XXX-99", None),
        ("", None),
        (None, None),
    ],
)
def test_area_dona(
    sample_catalog: PolicyCatalog,
    cost_center: str | None,
    expected: str | None,
) -> None:
    """Valida consulta de área dona com normalização de código de centro de custo."""
    assert sample_catalog.area_dona(cost_center) == expected


@pytest.mark.parametrize(
    ("cost_center", "expected"),
    [
        ("CC-RH-02", True),
        ("cc-rh-2", True),
        ("CC-MKT-01", False),
        ("CC-XXX-99", False),
        (None, False),
    ],
)
def test_is_folha(
    sample_catalog: PolicyCatalog,
    cost_center: str | None,
    expected: bool,
) -> None:
    """Valida identificação do centro de custo restrito de folha de pagamento."""
    assert sample_catalog.is_folha(cost_center) is expected


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"cnpj": "99.100.200/0001-00"}, "CC-MKT-01"),
        ({"cnpj": "99100200000100"}, "CC-MKT-01"),
        ({"razao_social": "Agência Lumen Criativa Ltda"}, "CC-MKT-01"),
        ({"razao_social": "agencia lumen criativa ltda"}, "CC-MKT-01"),
        ({"supplier": "99.100.200/0001-00"}, "CC-MKT-01"),
        ({"supplier": "AGÊNCIA LUMEN CRIATIVA LTDA"}, "CC-MKT-01"),
        ({"cnpj": "00.000.000/0001-00"}, None),
        ({"razao_social": "Fornecedor Inexistente"}, None),
        ({}, None),
    ],
)
def test_cc_padrao_por_fornecedor(
    sample_catalog: PolicyCatalog,
    kwargs: dict[str, str],
    expected: str | None,
) -> None:
    """Valida consulta de centro de custo padrão por CNPJ ou razão social."""
    assert sample_catalog.cc_padrao_por_fornecedor(**kwargs) == expected


def test_resolver_solicitante_por_email_sobrescreve_area_declarada(
    sample_catalog: PolicyCatalog,
) -> None:
    """Reconcilia área oficial por e-mail mesmo quando a área declarada diverge."""
    identity = sample_catalog.resolver_solicitante(
        email="  CAMILA.ROCHA@EMPRESA-FICTICIA.EXAMPLE ",
        name="Camila",
        declared_area="Finanças",
    )
    assert identity.is_resolved is True
    assert identity.area == "Marketing"
    assert identity.declared_area == "Finanças"
    assert identity.slack_id == "U001FICT01"


def test_resolver_solicitante_por_slack_id(sample_catalog: PolicyCatalog) -> None:
    """Resolve solicitante a partir do identificador do Slack."""
    identity = sample_catalog.resolver_solicitante(
        slack_id="u010fict10",
        name="Renata Costa",
    )
    assert identity.is_resolved is True
    assert identity.area == "RH"
    assert identity.email == "renata.costa@empresa-ficticia.example"


def test_resolver_solicitante_desconhecido_nao_confia_em_area_declarada(
    sample_catalog: PolicyCatalog,
) -> None:
    """Solicitante fora do cadastro oficial retorna área None e is_resolved=False."""
    identity = sample_catalog.resolver_solicitante(
        email="externo@desconhecido.example",
        name="Pessoa Externa",
        declared_area="Finanças",
    )
    assert identity.is_resolved is False
    assert identity.area is None
    assert identity.declared_area == "Finanças"


@pytest.mark.skipif(
    not Path(REAL_EXCEL_PATH).exists(),
    reason="Base bruta local não disponível no ambiente.",
)
def test_catalog_real_excel_volumes_and_rules() -> None:
    """Valida planilha oficial: 54 CCs, 1.805 fornecedores e 24 solicitantes."""
    catalog = PolicyCatalog.from_excel()
    assert len(catalog.cost_centers) == 54
    assert len(catalog.suppliers) == 1805
    assert len(catalog.requesters) == 24
    assert catalog.is_folha("CC-RH-02") is True
    assert catalog.area_dona("CC-RH-02") == "RH"
    assert catalog.cost_centers["CC-RH-02"].is_restricted is True
    assert catalog.cost_centers["CC-RH-02"].allowed_areas == ("RH", "Finanças")
    assert catalog.cost_centers["CC-MKT-01"].is_restricted is False
    assert catalog.cost_centers["CC-MKT-01"].allowed_areas == ()
    assert catalog.payroll_allowed_areas == ("RH", "Finanças")
