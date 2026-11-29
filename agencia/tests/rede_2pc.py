"""Cliente ASGI para testes locais que exercitam as mesmas rotas HTTP do Compose."""
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from src import estado
from src.main import app


def configurar(caso, pasta):
    caso.enterContext(patch.dict("os.environ", ESTADO_DIR=pasta, TOKEN_INTERNO="teste-interno"))
    caso.enterContext(patch.multiple(estado, coordenacoes={}, participacoes={}, historico_bancario=[]))
    cliente = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                headers={"x-token-interno": "teste-interno"})
    caso.addAsyncCleanup(cliente.aclose)
    lider = SimpleNamespace(lider=estado.ID_AGENCIA)
    caso.enterContext(patch.object(app.state, "bully", lider, create=True))
    caso.enterContext(patch.object(app.state, "cliente_2pc", cliente, create=True))
    return SimpleNamespace(state=SimpleNamespace(), app=app)
