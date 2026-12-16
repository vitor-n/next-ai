"""Testes unitários parametrizados dos normalizadores e DTO de comprovantes."""

from datetime import date
from decimal import Decimal
from pathlib import Path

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
        ("2026-07-14 00:00:00", "2026-07-14", []),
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
    """Valida formatação de centro de custo, inferência lookup e flag de cadastro."""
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
    assert settings.db_path == "data/processed/olx.db"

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
    assert receipt.payment_date == date(2026, 3, 15)
    assert receipt.amount_cents == 123456


def test_txt_parser_semicolon_recovery_and_latin1(tmp_path: Path) -> None:
    """Valida layout ';', cp1252, cabeçalho repetido, ';' ausente e descartes."""
    from src.etl.adapters import CostCenterCatalog
    from src.etl.parsers import TxtParserStrategy

    lines = [
        "protocolo;data;valor;favorecido;cnpj;centro_custo;forma;conta_destino;via",
        (
            "PAG-2026-000001;08-jun-2026;R$ 1.234,56;Ação S.A.;"
            "99.300.001/0001-00;CC-MKT-01;TED;341/1234/56789-0;1"
        ),
        "",
        "protocolo;data;valor;favorecido;cnpj;centro_custo;forma;conta_destino;via",
        (
            "PAG-2026-0000022026-06-09;R$ 100,00;Empresa B;"
            "99.300.002/0001-00;CC-MKT-01;PIX;341/1234/11112-3;2"
        ),
        (
            "PAG-2026-000003;10-jun-2026R$ 250,50;Empresa C;99.300.003/0001-00;"
            "CC-MKT-01;Bol.;BOL:12345678901234567890123456789012345678901234567;1"
        ),
        (
            "PAG-2026-000004;11-jun-2026;R$ 300,00Empresa D;"
            "99.300.004/0001-00;CC-MKT-01;PIX;341/1234/99998-7;1"
        ),
        (
            "PAG-2026-000005;12-jun-2026;R$ 400,00;Empresa E99.300.005/0001-00;"
            "CC-MKT-01;PIX;341/1234/99998-7;1"
        ),
        (
            ";12-jun-2026;R$ 10,00;Sem Protocolo;"
            "99.300.005/0001-00;CC-MKT-01;PIX;341/1234/99998-7;1"
        ),
        "LINHA;QUEBRADA;IRRECUPERAVEL",
        "TOTAL;5;2285.06",
    ]
    txt_file = tmp_path / "cnab_sintetico.txt"
    txt_file.write_bytes("\n".join(lines).encode("cp1252"))

    catalog = CostCenterCatalog(valid_cost_centers=frozenset({"CC-MKT-01"}))
    res = TxtParserStrategy().parse(txt_file, catalog=catalog)

    assert len(res.receipts) == 6
    assert res.discarded_by_reason == {
        "empty": 1,
        "total_row": 1,
        "no_protocol": 0,
        "malformed_row": 1,
    }
    assert res.read_count == 9
    assert "encoding_latin1" in res.receipts[0].quality_flags
    assert res.receipts[0].masked_account == "****7890"
    assert res.receipts[1].version == 2
    assert res.receipts[2].masked_account == "[BOLETO OMITIDO]"
    assert res.receipts[3].beneficiary_name == "Empresa D"
    assert res.receipts[4].cnpj == "99300005000100"
    assert res.receipts[5].protocol is None
    assert res.receipts[5].beneficiary_name == "Sem Protocolo"
    assert "missing_protocol" in res.receipts[5].quality_flags


def test_txt_parser_pipe_and_fixed_width(tmp_path: Path) -> None:
    """Valida layout '|' (com '||' pós-data) e layout largura fixa (103 chars)."""
    from src.etl.parsers import TxtParserStrategy

    pipe_file = tmp_path / "pipe.txt"
    pipe_file.write_text(
        "\n".join(
            [
                (
                    "20-out-2026|Fornecedor Um|99.301.262/0001-00|1.934,35|"
                    "PIX|CC-JUR-01|PAG-2026-000010|1|341/0656/91215-0"
                ),
                (
                    "20-out-2026||Fornecedor Dois||500,00|PIX|CC-JUR-01|"
                    "PAG-2026-000011|1|341/0656/91215-0"
                ),
                "TOTAL|2|2434.35",
            ]
        ),
        encoding="utf-8",
    )
    pipe_res = TxtParserStrategy().parse(pipe_file)
    assert len(pipe_res.receipts) == 2
    assert pipe_res.discarded_by_reason["total_row"] == 1
    assert pipe_res.receipts[1].beneficiary_name == "Fornecedor Dois"
    assert pipe_res.receipts[1].cnpj is None
    assert "invalid_cnpj" in pipe_res.receipts[1].quality_flags

    fw_row = (
        "20260326"
        "0000000406102"
        "99300615000100"
        f"{'PLANALTO SERVICOS ME':<40}"
        f"{'CC-FIN-06':<10}"
        "PAG2026041372 "
        "TED"
        "1"
    )
    assert len(fw_row) == 103
    fw_file = tmp_path / "fw.txt"
    fw_file.write_text(
        "\n".join([fw_row, fw_row[:75], fw_row[:20], "99999999TOTAL 000000001"]),
        encoding="utf-8",
    )
    fw_res = TxtParserStrategy().parse(fw_file)
    assert len(fw_res.receipts) == 2
    assert fw_res.receipts[0].protocol == "PAG-2026-041372"
    assert fw_res.receipts[0].amount == Decimal("4061.02")
    assert fw_res.receipts[1].protocol is None
    assert fw_res.receipts[1].amount == Decimal("4061.02")
    assert fw_res.receipts[1].cnpj == "99300615000100"
    assert "truncated_fixed_width" in fw_res.receipts[1].quality_flags
    assert "missing_protocol" in fw_res.receipts[1].quality_flags
    assert fw_res.discarded_by_reason["malformed_row"] == 1
    assert fw_res.discarded_by_reason["total_row"] == 1


def test_xml_parser_v1_v2_sanitization_and_block_fallback(tmp_path: Path) -> None:
    """Valida layouts XML v1/v2, '&' solto, '<CC>' aberto e fallback por bloco."""
    from src.etl.parsers import XmlParserStrategy

    xml_content = """<?xml version="1.0" encoding="UTF-8"?>
<Lote ref="99">
  <pagamento>
    <protocolo>PAG-2026-000100</protocolo>
    <dataPagamento>29-set-2026</dataPagamento>
    <valor moeda="BRL">R$ 2.730,65</valor>
    <tipo>TED</tipo>
    <favorecido>
      <nome>Silva & Araújo Ltda</nome>
      <cnpj>99.300.165/0001-00</cnpj>
    </favorecido>
    <contaDestino banco="077" agencia="5189" conta="52226-5"/>
    <centroCusto>CC-PRD-02</centroCusto>
    <segundaVia emitidoEm="2026-10-01"/>
  </pagamento>
  <Registro protocolo="PAG-2026-000101" data="04/06/26" vlr="1692.01" forma="Boleto">
    <Fav cnpj="99.300.983/0001-00">Araucária Consultoria</Fav>
    <CC>CC-FAC-06<Conta b="341" a="1234" c="54321-9"/>
  </Registro>
  <Registro protocolo="PAG-2026-000102" data="04/06/26" vlr="500,00" forma="PIX">
    <Fav cnpj="99.300.983/0001-00">Tag Fav Sem Fechar<CC>CC-FAC-06</CC>
    <CodBarras>92295380832658631834329404454948176036056715174</CodBarras>
  </Registro>
  <Registro protocolo="PAG-2026-000103" data="11/05
  <Registro protocolo="PAG-"""
    xml_file = tmp_path / "lote_misto_truncado.xml"
    xml_file.write_text(xml_content, encoding="utf-8")

    res = XmlParserStrategy().parse(xml_file)
    assert len(res.receipts) == 4
    assert res.file_errors == []
    assert res.discarded_by_reason["malformed_row"] == 1
    assert res.read_count == 5
    assert res.receipts[0].beneficiary_name == "Silva & Araújo Ltda"
    assert res.receipts[0].version == 2
    assert res.receipts[0].masked_account == "****2265"
    assert res.receipts[1].cost_center == "CC-FAC-06"
    assert res.receipts[1].masked_account == "****3219"
    assert res.receipts[2].protocol == "PAG-2026-000102"
    assert "truncated_xml_block" in res.receipts[2].quality_flags
    assert res.receipts[3].protocol == "PAG-2026-000103"
    assert "truncated_xml_block" in res.receipts[3].quality_flags


def _write_minimal_xlsx(
    path: Path,
    sheets: dict[str, list[list[str | int | float | None]]],
) -> None:
    """Gera arquivo .xlsx sintético mínimo usando apenas stdlib para os testes."""
    import zipfile
    from xml.sax.saxutils import escape, quoteattr

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            f'spreadsheetml.sheet.main+xml"/>{overrides}</Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/'
            'package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        )
        wb_sheets = "".join(
            f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="rId{i}"/>'
            for i, name in enumerate(sheets, 1)
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/'
            'spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets></workbook>",
        )
        wb_rels = "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/'
            f'package/2006/relationships">{wb_rels}</Relationships>',
        )
        for i, rows in enumerate(sheets.values(), 1):
            row_xml: list[str] = []
            for r_idx, row in enumerate(rows, 1):
                cells: list[str] = []
                for c_idx, val in enumerate(row):
                    if val is None:
                        continue
                    col_letter = chr(65 + c_idx)
                    if isinstance(val, int | float):
                        cells.append(f'<c r="{col_letter}{r_idx}"><v>{val}</v></c>')
                    else:
                        escaped = escape(str(val))
                        cells.append(
                            f'<c r="{col_letter}{r_idx}" t="inlineStr">'
                            f"<is><t>{escaped}</t></is></c>"
                        )
                row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
            zf.writestr(
                f"xl/worksheets/sheet{i}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_xml)}</sheetData></worksheet>",
            )


def test_excel_parser_multisheet_apostrophes_aux_and_factory(tmp_path: Path) -> None:
    """Valida leitura multi-abas com apóstrofos, pulo de 'aux', lookup e Factory."""
    from src.etl.adapters import load_cost_center_catalog
    from src.etl.parsers import (
        ExcelParserStrategy,
        TxtParserStrategy,
        XmlParserStrategy,
        get_parser,
    )

    cc_file = tmp_path / "centros_sintetico.xlsx"
    _write_minimal_xlsx(
        cc_file,
        {
            "centros_de_custo": [
                ["codigo", "descricao", "area_dona", "restrito"],
                ["CC-MKT-01", "Marketing", "Marketing", "não"],
                ["CC-TEC-02", "Tech", "Tech", "não"],
            ],
            "fornecedores": [
                ["razao_social", "cnpj", "centro_custo_padrao"],
                ["Fornecedor Inferido Ltda", "99.300.097/0001-00", "CC-MKT-01"],
            ],
        },
    )
    catalog = load_cost_center_catalog(cc_file)
    assert catalog.valid_cost_centers == frozenset({"CC-MKT-01", "CC-TEC-02"})
    assert catalog.supplier_cc_lookup["99300097000100"] == "CC-MKT-01"

    xlsx_file = tmp_path / "relatorio_sintetico.xlsx"
    _write_minimal_xlsx(
        xlsx_file,
        {
            "Jul-26'": [
                ["Relatório de pagamentos - julho/2026"],
                ["Gerado pela Tesouraria"],
                [
                    "via",
                    "tipo",
                    "data_pgto",
                    "vlr",
                    "protocolo",
                    "cc",
                    "cnpj",
                    "destino",
                    "razao_social",
                ],
                [
                    "1ª via",
                    "PIX",
                    46100,
                    "9067.360000000001",
                    "PAG-2026-000201",
                    None,
                    "99.300.097/0001-00",
                    "237/0875/71537-8",
                    "Fornecedor Inferido Ltda",
                ],
                [],
                [
                    "1ª via",
                    "TED",
                    46100,
                    "500.00",
                    None,
                    "CC-TEC-02",
                    "99.300.097/0001-00",
                    "237/0875/71537-8",
                    "Sem Protocolo",
                ],
                ["TOTAL", None, "9567.36"],
            ],
            "Fev-26''": [
                [
                    "ID",
                    "Dt. Pagamento",
                    "Valor (R$)",
                    "Fornecedor",
                    "CNPJ/CPF",
                    "C. Custo",
                    "Meio de pagamento",
                    "Dados bancários",
                    "Emissão",
                ],
                [
                    "PAG-2026-000202",
                    "24/02/2026",
                    "R$ 1.500,00",
                    "Outro Fornecedor",
                    "99.301.000/0001-00",
                    "CC-FAC-90",
                    "Boleto",
                    "BOL:12345678901234567890123456789012345678901234567",
                    "2ª via",
                ],
            ],
            "AUX": [
                ["protocolo", "data", "valor", "favorecido", "cnpj"],
                [
                    "PAG-2026-999999",
                    "2026-01-01",
                    "100.00",
                    "Ignorar",
                    "99300097000100",
                ],
            ],
        },
    )

    parser = get_parser(xlsx_file)
    assert isinstance(parser, ExcelParserStrategy)
    assert isinstance(get_parser("a.txt"), TxtParserStrategy)
    assert isinstance(get_parser("b.xml"), XmlParserStrategy)
    with pytest.raises(ValueError, match="Unsupported"):
        get_parser("c.csv")

    res = parser.parse(xlsx_file, catalog=catalog)
    assert len(res.receipts) == 3
    assert res.discarded_by_reason == {
        "empty": 1,
        "total_row": 1,
        "no_protocol": 0,
        "malformed_row": 0,
    }
    assert res.read_count == 5
    assert res.receipts[0].amount == Decimal("9067.36")
    assert res.receipts[0].payment_date == date(2026, 3, 19)
    assert res.receipts[0].cost_center == "CC-MKT-01"
    assert res.receipts[0].quality_flags == ["cost_center_inferred"]
    assert res.receipts[0].masked_account == "****5378"
    assert res.receipts[1].protocol is None
    assert res.receipts[1].beneficiary_name == "Sem Protocolo"
    assert "missing_protocol" in res.receipts[1].quality_flags
    assert res.receipts[2].version == 2
    assert res.receipts[2].masked_account == "[BOLETO OMITIDO]"
    assert res.receipts[2].quality_flags == ["unknown_cost_center"]


def test_pipeline_integration_dedup_idempotency_sqlite_and_cli(
    tmp_path: Path,
) -> None:
    """Valida deduplicação, idempotência 2x, SQLite, amostras LGPD e CLI main."""
    import json
    import re
    import sqlite3

    from src.etl.pipeline import run_etl_pipeline
    from src.main import main

    raw_dir = tmp_path / "raw"
    comp_dir = raw_dir / "comprovantes"
    (comp_dir / "txt").mkdir(parents=True)
    (comp_dir / "xml").mkdir(parents=True)
    (comp_dir / "excel").mkdir(parents=True)

    cc_path = raw_dir / "centros_de_custo.xlsx"
    _write_minimal_xlsx(
        cc_path,
        {
            "centros_de_custo": [
                ["codigo", "descricao", "area_dona", "restrito"],
                ["CC-MKT-01", "Marketing", "Marketing", "não"],
                ["CC-JUR-01", "Jurídico", "Jurídico", "não"],
            ],
            "fornecedores": [
                ["razao_social", "cnpj", "centro_custo_padrao"],
                ["Fornecedor Padrão Ltda", "99.300.097/0001-00", "CC-MKT-01"],
            ],
        },
    )

    # Arquivo TXT 'a_lote.txt':
    # - PAG-2026-000501 v1 (deve perder para v2 em z_lote.xml)
    # - PAG-2026-000502 v1 (empate v1 com z_lote.xml -> vence 'a_lote.txt' por ordem)
    # - 1 sem protocolo, 1 malformada, 1 vazia, 1 TOTAL
    (comp_dir / "txt" / "a_lote.txt").write_text(
        "\n".join(
            [
                "protocolo;data;valor;favorecido;cnpj;centro_custo;forma;conta_destino;via",
                (
                    "PAG-2026-000501;2026-06-10;R$ 100,00;Empresa Um;"
                    "99.300.001/0001-00;CC-JUR-01;PIX;341/1234/56789-0;1"
                ),
                (
                    "PAG-2026-000502;2026-06-10;R$ 200,00;Empresa Dois A;"
                    "99.300.002/0001-00;CC-JUR-01;PIX;341/1234/98765-4;1"
                ),
                (
                    ";2026-06-10;R$ 50,00;Sem Proto;"
                    "99.300.003/0001-00;CC-JUR-01;PIX;341/1234/99991-2;1"
                ),
                "LINHA;MALFORMADA;341/9999/88887-6",
                "",
                "TOTAL;2;300.00",
            ]
        ),
        encoding="utf-8",
    )

    # Arquivo XML 'z_lote.xml':
    # - PAG-2026-000501 v2 (vence sobre v1 de a_lote.txt)
    # - PAG-2026-000502 v1 (perde empate para a_lote.txt)
    # - 1 bloco truncado com código de barras longo (testa máscara LGPD no log)
    (comp_dir / "xml" / "z_lote.xml").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<Lote ref="1">
  <Registro protocolo="PAG-2026-000501" data="10/06/2026"
            vlr="100,00" forma="PIX" via="2">
    <Fav cnpj="99.300.001/0001-00">Empresa Um 2a Via</Fav>
    <CC>CC-JUR-01</CC>
    <Conta b="341" a="1234" c="56789-0"/>
  </Registro>
  <Registro protocolo="PAG-2026-000502" data="10/06/2026"
            vlr="200,00" forma="PIX" via="1">
    <Fav cnpj="99.300.002/0001-00">Empresa Dois Z</Fav>
    <CC>CC-JUR-01</CC>
    <Conta b="341" a="1234" c="98765-4"/>
  </Registro>
  <Registro protocolo="PAG-2026-000599" data="10/06/2026" vlr="99,00" forma="Boleto">
    <CodBarras>82475773039729191538991657720581866905992111214</CodBarras>""",
        encoding="utf-8",
    )

    # Arquivo Excel 'm_planilha.xlsx': PAG-2026-000503 v1 com CC inferido
    _write_minimal_xlsx(
        comp_dir / "excel" / "m_planilha.xlsx",
        {
            "Jun-26'": [
                [
                    "protocolo",
                    "data_pgto",
                    "vlr",
                    "razao_social",
                    "cnpj",
                    "cc",
                    "destino",
                    "via",
                ],
                [
                    "PAG-2026-000503",
                    46100,
                    "1234.56",
                    "Fornecedor Padrão Ltda",
                    "99.300.097/0001-00",
                    None,
                    "237/0875/71537-8",
                    "1ª via",
                ],
            ],
            "aux": [["ignorar"]],
        },
    )

    db_path = tmp_path / "processed" / "comprovantes.db"
    log_path = tmp_path / "docs" / "anomalias_log.json"

    report_first = run_etl_pipeline(
        raw_dir=raw_dir,
        db_path=db_path,
        cost_centers_path=cc_path,
        anomalies_log_path=log_path,
    )
    exit_code = main(
        [
            "--raw-dir",
            str(raw_dir),
            "--db-path",
            str(db_path),
            "--cost-centers-path",
            str(cc_path),
            "--anomalies-log-path",
            str(log_path),
        ]
    )
    assert exit_code == 0
    report_second = json.loads(log_path.read_text(encoding="utf-8"))
    assert report_first == report_second

    totals = report_second["totals"]
    assert totals == {
        "read": 10,
        "valid": 7,
        "written": 5,
        "discarded": 3,
        "deduplicated": 2,
    }
    assert (
        totals["read"]
        == totals["written"] + totals["discarded"] + totals["deduplicated"]
    )
    assert report_second["duplicates"]["by_resolution"] == {
        "higher_version_won": 1,
        "same_version_tie_first_won": 1,
    }
    assert "flags_by_reason" in report_second
    assert "flags_by_type" not in report_second
    assert "flags_by_format" not in report_second
    assert settings.log_sample_limit == 20
    assert report_second["written_flags_by_reason"]["missing_protocol"] == 1
    assert report_second["written_flags_by_reason"]["truncated_xml_block"] == 1
    assert len(report_second["samples"]["discarded"]["malformed_row"]) == 1

    # Garante que nenhuma conta ou boleto bruto (>4 dígitos) vazou no log JSON
    raw_log_text = log_path.read_text(encoding="utf-8")
    assert "56789" not in raw_log_text
    assert "98765" not in raw_log_text
    assert "99991" not in raw_log_text
    assert "88887" not in raw_log_text
    assert "8247577303" not in raw_log_text
    assert not re.search(r"\d{15,}", raw_log_text)

    with sqlite3.connect(db_path) as conn:
        total_db, non_null_protos, distinct_protos = conn.execute(
            "SELECT COUNT(*), COUNT(protocol), COUNT(DISTINCT protocol) FROM receipts"
        ).fetchone()
        assert total_db == 5
        assert non_null_protos == distinct_protos == 4

        types = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT typeof(amount_cents) FROM receipts"
            ).fetchall()
        ]
        assert types == ["integer"]

        rows_by_proto = {
            row[0]: row
            for row in conn.execute(
                "SELECT protocol, version, source_file, cost_center, masked_account "
                "FROM receipts WHERE protocol IS NOT NULL"
            ).fetchall()
        }
        assert rows_by_proto["PAG-2026-000501"][1:3] == (2, "z_lote.xml")
        assert rows_by_proto["PAG-2026-000502"][1:3] == (1, "a_lote.txt")
        assert rows_by_proto["PAG-2026-000503"][3:5] == ("CC-MKT-01", "****5378")
        assert rows_by_proto["PAG-2026-000599"][2] == "z_lote.xml"


def test_pipeline_empty_dir_and_parser_error_paths(tmp_path: Path) -> None:
    """Cobre diretório vazio e tratamento de file_errors nos parsers."""
    from src.etl.parsers import (
        ExcelParserStrategy,
        TxtParserStrategy,
        XmlParserStrategy,
    )
    from src.etl.pipeline import run_etl_pipeline

    empty_raw = tmp_path / "empty_raw"
    empty_raw.mkdir()
    db_path = tmp_path / "empty.db"
    log_path = tmp_path / "empty_log.json"

    report = run_etl_pipeline(
        raw_dir=empty_raw,
        db_path=db_path,
        cost_centers_path=tmp_path / "inexistente.xlsx",
        anomalies_log_path=log_path,
    )
    assert report["totals"] == {
        "read": 0,
        "valid": 0,
        "written": 0,
        "discarded": 0,
        "deduplicated": 0,
    }

    bad_txt = tmp_path / "bin.txt"
    bad_txt.write_bytes(b"\x00\x01\x02")
    assert len(TxtParserStrategy().parse(bad_txt).file_errors) == 1

    unknown_txt = tmp_path / "unknown.txt"
    unknown_txt.write_text("texto livre sem layout valido", encoding="utf-8")
    assert len(TxtParserStrategy().parse(unknown_txt).file_errors) == 1

    bad_xml = tmp_path / "bad.xml"
    bad_xml.write_text("<<<nao eh xml>>>", encoding="utf-8")
    assert len(XmlParserStrategy().parse(bad_xml).file_errors) == 1

    bad_xlsx = tmp_path / "bad.xlsx"
    bad_xlsx.write_bytes(b"not a zip file")
    assert len(ExcelParserStrategy().parse(bad_xlsx).file_errors) == 1


def test_deduplicate_prefers_more_complete_record_on_same_version() -> None:
    """No empate de mesma versão, vence o registro com mais campos preenchidos."""
    import polars as pl

    from src.etl.pipeline import _RECEIPT_SCHEMA, _deduplicate_frame

    df = pl.DataFrame(
        [
            {
                "protocol": "PAG-2026-000777",
                "payment_date": "2026-10-14",
                "amount_cents": 229090,
                "cnpj": "99300169000100",
                "beneficiary_name": "RAIZ CONSULTORIA S.A.",
                "cost_center": "CC-COM-04",
                "version": 1,
                "masked_account": None,
                "source_file": "CNAB_1410.txt",
                "quality_flags": "[]",
                "_format": "txt",
                "_row_order": 0,
            },
            {
                "protocol": "PAG-2026-000777",
                "payment_date": "2026-10-14",
                "amount_cents": 229090,
                "cnpj": "99300169000100",
                "beneficiary_name": "Raiz Consultoria S.A.",
                "cost_center": "CC-COM-04",
                "version": 1,
                "masked_account": "****6376",
                "source_file": "Pagamentos_out_24.xlsx",
                "quality_flags": "[]",
                "_format": "excel",
                "_row_order": 1,
            },
        ],
        schema=_RECEIPT_SCHEMA,
    )
    winners, dropped = _deduplicate_frame(df)
    assert winners.height == 1
    assert dropped.height == 1
    assert winners.item(0, "source_file") == "Pagamentos_out_24.xlsx"
    assert winners.item(0, "masked_account") == "****6376"


def test_unified_olx_db_tables_indexes_and_flags(tmp_path: Path) -> None:
    """Valida as 6 tabelas, índices, beneficiary_norm, is_train e divergência."""
    import sqlite3

    from src.etl.pipeline import run_etl_pipeline

    assert str(settings.db_path) == "data/processed/olx.db"

    raw_dir = tmp_path / "raw"
    (raw_dir / "comprovantes" / "txt").mkdir(parents=True)
    (raw_dir / "pedidos" / "emails").mkdir(parents=True)
    (raw_dir / "treino").mkdir(parents=True)

    cc_path = raw_dir / "centros_de_custo.xlsx"
    _write_minimal_xlsx(
        cc_path,
        {
            "centros_de_custo": [
                ["codigo", "descricao", "area_dona", "restrito"],
                ["CC-MKT-01", "Marketing de marca", "Marketing", "não"],
                ["CC-RH-02", "Folha de pagamento", "RH", "sim (RH e Finanças)"],
            ],
            "fornecedores": [
                ["razao_social", "cnpj", "centro_custo_padrao"],
                ["Agência Ação Ltda", "99.300.001/0001-00", "CC-MKT-01"],
            ],
            "solicitantes": [
                ["nome", "email", "area", "id_slack"],
                [
                    "Camila Rocha",
                    "camila.rocha@empresa-ficticia.example",
                    "Marketing",
                    "U001FICT01",
                ],
            ],
        },
    )
    (raw_dir / "comprovantes" / "txt" / "lote.txt").write_text(
        "protocolo;data;valor;favorecido;cnpj;centro_custo;forma;conta_destino;via\n"
        "PAG-2026-000100;2026-06-10;R$ 150,00;Agência Ação Ltda;"
        "99.300.001/0001-00;CC-MKT-01;PIX;341/1234/56789-0;1\n",
        encoding="utf-8",
    )
    (raw_dir / "pedidos" / "pedidos.csv").write_text(
        "id_pedido,data_hora,solicitante,email,area,texto\n"
        "PED-0001,2026-11-24 17:34,Camila Rocha,"
        "camila.rocha@empresa-ficticia.example,Finanças,Preciso do comprovante.\n"
        "PED-0002,2026-11-25 10:00,Camila Rocha,"
        "camila.rocha@empresa-ficticia.example,Marketing,Outro pedido.\n",
        encoding="utf-8",
    )
    (raw_dir / "treino" / "respostas_treino.csv").write_text(
        "id_pedido,acao,protocolo,arquivo,motivo\n"
        "PED-0001,enviar,PAG-2026-000100,lote.txt,Pagamento único identificado\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "processed" / "olx.db"
    log_path = tmp_path / "docs" / "anomalias_log.json"
    report = run_etl_pipeline(
        raw_dir=raw_dir,
        db_path=db_path,
        cost_centers_path=cc_path,
        anomalies_log_path=log_path,
    )
    assert report["tables"] == {
        "receipts": 1,
        "cost_centers": 2,
        "requesters": 1,
        "suppliers": 1,
        "requests": 2,
        "train_labels": 1,
    }

    with sqlite3.connect(db_path) as conn:
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert {
            "idx_receipts_protocol",
            "idx_receipts_payment_date",
            "idx_receipts_cnpj",
            "idx_receipts_cost_center",
            "idx_receipts_beneficiary_norm",
            "idx_suppliers_cnpj",
            "idx_requests_is_train",
            "idx_requests_official_area",
        }.issubset(indexes)

        norm_name = conn.execute(
            "SELECT beneficiary_norm FROM receipts WHERE protocol='PAG-2026-000100'"
        ).fetchone()[0]
        assert norm_name == "agencia acao ltda"

        requests_rows = conn.execute(
            "SELECT request_id, declared_area, official_area, "
            "is_area_divergent, is_train "
            "FROM requests ORDER BY request_id"
        ).fetchall()
        assert requests_rows == [
            ("PED-0001", "Finanças", "Marketing", 1, 1),
            ("PED-0002", "Marketing", "Marketing", 0, 0),
        ]

        ccs = conn.execute(
            "SELECT code, is_restricted, allowed_areas FROM cost_centers ORDER BY code"
        ).fetchall()
        assert ccs == [
            ("CC-MKT-01", 0, None),
            ("CC-RH-02", 1, '["RH", "Finanças"]'),
        ]
