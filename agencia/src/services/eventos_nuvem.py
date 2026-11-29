"""Outbox SNS das decisões 2PC. Um publicador por processo de agência."""
import asyncio
from datetime import datetime, timezone
import json
import logging
import os

import boto3
from botocore.config import Config

from .. import estado

log = logging.getLogger(__name__)


def enfileirar(tx):
    # O chamador já detém o lock e grava esta alteração junto com a decisão.
    topico = os.getenv("SNS_TOPIC_ARN")
    if topico:
        tid = tx["txId"]
        evento = {**tx["pedido"], "txId": tid, "resultado": tx["decisao"],
                  "coordenador": estado.ID_AGENCIA, "decididaEm": datetime.now(timezone.utc).isoformat()}
        estado.outbox_sns[tid] = {"topico": topico, "evento": evento}


def publicar_pendentes(sns):
    with estado.lock:
        estado.verificar_disponibilidade()
        pendentes = list(estado.outbox_sns.items())
    for tid, item in pendentes:
        try:
            # O LocalStack recria a infraestrutura após o restart. Se só o tópico
            # já existir, um Publish pode ter sucesso sem encaminhar para a fila.
            fila = os.getenv("SQS_COMPROVANTES_ARN")
            if fila:
                inscricoes = sns.list_subscriptions_by_topic(TopicArn=item["topico"])["Subscriptions"]
                if not any(s["Protocol"] == "sqs" and s["Endpoint"] == fila for s in inscricoes):
                    raise RuntimeError("assinatura SQS indisponível")
            sns.publish(TopicArn=item["topico"], Message=json.dumps(item["evento"], allow_nan=False))
        except Exception as erro:
            log.warning("NUVEM_PUBLICACAO_FALHOU txId=%s erro=%s", tid, type(erro).__name__)
            continue
        with estado.transacao():
            if estado.outbox_sns.get(tid) == item:
                del estado.outbox_sns[tid]
                estado.registro.registrar("NUVEM_EVENTO_PUBLICADO", estado.relogio.evento_local(), {"txId": tid})


async def publicar_continuamente(encerrar):
    sns = None
    try:
        while not encerrar.is_set():
            try:
                if sns is None:
                    sns = await asyncio.to_thread(boto3.client, "sns", endpoint_url=os.getenv("AWS_ENDPOINT_URL"),
                                                  config=Config(connect_timeout=1, read_timeout=2,
                                                                retries={"total_max_attempts": 1}))
                await asyncio.to_thread(publicar_pendentes, sns)
            except Exception:
                log.exception("Falha no publicador da outbox SNS")
            try:
                await asyncio.wait_for(encerrar.wait(), timeout=2)
            except TimeoutError:
                pass
    finally:
        if sns:
            sns.close()
