"""Testes unitários parametrizados dos normalizadores e DTO de comprovantes."""

from datetime import date
from decimal import Decimal
import pytest

from src.config import settings
from src.etl.normalizer import (
    normalize_amount,
    normalize_beneficiary_name,
    normalize_cnpj,
    normalize_cost_center,
    normalize_masked_account,
    normalize_payment_date,
    normalize_protocol,
    normalize_version,
)
from src.models import PaymentReceipt


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("PAG-2026-142276", "PAG-2026-142276"),
        ("  pag-2026-000123  ", "PAG-2026-000123"),
        ("PAG-2026-42", "PAG-2026-000042"),
        ("PAG2026041372", "PAG-2026-041372"),
        ("pag2026145345", "PAG-2026-145345"),
        ("", None),
        ("   ", None),
        (None, None),
        ("TOTAL", None),
        ("CC-COM-01", None),
    ],
)
def test_normalizer_protocol(raw: str | None, expected: str | None) -> None:
    """Valida padronização idempotente de protocolo e rejeição de valores inválidos."""
    result = normalize_protocol(raw)
    assert result == expected
    if result is not None:
        assert normalize_protocol(result) == expected


@pytest.mark.parametrize(
    ("raw", "in_cents", "expected_value", "expected_flags"),
    [
        ("R$ 1.234,56", False, Decimal("1234.56"), []),
        ("1.658.995,00", False, Decimal("1658995.00"), []),
        ("1,234.56", False, Decimal("1234.56"), []),
        ("6864.27", False, Decimal("6864.27"), []),
        ("2454,04", False, Decimal("2454.04"), []),
        ("819.6", False, Decimal("819.60"), []),
        ("3216", False, Decimal("3216.00"), []),
        ("1.234", False, Decimal("1234.00"), []),
        ("9067.360000000001", False, Decimal("9067.36"), []),
        ("829.9299999999999", False, Decimal("829.93"), []),
        ("-50,00", False, Decimal("-50.00"), ["negative_amount"]),
        ("R$ -3.417,53", False, Decimal("-3417.53"), ["negative_amount"]),
        ("-8309.030000000001", False, Decimal("-8309.03"), ["negative_amount"]),
        ("0,00", False, Decimal("0.00"), ["zero_amount"]),
        ("R$ 0,00", False, Decimal("0.00"), ["zero_amount"]),
        ("0", False, Decimal("0.00"), ["zero_amount"]),
        ("0000000406102", True, Decimal("4061.02"), []),
        ("-000000064010", True, Decimal("-640.10"), ["negative_amount"]),
        ("0000000000000", True, Decimal("0.00"), ["zero_amount"]),
        ("", False, None, ["invalid_amount"]),
        (None, False, None, ["invalid_amount"]),
        ("99.301.673/0001-00", False, None, ["invalid_amount"]),
        ("valor", False, None, ["invalid_amount"]),
        ("abc", True, None, ["invalid_amount"]),
    ],
)
def test_normalizer_amount(
    raw: str | None,
    in_cents: bool,
    expected_value: Decimal | None,
    expected_flags: list[str],
) -> None:
    """Valida conversão monetária Decimal(2 casas), centavos, floats Excel e flags."""
    value, flags = normalize_amount(raw, in_cents=in_cents)
    assert value == expected_value
    assert flags == expected_flags


@pytest.mark.parametrize(
    ("raw", "expected_date", "expected_flags"),
    [
        ("2026-06-25", "2026-06-25", []),
        ("15-mar-2026", "2026-03-15", []),
        ("20-OUT-2026", "2026-10-20", []),
        ("24/02/2026", "2026-02-24", []),
        ("04/06/26", "2026-06-04", []),
        ("20260326", "2026-03-26", []),
        ("46100", "2026-03-19", []),
        (46315, "2026-10-20", []),
        ("25/08/2027", "2027-08-25", ["non_2026_year"]),
        ("2016-05-10", "2016-05-10", ["non_2026_year"]),
        ("29/04/62", "2062-04-29", ["non_2026_year"]),
        ("13260", "1936-04-20", ["non_2026_year"]),
        ("29/02/2024", "2024-02-29", ["non_2026_year"]),
        ("30/02/2026", None, ["invalid_date"]),
        ("29/02/2026", None, ["invalid_date"]),
        ("2026-13-25", None, ["invalid_date"]),
        ("15-xxx-2026", None, ["invalid_date"]),
        ("", None, ["invalid_date"]),
        (None, None, ["invalid_date"]),
    ],
)
def test_normalizer_payment_date(
    raw: str | int | None,
    expected_date: str | None,
    expected_flags: list[str],
) -> None:
    """Valida formatos de data, calendário real e flag non_2026_year."""
    parsed, flags = normalize_payment_date(raw)
    assert parsed == expected_date
    assert flags == expected_flags


@pytest.mark.parametrize(
    ("raw", "expected_cnpj", "expected_flags"),
    [
        ("12.345.678/0001-9O", "12345678000190", []),
        ("99.3o0.336/0001-00", "99300336000100", []),
        ("99.300.097/ 0001-00", "99300097000100", []),
        ("99300615000100", "99300615000100", []),
        ("1234567800019", "1234567800019", ["invalid_cnpj"]),
        ("99.300.336/0001-0", "9930033600010", ["invalid_cnpj"]),
        ("Empresa Sem CNPJ Ltda", None, ["invalid_cnpj"]),
        ("", None, ["invalid_cnpj"]),
        (None, None, ["invalid_cnpj"]),
    ],
)
def test_normalizer_cnpj(
    raw: str | None,
    expected_cnpj: str | None,
    expected_flags: list[str],
) -> None:
    """Valida substituição de O por 0, limpeza e validação de 14 dígitos do CNPJ."""
    cnpj, flags = normalize_cnpj(raw)
    assert cnpj == expected_cnpj
    assert flags == expected_flags


@pytest.mark.parametrize(
    ("raw", "cnpj", "expected_cc", "expected_flags"),
    [
        ("CC-JUR-01", "99301262000100", "CC-JUR-01", []),
        ("cc-mkt-2", "99300648000100", "CC-MKT-02", []),
        ("CCFAC04", "99300806000100", "CC-FAC-04", []),
        ("CCRH04", "99300474000100", "CC-RH-04", []),
        ("RH-5", "99300337000100", "CC-RH-05", []),
        ("MKT-02", "99300525000100", "CC-MKT-02", []),
        ("CC-FAC-90", "99300270000100", "CC-FAC-90", ["unknown_cost_center"]),
        ("", "99300097000100", "CC-MKT-01", ["cost_center_inferred"]),
        (None, "99300097000100", "CC-MKT-01", ["cost_center_inferred"]),
        ("", "00000000000000", None, ["missing_cost_center"]),
        ("", "9930009700010", None, ["missing_cost_center"]),
        (None, None, None, ["missing_cost_center"]),
    ],
)
def test_normalizer_cost_center(
    raw: str | None,
    cnpj: str | None,
    expected_cc: str | None,
    expected_flags: list[str],
) -> None:
    """Valida formatação de centro de custo, inferência via lookup e flag de cadastro."""
    valid_set = {
        "CC-JUR-01",
        "CC-MKT-01",
        "CC-MKT-02",
        "CC-FAC-04",
        "CC-RH-04",
        "CC-RH-05",
    }
    lookup = {"99300097000100": "CC-MKT-01"}
    cc, flags = normalize_cost_center(
        raw,
        cnpj=cnpj,
        supplier_cc_lookup=lookup,
        valid_cost_centers=valid_set,
    )
    assert cc == expected_cc
    assert flags == expected_flags


@pytest.mark.parametrize(
    ("raw", "is_boleto", "expected"),
    [
        ("00012345-6", False, "****3456"),
        ("341/0656/91215-0", False, "****2150"),
        ("****2150", False, "****2150"),
        (
            "BOL:82475773039729191538991657720581866905992111214",
            False,
            "[BOLETO OMITIDO]",
        ),
        (
            "92295380832658631834329404454948176036056715174",
            False,
            "[BOLETO OMITIDO]",
        ),
        ("12345", True, "[BOLETO OMITIDO]"),
        ("[BOLETO OMITIDO]", False, "[BOLETO OMITIDO]"),
        ("", False, None),
        (None, False, None),
    ],
)
def test_normalizer_masked_account(
    raw: str | None,
    is_boleto: bool,
    expected: str | None,
) -> None:
    """Valida mascaramento LGPD de contas bancárias e omissão de boletos."""
    assert normalize_masked_account(raw, is_boleto=is_boleto) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", 1),
        ("2", 2),
        (2, 2),
        ("1ª via", 1),
        ("2ª via", 2),
        ("", 1),
        (None, 1),
    ],
)
def test_normalizer_version(raw: str | int | None, expected: int) -> None:
    """Valida extração numérica da versão/via do comprovante."""
    assert normalize_version(raw) == expected


def test_normalizer_beneficiary_and_dto_config() -> None:
    """Valida limpeza de razão social, configurações Dynaconf e DTO PaymentReceipt."""
    assert (
        normalize_beneficiary_name("  Pinheiro  & Moura Comércio Ltda ")
        == "Pinheiro & Moura Comércio Ltda"
    )
    assert normalize_beneficiary_name("   ") is None
    assert settings.raw_dir == "data/raw"
    assert settings.db_path == "data/processed/comprovantes.db"

    receipt = PaymentReceipt(
        protocol="PAG-2026-000001",
        payment_date=date(2026, 3, 15),
        amount=Decimal("1234.56"),
        cnpj="12345678000190",
        beneficiary_name="Fornecedor Exemplo Ltda",
        cost_center="CC-MKT-01",
        version=1,
        masked_account="****3456",
        source_file="lote_01.xml",
        quality_flags=[],
    )
    assert receipt.payment_date == "2026-03-15"
    assert receipt.amount_cents == 123456
