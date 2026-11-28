"""Janelas de falha entre a decisão, o publish e a confirmação local."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src import estado
from src.services import coordenador, eventos_nuvem
from src.services.registro_eventos import RegistroEventos


class OutboxSnsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, ESTADO_DIR=temp.name, PASTA_DADOS=temp.name,
                         SNS_TOPIC_ARN="topico-teste", SQS_COMPROVANTES_ARN="")
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(estado._restaurar, estado._snapshot())
        for nome, valor in [("registro", RegistroEventos("agencia-teste")), ("reconciliacao_necessaria", False)]:
            p = patch.object(estado, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        self.arquivo = Path(temp.name) / f"estado-{estado.ID_AGENCIA}.json"
        estado._restaurar({"coordenacoes": {"abc": {"txId": "abc", "estado": "PREPARANDO",
                                                    "pedido": {"valor": 5}}}})
        with estado.transacao():
            pass

    def decidir(self):
        with estado.transacao():
            coordenador.gravar_decisao("abc", "COMMIT", [])

    def test_falha_ao_decidir_preserva_snapshot_anterior(self):
        anterior = self.arquivo.read_bytes()
        with patch("src.banco.os.replace", side_effect=OSError("disco")), self.assertRaises(OSError):
            self.decidir()
        self.assertEqual(self.arquivo.read_bytes(), anterior)
        self.assertEqual(estado.coordenacoes["abc"]["estado"], "PREPARANDO")
        self.assertEqual(estado.outbox_sns, {})

    def test_queda_apos_ack_reenvia_o_mesmo_evento(self):
        self.decidir()
        snapshot = json.loads(self.arquivo.read_text())
        self.assertEqual(snapshot["coordenacoes"]["abc"]["decisao"], "COMMIT")
        esperado = snapshot["outbox_sns"]["abc"]["evento"]
        sns = Mock()
        with patch("src.banco.os.replace", side_effect=OSError("disco")), self.assertRaises(OSError):
            eventos_nuvem.publicar_pendentes(sns)
        self.assertEqual(json.loads(self.arquivo.read_text()), snapshot)
        estado.reconciliacao_necessaria = False
        estado.carregar()
        eventos_nuvem.publicar_pendentes(sns)
        self.assertEqual([json.loads(c.kwargs["Message"]) for c in sns.publish.call_args_list], [esperado, esperado])
        self.assertEqual(json.loads(self.arquivo.read_text())["outbox_sns"], {})
