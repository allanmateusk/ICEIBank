"""Pontos de queda reproduzíveis. O marcador sobrevive ao container."""
import os
from pathlib import Path

from .. import estado


def falhar(ponto, tid):
    if os.getenv("FALHA_2PC") != ponto:
        return
    pasta = Path(os.getenv("ESTADO_DIR") or Path(estado.registro.caminho_arquivo).parent)
    try:
        with (pasta / f"falha-{ponto}").open("x", encoding="utf-8") as arquivo:
            arquivo.write(tid)
            arquivo.flush()
            os.fsync(arquivo.fileno())
    except FileExistsError:
        return
    print(f"FALHA_INJETADA {ponto} txId={tid}", flush=True)
    os._exit(1)
