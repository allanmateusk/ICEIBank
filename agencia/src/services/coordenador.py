"""Coordenadora 2PC. Nenhum lock do snapshot atravessa uma chamada HTTP."""
import asyncio
import copy
import os
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from .. import banco, config, estado
from ..esquemas import TransferenciaIn
from ..seguranca import requer_segredo_interno

router = APIRouter(prefix="/2pc", dependencies=[Depends(requer_segredo_interno)])


class Pedido(TransferenciaIn):
    txId: UUID


def evento(nome, tid, **dados):
    estado.registro.registrar(nome, estado.relogio.evento_local(), {"txId": tid, **dados})


def indisponivel(tid):
    return HTTPException(503, {"txId": tid, "transferenciaId": tid, "status": "PENDENTE",
                              "mensagem": "Resultado pendente. Consulte ou reenvie com a mesma chave."})


async def chamar(cliente, agencia, rota, corpo=None, timeout=2):
    url = config.url_agencia(agencia) + rota
    if corpo is None:
        resp = await cliente.get(url, timeout=timeout)
    else:
        resp = await cliente.post(url, json=corpo, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def novo_cliente():
    return httpx.AsyncClient(trust_env=False, headers={"x-token-interno": os.getenv("TOKEN_INTERNO", "")})


def resumo(tx):
    decisao = tx["decisao"]
    status = "PENDENTE"
    if decisao == "ABORT":
        status = "FALHOU"
    elif tx["estado"] == "CONCLUIDA":
        status = "CONFIRMADA"
    return {**tx["pedido"], "transferenciaId": tx["txId"], "txId": tx["txId"],
            "coordenador": estado.ID_AGENCIA, "estado": tx["estado"], "decisao": decisao,
            "resultado": decisao, "status": status, "motivos": tx["motivos"],
            "mensagem": "; ".join(tx["motivos"]) or status}


async def votar(cliente, tid, agencia, operacao):
    evento("2PC_PREPARAR_ENVIADO", tid, para=agencia, **operacao)
    try:
        voto = await chamar(cliente, agencia, "/2pc/preparar", {
            "txId": tid, "coordenador": estado.ID_AGENCIA, "operacao": operacao,
            "vetorEnvio": estado.relogio.ao_enviar()})
        estado.relogio.ao_receber(voto["vetorEnvio"])
        if voto["voto"] == "SIM":
            return None
        return voto.get("motivo", "Voto NAO")
    except (httpx.HTTPError, KeyError, ValueError):
        evento("2PC_VOTO_INDISPONIVEL", tid, agencia=agencia)
        return f"Voto indisponível na agência {agencia}."


def gravar_decisao(tid, decisao, motivos):
    tx = estado.coordenacoes[tid]
    tx.update(estado="DECIDIDA", decisao=decisao, motivos=motivos)
    evento("2PC_DECISAO_" + decisao, tid)


async def entregar(cliente, tid):
    with estado.lock:
        tx = estado.coordenacoes[tid]
        decisao = tx["decisao"]
        pendentes = list(tx["pendentes"])
    for agencia in pendentes:
        try:
            ack = await chamar(cliente, agencia, "/2pc/decidir", {
                "txId": tid, "decisao": decisao, "vetorEnvio": estado.relogio.ao_enviar()})
            if ack.get("ok") is not True:
                continue
            estado.relogio.ao_receber(ack["vetorEnvio"])
        except (httpx.HTTPError, KeyError, ValueError):
            continue
        with estado.transacao():
            tx = estado.coordenacoes[tid]
            if agencia in tx["pendentes"]:
                tx["pendentes"].remove(agencia)
                evento("2PC_DECISAO_CONFIRMADA", tid, agencia=agencia)
                if not tx["pendentes"]:
                    tx["estado"] = "CONCLUIDA"
                    evento("2PC_CONCLUIDA", tid, decisao=decisao)


@router.post("/coordenar")
async def coordenar(pedido: Pedido, request: Request):
    tid = str(pedido.txId)
    dados = pedido.model_dump(exclude={"txId"})
    if not banco.estado_duravel():
        raise indisponivel(tid)
    with estado.transacao():
        existente = estado.coordenacoes.get(tid)
        if existente:
            if existente["pedido"] != dados:
                raise HTTPException(409, "Chave reutilizada com outra transferência.")
            return resumo(existente)
        if request.app.state.bully.lider != estado.ID_AGENCIA:
            raise HTTPException(409, "Agência não é a líder.")
        operacoes = [(config.agencia_responsavel(conta), {"tipo": tipo, "idConta": conta, "valor": pedido.valor})
                     for tipo, conta in (("DEBITO", pedido.idOrigem), ("CREDITO", pedido.idDestino))]
        estado.coordenacoes[tid] = {"txId": tid, "pedido": dados, "estado": "PREPARANDO",
            "decisao": None, "pendentes": sorted({a for a, _ in operacoes}), "motivos": []}
        evento("2PC_INICIO", tid)
    cliente = request.app.state.cliente_2pc
    votos = await asyncio.gather(*(votar(cliente, tid, a, op) for a, op in operacoes))
    motivos = [motivo for motivo in votos if motivo]
    with estado.transacao():
        gravar_decisao(tid, "ABORT" if motivos else "COMMIT", motivos)
    await entregar(cliente, tid)
    with estado.lock:
        return resumo(estado.coordenacoes[tid])


@router.get("/status/{tid}")
def status(tid: str):
    with estado.lock:
        estado.verificar_disponibilidade()
        tx = estado.coordenacoes.get(tid)
        if not tx:
            raise HTTPException(404, "Coordenação desconhecida.")
        return resumo(tx)
