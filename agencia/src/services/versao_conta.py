"""Versão causal por conta, separada dos demais eventos da agência.

Todas as funções devem ser chamadas com estado.lock adquirido.
"""
from fastapi import HTTPException
from .. import estado
from .relogio_vetorial import comparar_vetores


def atualizar(id_conta: int) -> None:
    with estado.relogio._lock:
        estado.versoes_contas[id_conta] = estado.relogio.vetor.copy()


def disponivel(conta: dict) -> float:
    return round(conta["saldo"] - conta.get("reservado", 0), 2)


def exigir_disponivel(conta: dict, valor: float) -> None:
    if disponivel(conta) < valor:
        if conta.get("reservado", 0):
            raise HTTPException(422, "Saldo disponivel insuficiente devido a reserva.")
        raise HTTPException(400, "Saldo insuficiente.")


def snapshot(conta: dict) -> dict:
    with estado.relogio._lock:
        vetor_atual = estado.relogio.vetor.copy()
    return {**conta, "reservado": conta.get("reservado", 0), "disponivel": disponivel(conta),
            "vetorVersao": estado.versoes_contas.get(conta["id"], [0, 0, 0]).copy(),
            "vetorAtual": vetor_atual, "sessaoServidor": estado.registro.sessao}


def validar(conta: dict, vetor_base: list[int], sessao: str) -> None:
    atual = snapshot(conta)
    relacao = comparar_vetores(vetor_base, atual["vetorVersao"])
    if sessao != estado.registro.sessao or relacao != "IGUAIS":
        codigo = "SESSAO_ALTERADA" if sessao != estado.registro.sessao else "VERSAO_CONFLITANTE"
        raise HTTPException(409, {"codigo": codigo, "mensagem": "Atualize a conta antes de sincronizar.",
                                  "relacao": relacao, "conta": atual})
