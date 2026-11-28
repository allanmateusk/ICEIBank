"""Coordenadora 2PC. Nenhum lock do snapshot atravessa uma chamada HTTP."""
import asyncio
import logging
import os
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from . import eventos_nuvem, participante
from .falhas import falhar
from .. import banco, config, estado
from ..esquemas import TransferenciaIn
from ..seguranca import requer_segredo_interno

router = APIRouter(prefix="/2pc", dependencies=[Depends(requer_segredo_interno)])


class Pedido(TransferenciaIn):
    txId: UUID = Field(default_factory=uuid4)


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
    eventos_nuvem.enfileirar(tx)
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
        operacoes = [(config.agencia_responsavel(conta), {"tipo": tipo, "idConta": conta, "valor": pedido.valor})
                     for tipo, conta in (("DEBITO", pedido.idOrigem), ("CREDITO", pedido.idDestino))]
        estado.coordenacoes[tid] = {"txId": tid, "pedido": dados, "estado": "PREPARANDO",
            "decisao": None, "pendentes": sorted({a for a, _ in operacoes}), "motivos": []}
        if request.app.state.bully.lider != estado.ID_AGENCIA:
            # Fecha este identificador antes de recusar: um POST atrasado ou
            # repetido não poderá iniciar a operação após nova eleição.
            gravar_decisao(tid, "ABORT", ["Liderança mudou antes da votação."])
            estado.coordenacoes[tid].update(estado="CONCLUIDA", pendentes=[])
            recusada = resumo(estado.coordenacoes[tid])
        else:
            recusada = None
            evento("2PC_INICIO", tid)
    if recusada:
        raise HTTPException(409, recusada)
    cliente = request.app.state.cliente_2pc
    try:
        votos = await asyncio.gather(*(votar(cliente, tid, a, op) for a, op in operacoes))
    except (asyncio.CancelledError, Exception):
        # A requisição pode ser cancelada com votos em trânsito. A manutenção
        # entrega o ABORT, inclusive a quem ainda não recebeu o preparo.
        with estado.transacao():
            gravar_decisao(tid, "ABORT", ["Votação interrompida."])
        raise
    motivos = [motivo for motivo in votos if motivo]
    falhar("coordenador-antes-de-decidir", tid)
    with estado.transacao():
        gravar_decisao(tid, "ABORT" if motivos else "COMMIT", motivos)
    falhar("coordenador-apos-decidir", tid)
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
        return {**resumo(tx), "vetorEnvio": estado.relogio.ao_enviar()}


def recuperar():
    for tid, tx in list(estado.coordenacoes.items()):
        if tx["estado"] == "PREPARANDO":
            with estado.transacao():
                gravar_decisao(tid, "ABORT", ["Coordenação interrompida antes da decisão."])
                evento("2PC_ABORTO_PRESUMIDO", tid)


async def resolver_duvidas(cliente, bloqueadas):
    with estado.lock:
        duvidas = [(tid, p["coordenador"]) for tid, p in estado.participacoes.items()
                   if any(op["estado"] == "PREPARADO" for op in p["operacoes"].values())]
    bloqueadas.intersection_update(tid for tid, _ in duvidas)
    for tid, coord in duvidas:
        try:
            resposta = await chamar(cliente, coord, f"/2pc/status/{tid}")
        except httpx.HTTPError:
            if tid not in bloqueadas:
                evento("2PC_BLOQUEADA_AGUARDANDO_COORDENADOR", tid, coordenador=coord)
                bloqueadas.add(tid)
            continue
        decisao = resposta["decisao"]
        if decisao in ("ABORT", "COMMIT"):
            with estado.lock:
                if not estado.participacoes[tid]["decisao"]:
                    participante.decidir(participante.Decidir(txId=tid, decisao=decisao,
                                                              vetorEnvio=resposta["vetorEnvio"]))
                    evento("2PC_RESOLVIDA_POR_CONSULTA", tid, decisao=decisao)


async def manutencao(cliente):
    bloqueadas = set()
    while True:
        try:
            await resolver_duvidas(cliente, bloqueadas)
            with estado.lock:
                pendentes = [tid for tid, tx in estado.coordenacoes.items() if tx["estado"] == "DECIDIDA"]
            for tid in pendentes:
                await entregar(cliente, tid)
        except Exception:
            logging.exception("Falha na recuperação periódica do 2PC")
        await asyncio.sleep(2)


@router.get("/transacoes")
def transacoes():
    with estado.lock:
        estado.verificar_disponibilidade()
        return {"coordenacoes": [resumo(tx) for tx in estado.coordenacoes.values()],
                "participacoes": [{"txId": tid, "coordenador": tx["coordenador"], **p}
                                  for tid, tx in estado.participacoes.items()
                                  for p in tx["operacoes"].values()]}
