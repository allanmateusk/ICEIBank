"""Um comprovante imutável por txId. A fila pode entregar o evento novamente."""
import json
import logging
import os
from decimal import Decimal
from uuid import UUID

import boto3
from botocore.exceptions import ClientError

s3 = boto3.client("s3")
tabela = boto3.resource("dynamodb").Table(os.environ["TABELA"])
bucket = os.environ["BUCKET"]


def gravar(corpo):
    evento = json.loads(corpo)
    if "Message" in evento:
        evento = json.loads(evento["Message"])
    tid = str(UUID(evento["txId"]))
    resultado = evento["resultado"]
    if resultado not in ("COMMIT", "ABORT"):
        raise ValueError("Decisão inválida")
    comprovante = {k: evento[k] for k in ("idOrigem", "idDestino", "valor", "coordenador", "decididaEm")}
    comprovante.update(txId=tid, resultado=resultado, emitidoEm=evento["decididaEm"])
    chave = f"comprovantes/{tid}.json"
    dados = json.dumps(comprovante, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    try:
        s3.put_object(Bucket=bucket, Key=chave, Body=dados, ContentType="application/json", IfNoneMatch="*")
    except ClientError as erro:
        if erro.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
        if s3.get_object(Bucket=bucket, Key=chave)["Body"].read() != dados:
            raise ValueError("Evento divergente para o mesmo txId") from erro

    indice = {**comprovante, "valor": Decimal(str(comprovante["valor"])), "chaveS3": chave}
    try:
        tabela.put_item(Item=indice, ConditionExpression="attribute_not_exists(txId)")
    except tabela.meta.client.exceptions.ConditionalCheckFailedException:
        if tabela.get_item(Key={"txId": tid}, ConsistentRead=True).get("Item") != indice:
            raise ValueError("Índice divergente para o mesmo txId")


def handler(event, context):
    falhas = []
    for registro in event["Records"]:
        try:
            gravar(registro["body"])
        except Exception:
            logging.exception("Falha no comprovante da mensagem %s", registro["messageId"])
            falhas.append({"itemIdentifier": registro["messageId"]})
    return {"batchItemFailures": falhas}
