"""Transferências 2PC e consumo das mensagens AMQP da Sprint 3."""
from uuid import UUID, uuid4
from fastapi import Header, HTTPException, Request
from .. import banco, config, estado
from ..esquemas import EventoCredito, EventoResultado, TransferenciaIn
import httpx
from ..services import coordenador as protocolo
from ..services import versao_conta


def _id(chave):
    try:
        return str(UUID(chave)) if chave else str(uuid4())
    except ValueError:
        raise HTTPException(422, "Idempotency-Key deve ser um UUID.") from None


async def enviar(request, agencia, rota, pedido):
    try:
        return await protocolo.chamar(request.app.state.cliente_2pc, agencia, rota,
                                     pedido.model_dump(mode="json"), timeout=15)
    except httpx.HTTPStatusError as erro:
        detalhe = erro.response.json().get("detail") if erro.response.status_code in (409, 422, 503) else None
        if erro.response.status_code == 409 and isinstance(detalhe, dict) and detalhe.get("decisao") == "ABORT":
            return detalhe
        if erro.response.status_code in (409, 422, 503):
            raise HTTPException(erro.response.status_code, detalhe) from None
        raise protocolo.indisponivel(str(pedido.txId)) from None
    except httpx.HTTPError:
        raise protocolo.indisponivel(str(pedido.txId)) from None


@protocolo.router.post("/origem")
async def iniciar_na_origem(pedido: protocolo.Pedido, request: Request):
    tid = str(pedido.txId)
    dados = pedido.model_dump(exclude={"txId"})
    if config.agencia_responsavel(pedido.idOrigem) != estado.ID_AGENCIA:
        raise HTTPException(409, "Partição de origem incorreta.")
    with estado.transacao():
        sync = getattr(request.state, "sincronizacao", None)
        if tid in estado.sincronizacoes and sync is None:
            raise HTTPException(409, "Chave já usada em sincronização.")
        anterior = estado.transferencias.get(tid)
        if anterior:
            if anterior["pedido"] != dados:
                raise HTTPException(409, "Chave reutilizada com outra transferência.")
            if "coordenador" not in anterior:
                return _resposta(anterior)
            lider = anterior["coordenador"]
        else:
            if not banco.estado_duravel():
                raise protocolo.indisponivel(tid)
            if sync:
                versao_conta.validar(estado.contas[pedido.idOrigem], sync.vetorBase, sync.sessaoServidor)
            lider = request.app.state.bully.lider
            if lider is None:
                raise protocolo.indisponivel(tid)
            estado.transferencias[tid] = {"pedido": dados, "transferenciaId": tid,
                                         "status": "PENDENTE", "coordenador": lider}
    # Fixar a coordenadora na origem impede que um retry seja iniciado por outra líder.
    return await enviar(request, lider, "/2pc/coordenar", pedido)


async def transferir(dados: TransferenciaIn, request: Request,
                     chave: str | None = Header(default=None, alias="Idempotency-Key")) -> dict:
    tid = _id(chave)
    pedido = protocolo.Pedido(txId=tid, **dados.model_dump())
    origem = config.agencia_responsavel(dados.idOrigem)
    if origem == estado.ID_AGENCIA:
        resultado = await iniciar_na_origem(pedido, request)
    else:
        resultado = await enviar(request, origem, "/2pc/origem", pedido)
    if resultado.get("decisao") == "ABORT":
        raise HTTPException(422, resultado)
    if resultado.get("estado") == "PREPARANDO":
        raise protocolo.indisponivel(tid)
    return resultado


def _resposta(operacao: dict) -> dict:
    retorno = {k: v for k, v in operacao.items() if k != "pedido"}
    retorno["mensagem"] = {"CONFIRMADA": "Credito confirmado.", "PENDENTE": "Aguardando envio ou confirmacao do credito.",
                            "PUBLICANDO": "Publicacao em andamento.", "FALHOU": "Credito nao aplicado no destino."}.get(operacao["status"], operacao.get("motivo", "Consulte o acompanhamento."))
    return retorno


def receber_credito(corpo: dict) -> dict:
    evento = EventoCredito.model_validate(corpo)
    if evento.destinoAgencia != estado.ID_AGENCIA:
        raise ValueError("Mensagem entregue a agencia incorreta.")
    tid = str(evento.transferenciaId)
    with estado.transacao():
        if tid in estado.participacoes:
            raise ValueError("Crédito AMQP para transferência 2PC.")
        anterior = estado.creditos_processados.get(tid)
        if anterior:
            if anterior["pedido"] != evento.model_dump(mode="json", exclude={"vetorEnvio"}):
                raise ValueError("UUID de credito reutilizado com outro pedido.")
            estado.registro.registrar("CREDITO_DUPLICADO", estado.relogio.ao_receber(evento.vetorEnvio),
                                     {"transferenciaId": tid, "idOrigem": evento.idOrigem, "idDestino": evento.idDestino})
            return anterior.copy()
        vetor = estado.relogio.ao_receber(evento.vetorEnvio)
        conta = estado.contas.get(evento.idDestino)
        detalhes = {"transferenciaId": tid, "idOrigem": evento.idOrigem,
                    "idDestino": evento.idDestino, "valor": evento.valor}
        resultado = {**detalhes, "origemAgencia": evento.origemAgencia,
                     "destinoAgencia": evento.destinoAgencia,
                     "resultado": "CREDITO_APLICADO" if conta else "CREDITO_FALHOU",
                     "pedido": evento.model_dump(mode="json", exclude={"vetorEnvio"})}
        if conta:
            tipo = "TRANSFERENCIA_CREDITO_REMOTO"
        else:
            resultado["motivo"] = "Conta nao encontrada no destino."
            tipo = "CREDITO_REMOTO_FALHOU"
        estado.registro.registrar(tipo, vetor, detalhes)
        if conta:
            conta["saldo"] = round(conta["saldo"] + evento.valor, 2)
            estado.versoes_contas[evento.idDestino] = vetor
        estado.creditos_processados[tid] = resultado
        return resultado.copy()


async def consultar(transferencia_id: str, request: Request) -> dict:
    tid = _id(transferencia_id)
    with estado.lock:
        estado.verificar_disponibilidade()
        registro = estado.transferencias.get(tid)
        if registro and "coordenador" not in registro:
            return _resposta(registro)
        if tid in estado.coordenacoes:
            return protocolo.status(tid)
        agencias = [registro["coordenador"]] if registro else [
            a["id"] for a in config.AGENCIAS if a["id"] != estado.ID_AGENCIA]
    indisponivel = False
    for agencia in agencias:
        try:
            return await protocolo.chamar(request.app.state.cliente_2pc, agencia, f"/2pc/status/{tid}")
        except httpx.HTTPStatusError as erro:
            indisponivel |= erro.response.status_code != 404
        except httpx.HTTPError:
            indisponivel = True
    if indisponivel or registro:
        raise protocolo.indisponivel(tid)
    raise HTTPException(404, "Transferência desconhecida.")


def receber_confirmacao(corpo: dict):
    evento = EventoResultado.model_validate(corpo)
    if evento.origemAgencia != estado.ID_AGENCIA:
        raise ValueError("Confirmacao entregue a agencia incorreta.")
    tid = str(evento.transferenciaId)
    with estado.transacao():
        operacao = estado.transferencias.get(tid)
        if operacao and "coordenador" in operacao:
            raise ValueError("Confirmação AMQP para transferência 2PC.")
        if operacao and any(operacao[c] != getattr(evento, c) for c in ("idOrigem", "idDestino", "valor", "destinoAgencia")):
            raise ValueError("Confirmacao nao corresponde a transferencia.")
        if operacao and operacao["status"] in ("CONFIRMADA", "FALHOU"):
            esperado = "CONFIRMADA" if evento.resultado == "CREDITO_APLICADO" else "FALHOU"
            if operacao["status"] != esperado:
                raise ValueError("Confirmacao conflitante.")
            estado.registro.registrar("CONFIRMACAO_DUPLICADA", estado.relogio.ao_receber(evento.vetorEnvio),
                                     {"transferenciaId": tid, "idOrigem": evento.idOrigem, "idDestino": evento.idDestino})
            return
        vetor = estado.relogio.ao_receber(evento.vetorEnvio)
        detalhes = {"transferenciaId": tid, "idOrigem": evento.idOrigem,
                    "idDestino": evento.idDestino, "valor": evento.valor, "resultado": evento.resultado}
        if operacao:
            tipo = "CONFIRMACAO_RECEBIDA"
        else:
            tipo = "CONFIRMACAO_SEM_REGISTRO"
        estado.registro.registrar(tipo, vetor, detalhes)
        if operacao:
            operacao["status"] = "CONFIRMADA" if evento.resultado == "CREDITO_APLICADO" else "FALHOU"
            if evento.resultado == "CREDITO_FALHOU":
                origem = estado.contas.get(operacao["idOrigem"])
                if origem is None:
                    raise RuntimeError("Nao foi possivel estornar: conta de origem ausente.")
                novo_saldo = round(origem["saldo"] + operacao["valor"], 2)
                estorno = estado.relogio.evento_local()
                estado.registro.registrar("TRANSFERENCIA_ESTORNO", estorno,
                    {**detalhes, "novoSaldo": novo_saldo})
                origem["saldo"] = novo_saldo
                estado.versoes_contas[operacao["idOrigem"]] = estorno
                operacao["estornada"] = True
            if evento.motivo:
                operacao["motivo"] = evento.motivo


async def consumir(corpo: dict):
    if corpo.get("tipo") == "CONFIRMAR":
        receber_confirmacao(corpo)
        return
    resultado = receber_credito(corpo)
    with estado.transacao():
        evento = {k: v for k, v in resultado.items() if k != "pedido"}
        evento.update(tipo="CONFIRMAR", versao=1, vetorEnvio=estado.relogio.ao_enviar())
        estado.registro.registrar("CONFIRMACAO_ENVIADA", evento["vetorEnvio"],
                                 {k: v for k, v in evento.items() if k != "vetorEnvio"})
    # Se esta publicação falhar, o crédito já está no cache. A reentrega
    # repete somente a confirmação, sem reaplicar o crédito.
    await broker_ativo.publicar(f"agencia.{evento['origemAgencia']}.confirmar", evento)


broker_ativo = None
