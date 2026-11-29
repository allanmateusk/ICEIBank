import os
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from src import banco, estado
from src.main import app
from src.seguranca import criar_token
from src.services.registro_eventos import RegistroEventos


class ParticipanteTest(unittest.TestCase):
    def setUp(self):
        pasta = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ESTADO_DIR=pasta, PASTA_DADOS=pasta,
                                     TOKEN_INTERNO="teste-protocolo"))
        self.enterContext(patch.object(estado, "registro", RegistroEventos("agencia-0")))
        self.enterContext(patch.object(estado, "reconciliacao_necessaria", False))
        self.addCleanup(estado._restaurar, estado._snapshot())
        estado._restaurar({})
        self.api = TestClient(app)
        self.addCleanup(self.api.close)
        self.interno = {"x-token-interno": "teste-protocolo"}
        self.usuario = {"Authorization": "Bearer " + criar_token("teste")}
        for conta in (0, 3):
            r = self.api.post("/contas", headers=self.usuario,
                              json={"id": conta, "nomeAluno": "Teste", "saldoInicial": 100})
            self.assertEqual(r.status_code, 201)

    def preparar(self, tx, valor=80, tipo="DEBITO", conta=0):
        return self.api.post("/2pc/preparar", headers=self.interno,
                             json={"txId": tx, "coordenador": 2,
                                   "operacao": {"tipo": tipo, "valor": valor, "idConta": conta}})

    def decidir(self, tx, decisao):
        return self.api.post("/2pc/decidir", headers=self.interno, json={"txId": tx, "decisao": decisao})

    def conta(self, id_conta=0):
        return self.api.get(f"/contas/{id_conta}", headers=self.usuario).json()

    def test_concorrencia_reinicio_commit_e_replay(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            votos = [resp.json()["voto"] for resp in pool.map(self.preparar, ("a", "b"))]
        self.assertCountEqual(votos, ["SIM", "NAO"])
        tx = ("a", "b")[votos.index("SIM")]
        self.assertEqual(self.preparar(tx, tipo="CREDITO", conta=3).json()["voto"], "SIM")
        estado._restaurar({})
        estado.carregar()
        self.assertEqual(self.preparar(tx).json()["voto"], "SIM")
        self.assertEqual(self.preparar(tx, 81).status_code, 409)
        self.assertEqual(self.conta()["disponivel"], 20)
        self.assertEqual(self.conta()["reservado"], 80)
        self.assertEqual(self.api.post("/contas/0/sacar", headers=self.usuario,
                                      json={"valor": 21}).status_code, 422)
        conta = self.conta()
        offline = {"operacaoId": str(uuid4()), "contaId": 0, "tipo": "SAQUE", "valor": 21,
                   "vetorBase": conta["vetorVersao"], "sessaoServidor": conta["sessaoServidor"]}
        self.assertEqual(self.api.post("/sincronizacao", headers=self.usuario, json=offline).status_code, 422)
        for _ in range(2):
            self.assertEqual(self.decidir(tx, "COMMIT").status_code, 200)
        self.assertEqual(self.decidir(tx, "ABORT").status_code, 409)
        self.assertEqual((self.conta()["saldo"], self.conta()["reservado"], self.conta(3)["saldo"]),
                         (20, 0, 180))

    def test_aborto_e_preparo_atrasado(self):
        self.assertEqual(self.preparar("x").json()["voto"], "SIM")
        self.assertEqual(self.preparar("x", tipo="CREDITO", conta=6).json()["voto"], "NAO")
        self.assertEqual(self.decidir("x", "COMMIT").status_code, 409)
        for tx in ("x", "x", "atrasada"):
            self.assertEqual(self.decidir(tx, "ABORT").status_code, 200)
        estado.carregar()
        self.assertEqual(self.preparar("atrasada").json()["voto"], "NAO")
        self.assertEqual(self.decidir("desconhecida", "COMMIT").status_code, 409)
        self.assertEqual((self.conta()["saldo"], self.conta()["disponivel"]), (100, 100))

    def test_snapshot_anterior_sobrevive_a_falha_de_replace(self):
        arquivo = banco.caminho_estado(0)
        antes = arquivo.read_bytes()
        with patch("src.banco.os.replace", side_effect=OSError("disco indisponível")):
            with self.assertRaises(OSError):
                self.preparar("falhou")
        self.assertEqual(arquivo.read_bytes(), antes)
        self.assertNotIn("falhou", estado.participacoes)
        self.assertEqual(estado.contas[0].get("reservado", 0), 0)

    def test_acesso_interno(self):
        for rota in ("/bully/eleicao", "/bully/coordenador", "/2pc/preparar", "/2pc/decidir"):
            for headers in ({}, self.usuario, {"x-token-interno": "incorreto"}):
                self.assertEqual(self.api.post(rota, headers=headers, json={}).status_code, 401)
        self.assertEqual(self.api.get("/contas/0", headers=self.interno).status_code, 401)
