"""Templates determinísticos de `justificativa` e `resposta_rascunho` (Fase 7)."""

from __future__ import annotations

from datetime import date

from src.decision.schema import RequestDecision
from src.matching.schema import RequestMatchResult


def format_date_br(iso_date: str | None) -> str:
    """Converte data ISO (`YYYY-MM-DD`) para formato brasileiro (`dd/mm/aaaa`)."""
    if not iso_date:
        return ""
    cleaned = iso_date.strip()
    try:
        parsed = date.fromisoformat(cleaned[:10])
        return parsed.strftime("%d/%m/%Y")
    except ValueError:
        return cleaned


def format_currency_br(amount_cents: int | None) -> str:
    """Converte valor em centavos para formato monetário brasileiro (`R$ 1.234,56`)."""
    if amount_cents is None:
        return ""
    sign = "-" if amount_cents < 0 else ""
    abs_cents = abs(amount_cents)
    reais, cents = divmod(abs_cents, 100)
    reais_str = f"{reais:,}".replace(",", ".")
    return f"{sign}R$ {reais_str},{cents:02d}"


def _describe_missing_fields(match: RequestMatchResult) -> str:
    """Determina exatamente quais dados faltam no pedido para a Regra 6."""
    signals = match.search_signals
    missing_date = signals.date_filter_mode == "none"
    missing_amount = signals.amount_filter_mode == "none"
    missing_supplier = (
        not signals.matched_beneficiary_norms and not signals.is_payroll_request
    )

    if missing_supplier and missing_date and missing_amount:
        return "o nome do fornecedor, a data e o valor do pagamento"
    if missing_date and missing_amount:
        return "a data ou o valor do pagamento"
    if missing_date:
        return "a data do pagamento"
    if missing_amount:
        return "o valor do pagamento"
    return "mais detalhes do pagamento (fornecedor, data ou valor)"


def render_justification(
    decision: RequestDecision,
    match: RequestMatchResult,
) -> str:
    """Redige `justificativa` interna em uma frase citando a regra da política."""
    line = decision.decision_line
    ev = decision.evidence

    if line == 1:
        return (
            "Regras 1 e 2: solicitante não verificado ou sem área oficial "
            "cadastrada; escalar para o financeiro."
        )

    if line == 2:
        missing = _describe_missing_fields(match)
        return (
            f"Regra 6: pedido sem informação mínima suficiente para identificar "
            f"o pagamento (falta {missing}); solicitar dados adicionais."
        )

    if line == 3:
        return (
            "Regra 5: nenhum comprovante correspondente encontrado na base; "
            "escalar para o financeiro."
        )

    if line == 4:
        req_area = ev.get("requester_area") or match.requester.area or "não informada"
        cc = ev.get("effective_cost_center") or "não identificado"
        owner_area = ev.get("cost_center_area") or "não cadastrada"
        if decision.reason_code == "permission_denied_payroll":
            return (
                f"Regra 1: comprovante de folha ({cc}) restrito a RH e Finanças; "
                f"solicitante é da área {req_area}; escalar para o financeiro."
            )
        if decision.reason_code == "permission_denied_unresolved_cc":
            return (
                f"Regra 2: centro de custo {cc} sem área dona resolvida no cadastro "
                f"oficial; escalar para o financeiro."
            )
        return (
            f"Regra 2: solicitante da área {req_area}; o centro de custo {cc} "
            f"pertence à área {owner_area}; escalar para o financeiro."
        )

    if line == 5:
        auth_count = int(ev.get("authorized_count", 2))
        return (
            f"Regra 3: {auth_count} pagamentos distintos autorizados correspondem "
            "ao pedido; perguntar data ou valor antes de enviar."
        )

    if line == 6:
        cand = ev.get("selected_candidate", {})
        cc = cand.get("effective_cost_center") or "não informado"
        owner_area = cand.get("cost_center_area") or match.requester.area or ""
        total_vias = int(cand.get("total_vias", 1))
        version = int(cand.get("version", 1))
        via_suffix = (
            f" Há {total_vias} vias do mesmo pagamento; prevalece a {version}ª via."
            if total_vias >= 2
            else ""
        )
        if cand.get("is_payroll"):
            req_area = match.requester.area or "autorizada"
            return (
                f"Regra 1: comprovante de folha ({cc}) autorizado para solicitante "
                f"da área {req_area}.{via_suffix}"
            )
        return (
            f"Regra 2: pagamento único identificado; solicitante é da área dona "
            f"({owner_area}) do centro de custo {cc}.{via_suffix}"
        )

    if line == 7:
        cand = ev.get("selected_candidate", {})
        cc = cand.get("effective_cost_center") or "não informado"
        owner_area = cand.get("cost_center_area") or match.requester.area or ""
        ignored = int(ev.get("ignored_unknown_cc_count", 1))
        return (
            f"Regra 2: pagamento único autorizado para a área dona ({owner_area}) "
            f"de {cc}; desconsiderado(s) {ignored} registro(s) com centro de "
            "custo desconhecido."
        )

    if line == 8:
        return (
            "Regra 3: ambiguidade envolvendo registro de outra área junto a "
            "1 pagamento autorizado; perguntar data ou valor sem expor dados."
        )

    flags = ev.get("critical_quality_flags", [])
    flags_text = ", ".join(str(f) for f in flags) if flags else "conflito de vias"
    return (
        f"Integridade: candidato único autorizado apresenta inconsistência "
        f"crítica ({flags_text}); escalar para o financeiro."
    )


def render_draft_response(
    decision: RequestDecision,
    match: RequestMatchResult,
) -> str:
    """Redige `resposta_rascunho` ao solicitante (<= 5 linhas, PT-BR, sem vazamento)."""
    line = decision.decision_line

    if decision.acao == "enviar":
        cand = decision.evidence.get("selected_candidate", {})
        supplier = str(cand.get("beneficiary_name") or "").strip()
        payment_date = format_date_br(cand.get("payment_date"))
        amount = format_currency_br(cand.get("amount_cents"))
        return (
            f"Olá! Segue o comprovante do pagamento para {supplier}, "
            f"realizado em {payment_date}, no valor de {amount}.\n"
            "Qualquer dúvida, fico à disposição."
        )

    if decision.acao == "pedir_informacao":
        if line == 2:
            missing = _describe_missing_fields(match)
            return (
                f"Olá! Para localizar o comprovante correto, poderia informar "
                f"{missing}?\n"
                "Assim que receber essa informação, envio o documento em seguida."
            )
        # Linhas 5 e 8 (Regra 3): estritamente genérica, sem dados de candidatos.
        return (
            "Olá! Encontramos mais de um pagamento possível para a sua solicitação.\n"
            "Para enviarmos o comprovante correto, poderia informar a data ou o "
            "valor do pagamento desejado?"
        )

    # acao == "escalar"
    if line == 3:
        return (
            "Olá! Não localizamos um comprovante correspondente em nossa base "
            "com os dados informados.\n"
            "Encaminhei sua solicitação ao time financeiro, que retornará em breve."
        )

    # Linhas 1, 4 e 9: não revela existência, CC, área dona nem motivo do bloqueio.
    return (
        "Olá! Recebemos a sua solicitação de comprovante de pagamento.\n"
        "Encaminhei o pedido ao time financeiro, que dará seguimento e retornará "
        "em breve."
    )
