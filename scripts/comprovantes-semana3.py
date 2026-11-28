"""Ensaio de integração. Use um projeto Compose de teste exclusivo, já iniciado."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import boto3
from botocore.config import Config
import httpx

RAIZ = Path(__file__).resolve().parents[1]
EDGE = "http://127.0.0.1:4566"
BUCKET = "iceibank-comprovantes"
TABELA = "comprovantes"


def aguardar(fn, prazo=100):
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        try:
            resultado = fn()
            if resultado:
                return resultado
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    raise TimeoutError(fn.__name__)


def secao(numero, titulo):
    print(f"=== {numero}. {titulo} ===", flush=True)
    print("Get-Date", subprocess.check_output(["powershell", "-NoProfile", "-Command", "Get-Date -Format o"],
                                              text=True).strip())


def ensaiar(projeto):
    def compose(*args, env=None):
        return subprocess.run(["docker", "compose", "-p", projeto, *args], cwd=RAIZ,
                              env={**os.environ, **(env or {})}, capture_output=True,
                              encoding="utf-8", errors="replace", check=True).stdout

    def aws(nome):
        return boto3.client(nome, region_name="us-east-1", endpoint_url=EDGE,
                            aws_access_key_id="test", aws_secret_access_key="test",
                            config=Config(connect_timeout=2, read_timeout=20, retries={"total_max_attempts": 1}))

    http = httpx.Client(trust_env=False, timeout=20)
    s3, ddb, lamb = map(aws, ["s3", "dynamodb", "lambda"])
    conta = (uuid4().int % 10000000) * 3
    headers = {}

    def api(i, metodo, rota, **kwargs):
        return http.request(metodo, f"http://127.0.0.1:{4000+i}{rota}",
                            headers={**headers, **kwargs.pop("headers", {})}, **kwargs)

    def lider():
        return all(api(i, "GET", "/bully/lider").json()["liderId"] == 2 for i in range(3))

    def saldos():
        contas = [api(i, "GET", f"/contas/{conta+i}").raise_for_status().json() for i in (0, 1)]
        assert all(c["reservado"] == 0 for c in contas)
        return [c["saldo"] for c in contas]

    def transferencia(valor, codigo):
        tid = str(uuid4())
        resp = api(0, "POST", "/transferencias", headers={"Idempotency-Key": tid},
                   json={"idOrigem": conta, "idDestino": conta + 1, "valor": valor})
        print("POST /transferencias", resp.status_code, "txId", tid, "valor", valor, flush=True)
        assert resp.status_code == codigo, resp.text
        return tid

    def ler_pronto():
        resp = http.get(EDGE + "/_localstack/init/ready")
        if resp.status_code != 200:
            return False
        init = resp.json()
        return init["completed"] and any(s["name"] == "10-iceibank.sh" and s["state"] == "SUCCESSFUL"
                                         for s in init["scripts"])

    def url_api():
        recursos = aws("apigateway").get_rest_apis()["items"]
        api_id = next(r["id"] for r in recursos if r["name"] == BUCKET)
        return f"{EDGE}/_aws/execute-api/{api_id}/local/comprovantes"

    def consultar(base, tid):
        def leitura():
            resp = http.get(f"{base}/{tid}")
            if resp.status_code == 404:
                return None
            return resp.raise_for_status().json()
        return aguardar(leitura)

    def pendente(tid):
        codigo = ("import json; from pathlib import Path; d=json.loads(Path('/app/data/estado-2.json').read_text());"
                  f"print(json.dumps(d['outbox_sns'].get('{tid}')))")
        return json.loads(compose("exec", "-T", "agencia-2", "python", "-c", codigo))

    def linha_falha(tid):
        return next((l for l in compose("logs", "--tail", "250", "agencia-2").splitlines()
                     if "NUVEM_PUBLICACAO_FALHOU" in l and tid in l), None)

    secao(1, "Saúde do LocalStack")
    aguardar(ler_pronto)
    saude = http.get(EDGE + "/_localstack/health").raise_for_status().json()
    servicos = {s: saude["services"][s] for s in ["sns", "sqs", "lambda", "s3", "dynamodb", "apigateway"]}
    assert all(v in ("available", "running") for v in servicos.values())
    print(saude["edition"], saude["version"], servicos)
    print("Final: inicialização da infraestrutura concluída.")
    aguardar(lider)
    cred = {"usuario": "s3_" + uuid4().hex[:12], "senha": uuid4().hex}
    api(0, "POST", "/auth/cadastro", json=cred).raise_for_status()
    headers["Authorization"] = "Bearer " + api(0, "POST", "/auth/login", json=cred).json()["access_token"]
    for i, saldo in enumerate((100, 40)):
        api(i, "POST", "/contas", json={"id": conta+i, "nomeAluno": "Ensaio Semana 3", "saldoInicial": saldo}).raise_for_status()
    base = url_api()
    secao(2, "Comprovantes no S3 e DynamoDB")
    commit = transferencia(30, 200)
    abort = transferencia(1000, 422)
    for tid, resultado in [(commit, "COMMIT"), (abort, "ABORT")]:
        recibo = consultar(base, tid)
        chave = f"comprovantes/{tid}.json"
        objeto = json.loads(s3.get_object(Bucket=BUCKET, Key=chave)["Body"].read())
        indice = ddb.get_item(TableName=TABELA, Key={"txId": {"S":tid}}, ConsistentRead=True)["Item"]
        assert objeto == recibo and recibo["resultado"] == resultado and recibo["txId"] == tid
        assert indice["resultado"]["S"] == resultado and indice["chaveS3"]["S"] == chave
        print("S3", chave, json.dumps(objeto, ensure_ascii=False))
        print("DynamoDB", TABELA, tid, indice["resultado"]["S"], "valor", indice["valor"]["N"])
    assert saldos() == [70, 70]
    print("Final: dois resultados indexados. Saldos", saldos())
    secao(3, "Consulta pelo API Gateway")
    for tid, codigo in [(commit, 200), (abort, 200), (str(uuid4()), 404)]:
        resp = http.get(f"{base}/{tid}")
        print("GET", resp.request.url, resp.status_code, resp.text)
        assert resp.status_code == codigo
    print("Final: consulta por txId validada.")
    secao(4, "Reentrega e falha parcial")
    original = consultar(base, commit)
    chave = f"comprovantes/{commit}.json"
    previa = s3.head_object(Bucket=BUCKET, Key=chave)
    evento = {k:v for k,v in original.items() if k != "emitidoEm"}
    registros = [{"messageId":"reentrega","body":json.dumps(evento)}, {"messageId":"invalida","body":"{"}]
    r = lamb.invoke(FunctionName="gerar-comprovante", Payload=json.dumps({"Records": registros}).encode())
    lote = json.loads(r["Payload"].read())
    assert "FunctionError" not in r and lote == {"batchItemFailures":[{"itemIdentifier":"invalida"}]}, lote
    atual = s3.head_object(Bucket=BUCKET, Key=chave)
    assert previa["ETag"] == atual["ETag"] and previa["LastModified"] == atual["LastModified"]
    assert consultar(base, commit) == original
    print("Lambda real:", lote, "| objeto preservado:", atual["ETag"], atual["LastModified"])
    print("Final: somente o registro inválido voltou na resposta do lote.")
    secao(5, "Transferência com a nuvem parada")
    compose("stop", "localstack")
    try:
        try:
            http.get(EDGE + "/_localstack/health", timeout=2)
        except httpx.TransportError:
            print("LocalStack parado. Endpoint de saúde sem conexão.")
        else:
            raise AssertionError("Endpoint ainda acessível")
        atrasado = transferencia(10, 200)
        assert saldos() == [60, 80]
        msg = aguardar(lambda: pendente(atrasado))
        print(aguardar(lambda: linha_falha(atrasado)))
        print("Outbox no snapshot da coordenadora:", json.dumps(msg["evento"]))
        antes = api(0, "GET", "/transferencias/"+atrasado).raise_for_status().json()
        assert antes["decisao"] == "COMMIT" and antes["estado"] == "CONCLUIDA"
        print("Final: COMMIT concluído, soma 140 e reservas zero; evento pendente.")
        secao(6, "Outbox preservada após reiniciar a coordenadora")
        compose("restart", "agencia-2")
        aguardar(lider)
        assert pendente(atrasado) == msg
        print("Coordenadora reiniciada, evento ainda em disco:", atrasado)
    finally:
        compose("start", "localstack")
    aguardar(ler_pronto)
    base = url_api()
    recebido = consultar(base, atrasado)
    assert recebido["resultado"] == "COMMIT" and recebido["valor"] == 10
    aguardar(lambda: pendente(atrasado) is None)
    print("GET", base+"/"+atrasado, 200, json.dumps(recebido))
    print("Pendência após ACK do SNS:", pendente(atrasado), "| saldos", saldos())
    print("Consulta ao comprovante anterior ao restart:", http.get(base+"/"+commit).status_code)
    print("Final: o mesmo txId chegou ao S3, ao DynamoDB e à API após o retorno.")
    secao(7, "Quedas de participante e coordenadora com SNS ativo")
    for i, ponto, codigo, decisao, totais in [(1, "participante-apos-votar", 422, "ABORT", [60, 80]),
                                             (2, "coordenador-antes-de-decidir", 503, "ABORT", [60, 80]),
                                             (2, "coordenador-apos-decidir", 503, "COMMIT", [55, 85])]:
        svc = f"agencia-{i}"
        compose("exec", "-T", svc, "python", "-c",
                f"from pathlib import Path; Path('/app/data/falha-{ponto}').unlink(missing_ok=True)")
        try:
            compose("up", "-d", "--no-deps", "--force-recreate", "--wait", svc, env={f"FALHA_2PC_{i}": ponto})
            aguardar(lider)
            tid = transferencia(5, codigo)
            recibo = consultar(base, tid)
            assert recibo["resultado"] == decisao
            aguardar(lambda: api(0,"GET","/transferencias/"+tid).json().get("estado") == "CONCLUIDA")
            assert saldos() == totais
            print(ponto, "=>", recibo["resultado"], "| saldos", saldos(), "| reservas zero")
        finally:
            compose("up", "-d", "--no-deps", "--force-recreate", "--wait", svc)
    print("Final: os três resultados foram recuperados e emitiram comprovante.")
    http.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projeto", required=True, help="Projeto de teste que será parado e reiniciado")
    ensaiar(parser.parse_args().projeto)
