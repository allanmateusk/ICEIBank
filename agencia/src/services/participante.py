"""Participação local no 2PC. O snapshot inclui voto, reserva e decisão."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictInt

from .. import banco, config, estado
from ..esquemas import ValorIn
from ..seguranca import requer_segredo_interno
from .falhas import falhar
from . import versao_conta

router = APIRouter(prefix="/2pc", dependencies=[Depends(requer_segredo_interno)])
Componente = Annotated[StrictInt, Field(ge=0)]


class Mensagem(BaseModel):
    txId: str = Field(min_length=1, max_length=128)
    vetorEnvio: list[Componente] | None = Field(default=None, min_length=config.NUMERO_AGENCIAS,
                                               max_length=config.NUMERO_AGENCIAS)


class Operacao(ValorIn):
    tipo: Literal["DEBITO", "CREDITO"]
    idConta: StrictInt = Field(ge=0)


class Preparar(Mensagem):
    coordenador: StrictInt = Field(ge=0, lt=config.NUMERO_AGENCIAS)
    operacao: Operacao


class Decidir(Mensagem):
    decisao: Literal["COMMIT", "ABORT"]


def receber(mensagem: Mensagem):
    if not banco.estado_duravel():
        raise HTTPException(503, "Participante sem armazenamento duravel.")
    if mensagem.vetorEnvio is not None:
        estado.relogio.ao_receber(mensagem.vetorEnvio)


@router.post("/preparar")
def preparar(pedido: Preparar):
    op = pedido.operacao
    with estado.transacao():
        receber(pedido)
        tx = estado.participacoes.setdefault(pedido.txId, {
            "coordenador": pedido.coordenador, "decisao": None, "operacoes": {},
        })
        anterior = tx["operacoes"].get(op.tipo)
        if tx["coordenador"] not in (None, pedido.coordenador) or (
            anterior and anterior["operacao"] != op.model_dump()
        ):
            raise HTTPException(409, "Identificador reutilizado com outro pedido.")
        if tx["decisao"] == "ABORT":
            return {"voto": "NAO", "motivo": "Transacao abortada.", "vetorEnvio": estado.relogio.ao_enviar()}
        if anterior:
            return {**anterior["resposta"], "vetorEnvio": estado.relogio.ao_enviar()}
        if tx["decisao"]:
            raise HTTPException(409, "Transacao encerrada.")

        conta = estado.contas.get(op.idConta)
        motivo = None
        if conta is None:
            motivo = "Conta nao encontrada nesta agencia."
        elif op.tipo == "DEBITO" and versao_conta.disponivel(conta) < op.valor:
            motivo = "Saldo disponivel insuficiente."

        resposta = {"voto": "NAO", "motivo": motivo} if motivo else {"voto": "SIM"}
        tx["operacoes"][op.tipo] = {
            "operacao": op.model_dump(), "resposta": resposta,
            "estado": "ABORTADO" if motivo else "PREPARADO",
        }
        estado.registro.registrar("2PC_VOTO_" + resposta["voto"], estado.relogio.evento_local(),
                                  {"txId": pedido.txId, **op.model_dump(), **resposta})
        if not motivo and op.tipo == "DEBITO":
            conta["reservado"] = round(conta.get("reservado", 0) + op.valor, 2)
            versao_conta.atualizar(op.idConta)
        voto = {**resposta, "vetorEnvio": estado.relogio.ao_enviar()}
    if not motivo:
        falhar("participante-apos-votar", pedido.txId)
    return voto


@router.post("/decidir")
def decidir(pedido: Decidir):
    with estado.transacao():
        receber(pedido)
        tx = estado.participacoes.get(pedido.txId)
        if tx is None:
            if pedido.decisao == "COMMIT":
                raise HTTPException(409, "COMMIT sem preparo.")
            # ABORT pode ultrapassar um pedido de preparo atrasado.
            tx = {"coordenador": None, "decisao": None, "operacoes": {}}
            estado.participacoes[pedido.txId] = tx
        if tx["decisao"] and tx["decisao"] != pedido.decisao:
            raise HTTPException(409, "Decisao conflitante.")
        operacoes = tx["operacoes"].values()
        if pedido.decisao == "COMMIT" and any(p["resposta"]["voto"] == "NAO" for p in operacoes):
            raise HTTPException(409, "COMMIT apos voto NAO.")

        if any(p["estado"] == "PREPARADO" for p in operacoes):
            falhar("participante-antes-de-aplicar", pedido.txId)
        for p in operacoes:
            if p["estado"] != "PREPARADO":
                continue
            op = p["operacao"]
            conta = estado.contas[op["idConta"]]
            debito = op["tipo"] == "DEBITO"
            if debito:
                conta["reservado"] = round(conta["reservado"] - op["valor"], 2)
            if pedido.decisao == "COMMIT":
                delta = -op["valor"] if debito else op["valor"]
                conta["saldo"] = round(conta["saldo"] + delta, 2)
            p["estado"] = "COMMITADO" if pedido.decisao == "COMMIT" else "ABORTADO"
            estado.registro.registrar(f"2PC_{pedido.decisao}_APLICADO", estado.relogio.evento_local(),
                                      {"txId": pedido.txId, **op})
            if debito or pedido.decisao == "COMMIT":
                versao_conta.atualizar(op["idConta"])
        tx["decisao"] = pedido.decisao
        return {"ok": True, "vetorEnvio": estado.relogio.ao_enviar()}
