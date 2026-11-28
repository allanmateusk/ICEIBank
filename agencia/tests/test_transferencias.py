import asyncio
import os
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch
from fastapi import HTTPException
from src import estado
from src.esquemas import TransferenciaIn
from src.controllers.transferencias_controller import transferir, receber_credito
from src.controllers import transferencias_controller as controller
from src.controllers.historico_controller import historico
from src.services.registro_eventos import RegistroEventos
from src.services.relogio_vetorial import RelogioVetorial
from tests.rede_2pc import configurar


class BrokerFake:
    disponivel = True
    def __init__(self, erro=None):
        self.erro = erro
        self.mensagens = []

    async def publicar(self, rota, evento):
        self.mensagens.append((rota, evento))
        if self.erro:
            raise self.erro


class TransferenciasTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.requisicao = configurar(self, self.tmp.name)
        self.original = (estado.ID_AGENCIA, estado.registro, estado.relogio)
        self.env = os.environ.get("PASTA_DADOS")
        os.environ["PASTA_DADOS"] = self.tmp.name
        estado.ID_AGENCIA = 0
        estado.registro = RegistroEventos("agencia-0")
        estado.relogio = RelogioVetorial(0)
        estado.contas.clear()
        estado.transferencias.clear()
        estado.creditos_processados.clear()
        estado.contas.update({300: {"id": 300, "saldo": 100}, 303: {"id": 303, "saldo": 10}})

    def tearDown(self):
        estado.ID_AGENCIA, estado.registro, estado.relogio = self.original
        estado.contas.clear()
        estado.transferencias.clear()
        estado.creditos_processados.clear()
        if self.env is None:
            os.environ.pop("PASTA_DADOS", None)
        else:
            os.environ["PASTA_DADOS"] = self.env
        self.tmp.cleanup()

    def request(self):
        return self.requisicao

    async def test_local_e_repeticao(self):
        dados = TransferenciaIn(idOrigem=300, idDestino=303, valor=25)
        chave = str(uuid4())
        r = await transferir(dados, self.request(), chave)
        self.assertEqual(r["status"], "CONFIRMADA")
        await transferir(dados, self.request(), chave)
        self.assertEqual(estado.contas[300]["saldo"], 75)
        self.assertEqual(estado.contas[303]["saldo"], 35)
        with self.assertRaises(HTTPException) as erro:
            await transferir(TransferenciaIn(idOrigem=300, idDestino=303, valor=26), self.request(), chave)
        self.assertEqual(erro.exception.status_code, 409)

    async def test_saldo_concorrente(self):
        async def operar():
            try:
                return await transferir(TransferenciaIn(idOrigem=300, idDestino=303, valor=70), self.request(), None)
            except HTTPException as e:
                return e.status_code
        resultados = await asyncio.gather(operar(), operar())
        self.assertEqual(sum(isinstance(r, dict) for r in resultados), 1)
        self.assertEqual(estado.contas[300]["saldo"], 30)

    async def test_historico_local_separa_debito_e_credito(self):
        await transferir(TransferenciaIn(idOrigem=300, idDestino=303, valor=5), self.request(), None)
        self.assertEqual([e["tipo"] for e in historico(300)["eventos"]], ["TRANSFERENCIA_DEBITO"])
        self.assertEqual([e["tipo"] for e in historico(303)["eventos"]], ["TRANSFERENCIA_CREDITO"])

    async def test_abort_nao_publica_credito_e_retry_preserva_saldo(self):
        chave = str(uuid4())
        dados = TransferenciaIn(idOrigem=300, idDestino=301, valor=25)
        for _ in range(2):
            with self.assertRaises(HTTPException) as falha:
                await transferir(dados, self.request(), chave)
            self.assertEqual(falha.exception.status_code, 422)
        self.assertEqual(estado.contas[300]["saldo"], 100)
        self.assertEqual(estado.contas[300]["reservado"], 0)
        self.assertNotIn(chave, estado.outbox)

    async def test_cancelamento_da_votacao_termina_em_abort(self):
        dados = TransferenciaIn(idOrigem=300, idDestino=303, valor=20)
        chave = str(uuid4())
        with patch("src.services.coordenador.votar", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await transferir(dados, self.request(), chave)
        self.assertEqual(estado.coordenacoes[chave]["decisao"], "ABORT")
        self.assertEqual(estado.contas[300]["saldo"], 100)

    async def test_troca_de_lider_antes_do_primeiro_voto(self):
        dados = TransferenciaIn(idOrigem=300, idDestino=303, valor=20)
        chave = str(uuid4())
        estado.transferencias[chave] = {"pedido": dados.model_dump(), "coordenador": 0}
        for lider in (1, 0):
            self.request().app.state.bully.lider = lider
            with self.assertRaises(HTTPException) as e:
                await transferir(dados, self.request(), chave)
            self.assertEqual(e.exception.status_code, 422)
        self.assertNotIn(chave, estado.participacoes)
        self.assertEqual(estado.contas[300]["saldo"], 100)

    async def test_credito_reentregue_uma_vez(self):
        estado.ID_AGENCIA = 1
        estado.relogio = RelogioVetorial(1)
        estado.contas[301] = {"id": 301, "saldo": 10}
        mensagem = {"tipo": "CREDITAR", "versao": 1, "transferenciaId": str(uuid4()),
                    "idOrigem": 300, "idDestino": 301, "valor": 25,
                    "origemAgencia": 0, "destinoAgencia": 1, "vetorEnvio": [2, 0, 0]}
        receber_credito(mensagem)
        receber_credito(mensagem)
        mensagem["vetorEnvio"] = [8, 2, 0]
        receber_credito(mensagem)
        self.assertEqual(estado.relogio.vetor[0], 8)
        self.assertEqual(estado.contas[301]["saldo"], 35)
        mensagem["valor"] = 30
        with self.assertRaises(ValueError):
            receber_credito(mensagem)

    async def test_destino_ausente(self):
        estado.ID_AGENCIA = 1
        estado.relogio = RelogioVetorial(1)
        mensagem = {"tipo": "CREDITAR", "versao": 1, "transferenciaId": str(uuid4()),
                    "idOrigem": 300, "idDestino": 301, "valor": 25,
                    "origemAgencia": 0, "destinoAgencia": 1, "vetorEnvio": [2, 0, 0]}
        self.assertEqual(receber_credito(mensagem)["resultado"], "CREDITO_FALHOU")

    async def test_confirmacao_retentada_sem_novo_credito(self):
        estado.ID_AGENCIA = 1
        estado.relogio = RelogioVetorial(1)
        estado.contas[301] = {"id": 301, "saldo": 10}
        mensagem = {"tipo": "CREDITAR", "versao": 1, "transferenciaId": str(uuid4()),
                    "idOrigem": 300, "idDestino": 301, "valor": 25,
                    "origemAgencia": 0, "destinoAgencia": 1, "vetorEnvio": [2, 0, 0]}
        anterior = controller.broker_ativo
        broker = BrokerFake(TimeoutError())
        controller.broker_ativo = broker
        try:
            with self.assertRaises(TimeoutError):
                await controller.consumir(mensagem)
            broker.erro = None
            await controller.consumir(mensagem)
            self.assertEqual(estado.contas[301]["saldo"], 35)
            self.assertEqual(broker.mensagens[-1][0], "agencia.0.confirmar")
            self.assertEqual(broker.mensagens[-1][1]["resultado"], "CREDITO_APLICADO")
        finally:
            controller.broker_ativo = anterior
