"""Inicialização repetível no container LocalStack."""
import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

import boto3

REGIAO = "us-east-1"
CONTA = "000000000000"
BUCKET = "iceibank-comprovantes"
TABELA = "comprovantes"
ENDPOINT = "http://localhost:4566"


def cliente(servico):
    return boto3.client(servico, region_name=REGIAO, endpoint_url=ENDPOINT,
                        aws_access_key_id="test", aws_secret_access_key="test")


def pacote(nome):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as arquivo:
        arquivo.writestr(zipfile.ZipInfo("handler.py"), (Path("/serverless") / nome / "handler.py").read_bytes())
    return buf.getvalue()


def funcao(nome, role):
    lamb = cliente("lambda")
    codigo = pacote(nome)
    try:
        atual = lamb.get_function_configuration(FunctionName=nome)
    except lamb.exceptions.ResourceNotFoundException:
        lamb.create_function(FunctionName=nome, Role=role, Runtime="python3.12", Handler="handler.handler",
                             Code={"ZipFile": codigo}, Timeout=12, Environment={"Variables": {
                                 "BUCKET": BUCKET, "TABELA": TABELA, "AWS_ENDPOINT_URL": "http://localstack:4566"}})
    else:
        if atual["CodeSha256"] != base64.b64encode(hashlib.sha256(codigo).digest()).decode():
            lamb.update_function_code(FunctionName=nome, ZipFile=codigo)
            lamb.get_waiter("function_updated_v2").wait(FunctionName=nome)
    lamb.get_waiter("function_active_v2").wait(FunctionName=nome)
    return lamb.get_function_configuration(FunctionName=nome)["FunctionArn"]


def publicar_api(role):
    arn = funcao("consultar-comprovante", role)
    api = cliente("apigateway")
    nome = "iceibank-comprovantes"
    existente = next((r for r in api.get_rest_apis()["items"] if r["name"] == nome), None)
    api_id = (existente or api.create_rest_api(name=nome))["id"]
    recursos = {r["path"]: r["id"] for r in api.get_resources(restApiId=api_id)["items"]}
    pai = recursos["/"]
    caminho = ""
    for segmento in ("comprovantes", "{txId}"):
        caminho += "/" + segmento
        pai = recursos.get(caminho) or api.create_resource(restApiId=api_id, parentId=pai, pathPart=segmento)["id"]
    metodo = {"restApiId": api_id, "resourceId": pai, "httpMethod": "GET"}
    try:
        api.get_method(**metodo)
    except api.exceptions.NotFoundException:
        api.put_method(**metodo, authorizationType="NONE")
    api.put_integration(**metodo, type="AWS_PROXY", integrationHttpMethod="POST",
                        uri=f"arn:aws:apigateway:{REGIAO}:lambda:path/2015-03-31/functions/{arn}/invocations")
    lamb = cliente("lambda")
    try:
        lamb.add_permission(FunctionName=arn, StatementId="api-" + api_id, Principal="apigateway.amazonaws.com",
                            Action="lambda:InvokeFunction",
                            SourceArn=f"arn:aws:execute-api:{REGIAO}:{CONTA}:{api_id}/*/GET/comprovantes/*")
    except lamb.exceptions.ResourceConflictException:
        pass
    api.create_deployment(restApiId=api_id, stageName="local")
    return f"http://127.0.0.1:4566/_aws/execute-api/{api_id}/local/comprovantes"


def provisionar():
    sns, sqs, s3, ddb = [cliente(s) for s in ("sns", "sqs", "s3", "dynamodb")]
    topico = sns.create_topic(Name="iceibank-transferencias-concluidas")["TopicArn"]
    fila = sqs.create_queue(QueueName="comprovantes", Attributes={"VisibilityTimeout": "90"})["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=fila, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sqs.set_queue_attributes(QueueUrl=fila, Attributes={"Policy": json.dumps({"Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Principal": {"Service": "sns.amazonaws.com"}, "Action": "sqs:SendMessage",
                       "Resource": arn, "Condition": {"ArnEquals": {"aws:SourceArn": topico}}}]})})
    sns.subscribe(TopicArn=topico, Protocol="sqs", Endpoint=arn, Attributes={"RawMessageDelivery": "true"})
    s3.create_bucket(Bucket=BUCKET)
    try:
        ddb.create_table(TableName=TABELA, AttributeDefinitions=[{"AttributeName": "txId", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "txId", "KeyType": "HASH"}], BillingMode="PAY_PER_REQUEST")
    except ddb.exceptions.ResourceInUseException:
        pass
    ddb.get_waiter("table_exists").wait(TableName=TABELA)
    iam = cliente("iam")
    nome_role = "iceibank-lambda"
    try:
        role = iam.get_role(RoleName=nome_role)["Role"]["Arn"]
    except iam.exceptions.NoSuchEntityException:
        role = iam.create_role(RoleName=nome_role, AssumeRolePolicyDocument=json.dumps({"Version": "2012-10-17",
                  "Statement": [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"},
                                 "Action": "sts:AssumeRole"}]}))["Role"]["Arn"]
    permissoes = [(["s3:GetObject", "s3:PutObject"], f"arn:aws:s3:::{BUCKET}/comprovantes/*"),
                  (["dynamodb:GetItem", "dynamodb:PutItem"], f"arn:aws:dynamodb:{REGIAO}:{CONTA}:table/{TABELA}"),
                  (["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], arn),
                  (["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents"], f"arn:aws:logs:{REGIAO}:{CONTA}:*")]
    iam.put_role_policy(RoleName=nome_role, PolicyName="comprovantes", PolicyDocument=json.dumps({
        "Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": a, "Resource": r} for a,r in permissoes]}))
    gerador = funcao("gerar-comprovante", role)
    lamb = cliente("lambda")
    if not lamb.list_event_source_mappings(FunctionName=gerador, EventSourceArn=arn)["EventSourceMappings"]:
        lamb.create_event_source_mapping(FunctionName=gerador, EventSourceArn=arn, BatchSize=10,
                                         FunctionResponseTypes=["ReportBatchItemFailures"])
    print("API de consulta:", publicar_api(role), flush=True)
    print("Gerador ativo. SNS -> SQS -> gerar-comprovante -> S3 e DynamoDB.", flush=True)


if __name__ == "__main__":
    provisionar()
