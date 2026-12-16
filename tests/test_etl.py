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

    assert len(res.receipts) == 5
    assert res.discarded_by_reason == {
        "empty": 1,
        "total_row": 1,
        "no_protocol": 1,
        "malformed_row": 1,
    }
    assert res.read_count == 9
    assert "encoding_latin1" in res.receipts[0].quality_flags
    assert res.receipts[0].masked_account == "****7890"
    assert res.receipts[1].version == 2
    assert res.receipts[2].masked_account == "[BOLETO OMITIDO]"
    assert res.receipts[3].beneficiary_name == "Empresa D"
    assert res.receipts[4].cnpj == "99300005000100"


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
        "\n".join([fw_row, fw_row[:75], "99999999TOTAL 000000001"]),
        encoding="utf-8",
    )
    fw_res = TxtParserStrategy().parse(fw_file)
    assert len(fw_res.receipts) == 1
    assert fw_res.receipts[0].protocol == "PAG-2026-041372"
    assert fw_res.receipts[0].amount == Decimal("4061.02")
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
  <Registro protocolo="PAG-2026-000103" data="11/05"""
    xml_file = tmp_path / "lote_misto_truncado.xml"
    xml_file.write_text(xml_content, encoding="utf-8")

    res = XmlParserStrategy().parse(xml_file)
    assert len(res.receipts) == 2
    assert res.file_errors == []
    assert res.discarded_by_reason["malformed_row"] == 2
    assert res.read_count == 4
    assert res.receipts[0].beneficiary_name == "Silva & Araújo Ltda"
    assert res.receipts[0].version == 2
    assert res.receipts[0].masked_account == "****2265"
    assert res.receipts[1].cost_center == "CC-FAC-06"
    assert res.receipts[1].masked_account == "****3219"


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
    assert len(res.receipts) == 2
    assert res.discarded_by_reason == {
        "empty": 1,
        "total_row": 1,
        "no_protocol": 1,
        "malformed_row": 0,
    }
    assert res.read_count == 5
    assert res.receipts[0].amount == Decimal("9067.36")
    assert res.receipts[0].payment_date == date(2026, 3, 19)
    assert res.receipts[0].cost_center == "CC-MKT-01"
    assert res.receipts[0].quality_flags == ["cost_center_inferred"]
    assert res.receipts[0].masked_account == "****5378"
    assert res.receipts[1].version == 2
    assert res.receipts[1].masked_account == "[BOLETO OMITIDO]"
    assert res.receipts[1].quality_flags == ["unknown_cost_center"]
