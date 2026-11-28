"""Importa o snapshot da Sprint 3 com a agência parada."""
import os
from . import banco


def main():
    agencia = int(os.environ["AGENCIA_ID"])
    caminho = banco.caminho_estado(agencia)
    if caminho.exists():
        raise SystemExit(f"Snapshot já existe em {caminho}.")
    banco.iniciar()
    try:
        if not banco.ativo():
            raise SystemExit("Configure DATABASE_URL para a importação.")
        dados = banco.carregar_legado(agencia)
        if dados is not None:
            banco.salvar_arquivo(caminho, dados)
            print(f"Agência {agencia}: {len(dados['contas'])} contas importadas.")
    finally:
        banco.fechar()


if __name__ == "__main__":
    main()
