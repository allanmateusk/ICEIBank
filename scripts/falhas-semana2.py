"""Na raiz, execute com o Python da agência. Usa as portas do Compose e volumes novos."""
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx

RAIZ = Path(__file__).resolve().parents[1]
PROJETO = "icei-ensaio-" + uuid4().hex[:8]
ENV = {**os.environ, **{f"FALHA_2PC_{i}": "" for i in range(3)}, "REINICIO_AGENCIA_2": "unless-stopped"}
cliente = httpx.Client(trust_env=False, timeout=20)
jwt = {}


def compose(*args):
    r = subprocess.run(["docker", "compose", "-p", PROJETO, *args], cwd=RAIZ,
                       env=ENV, capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise RuntimeError(r.stderr[-2000:])
    return r.stdout


def api(i, metodo, rota, **kwargs):
    return cliente.request(metodo, f"http://127.0.0.1:{4000+i}{rota}",
                           headers={**jwt, **kwargs.pop("headers", {})}, **kwargs)


def aguardar(verificar, segundos=50):
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        try:
            if verificar():
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.35)
    raise TimeoutError(verificar)


def lideres():
    return [api(i, "GET", "/bully/lider").json()["liderId"] for i in range(3)]


def saldos():
    contas = [api(i, "GET", f"/contas/{i}").raise_for_status().json() for i in (0, 1)]
    return ([c["saldo"] for c in contas], [c["reservado"] for c in contas])


def observar(tid):
    r = subprocess.run(["node", "--env-file=.env", "agencia/transacoes.js", tid], cwd=RAIZ,
                       capture_output=True, encoding="utf-8")
    print(r.stdout.strip())
    return r


def armar(i, ponto, reiniciar=True):
    ENV[f"FALHA_2PC_{i}"] = ponto
    if i == 2:
        ENV["REINICIO_AGENCIA_2"] = "unless-stopped" if reiniciar else "no"
    svc = f"agencia-{i}"
    # Apenas o marcador deste ensaio isolado. Mantém votos, decisões e contas.
    compose("exec", "-T", svc, "python", "-c",
            f"from pathlib import Path; Path('/app/data/falha-{ponto}').unlink(missing_ok=True)")
    compose("up", "-d", "--no-deps", "--force-recreate", "--wait", svc)
    aguardar(lambda: lideres() == [2, 2, 2])


def testar(n, titulo):
    print(f"=== {n}. {titulo} ===", flush=True)
    print("Get-Date", subprocess.check_output(["powershell", "-NoProfile", "-Command",
          "Get-Date -Format o"], text=True).strip())
    antes, reservas = saldos()
    assert sum(antes) == 140 and reservas == [0, 0]
    tid = str(uuid4())
    print(f"txId={tid} | saldos iniciais={antes} | reservas={reservas}")
    if n == 1:
        compose("stop", "agencia-1")
    elif n == 2:
        armar(1, "participante-apos-votar")
    else:
        armar(2, "coordenador-apos-decidir" if n == 4 else "coordenador-antes-de-decidir", n != 5)
    corpo = {"idOrigem": 0, "idDestino": 1, "valor": 30}
    chave = {"Idempotency-Key": tid}
    r = api(0, "POST", "/transferencias", json=corpo, headers=chave)
    print("POST /transferencias", r.status_code, r.json().get("detail", r.json()).get("mensagem"))
    assert r.status_code == (422 if n < 3 else 503), r.text
    if n == 1:
        compose("start", "agencia-1")
    if n == 5:
        aguardar(lambda: "2PC_BLOQUEADA_AGUARDANDO_COORDENADOR" in
                 "\n".join(l for l in compose("logs", "agencia-0").splitlines() if tid in l))
        obs = observar(tid)
        assert obs.returncode and obs.stdout.count("PREPARADO") == 2 and "Fora do ar" in obs.stdout
        c = api(0, "GET", "/contas/0").json()
        saque = api(0, "POST", "/contas/0/sacar", json={"valor": c["disponivel"] + 1})
        print("Bloqueio: saldo", c["saldo"], "reservado", c["reservado"],
              "disponível", c["disponivel"], "| saque de", c["disponivel"] + 1, "HTTP", saque.status_code)
        assert c["reservado"] == 30 and c["disponivel"] == c["saldo"] - 30 and saque.status_code == 422
        print("Retomando a coordenadora original.")
        compose("start", "agencia-2")

    def concluida():
        r = api(0, "GET", "/transferencias/" + tid)
        return r.is_success and r.json()["estado"] == "CONCLUIDA"
    aguardar(concluida)
    decisao = api(0, "GET", "/transferencias/" + tid).json()["decisao"]
    assert decisao == ("COMMIT" if n == 4 else "ABORT")
    if n == 4:
        replay = api(1, "POST", "/transferencias", json=corpo, headers=chave)
        assert replay.status_code == 200 and replay.json()["txId"] == tid
        print("Reenvio da mesma chave pela agência 1:", replay.status_code, replay.json()["decisao"])
    final, reservas = saldos()
    assert final == ([antes[0]-30, antes[1]+30] if n == 4 else antes)
    assert sum(final) == 140 and reservas == [0, 0]
    logs = compose("logs", "--no-color", "agencia-0", "agencia-1", "agencia-2")
    tipos = ("2PC_VOTO_", "FALHA_INJETADA", "2PC_ABORTO_PRESUMIDO", "2PC_RESOLVIDA_POR_CONSULTA",
             "2PC_BLOQUEADA_AGUARDANDO_COORDENADOR", "2PC_DECISAO_ABORT ", "2PC_DECISAO_COMMIT ", "2PC_CONCLUIDA")
    for linha in logs.splitlines():
        if tid in linha and any(t in linha for t in tipos):
            print(linha.strip())
    obs = observar(tid)
    assert obs.returncode == 0 and "CONCLUIDA" in obs.stdout
    print(f"Final: {decisao} | saldos={final} | soma={sum(final)} | reservas={reservas}", flush=True)
    aguardar(lambda: lideres() == [2, 2, 2])


if __name__ == "__main__":
    try:
        compose("up", "-d", "--build", "--wait", "agencia-0", "agencia-1", "agencia-2")
        aguardar(lambda: lideres() == [2, 2, 2])
        usuario = {"usuario": "ensaio", "senha": uuid4().hex}
        api(0, "POST", "/auth/cadastro", json=usuario).raise_for_status()
        jwt["Authorization"] = "Bearer " + api(0, "POST", "/auth/login", json=usuario).json()["access_token"]
        for i, saldo in enumerate((100, 40)):
            api(i, "POST", "/contas", json={"id": i, "nomeAluno": "Ensaio", "saldoInicial": saldo}).raise_for_status()
        for numero, nome in enumerate(("Destino fora do ar", "Participante cai após votar",
                                      "Coordenadora cai antes de decidir", "Coordenadora cai após COMMIT",
                                      "Bloqueio com a coordenadora parada"), start=1):
            testar(numero, nome)
    finally:
        compose("down")
        cliente.close()
