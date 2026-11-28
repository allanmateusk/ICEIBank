"""Consulta REST de um comprovante publicado pelo gerador."""
import json
import os
from uuid import UUID

import boto3

s3 = boto3.client("s3")
tabela = boto3.resource("dynamodb").Table(os.environ["TABELA"])


def handler(event, context):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    bruto = (event.get("pathParameters") or {}).get("txId")
    try:
        tid = str(UUID(bruto)) if isinstance(bruto, str) else None
    except ValueError:
        tid = None
    item = tabela.get_item(Key={"txId": tid}, ConsistentRead=True).get("Item") if tid else None
    if item is None:
        return {"statusCode": 404, "headers": headers, "body": json.dumps({"erro": "Comprovante inexistente."})}
    objeto = s3.get_object(Bucket=os.environ["BUCKET"], Key=item["chaveS3"])
    return {"statusCode": 200, "headers": headers, "body": objeto["Body"].read().decode("utf-8")}
