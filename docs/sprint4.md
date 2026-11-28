# Sprint 4 · Semana 1

O Compose usa três volumes exclusivos para contas, reservas, votos, histórico, vetor e outbox AMQP. O PostgreSQL continua atendendo o cadastro e o login. A transferência pública ainda usa o fluxo da Sprint 3. Nesta semana a decisão chega por uma chamada interna ao participante.

### Instalação nova

Na raiz, configure um segredo aleatório compartilhado na chave `TOKEN_INTERNO` do arquivo local `.env`. Para a primeira configuração em PowerShell:

```powershell
if (!(Test-Path .env)) {
    $segredo = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
    Set-Content .env "TOKEN_INTERNO=$segredo"
}
docker compose up -d --build --wait
docker compose ps
```

Fora do Compose, use o mesmo `TOKEN_INTERNO` nas três agências. Defina `ESTADO_DIR` e `PASTA_DADOS` por agência para armazenar snapshot e logs. Execute um processo Uvicorn por agência. Com apenas `DATABASE_URL`, o backend ainda aceita o armazenamento PostgreSQL da Sprint 3.

### Atualização de uma instalação da Sprint 3

Conserve o nome do projeto Compose para usar o mesmo volume PostgreSQL. Com as três agências antigas paradas, mantenha o PostgreSQL disponível e execute na raiz:

```powershell
docker compose stop agencia-0 agencia-1 agencia-2
docker compose up -d --wait postgres
docker compose build agencia-0 agencia-1 agencia-2
foreach ($id in 0..2) {
    docker compose run --rm --no-deps "agencia-$id" python -m src.migrar_estado
    if ($LASTEXITCODE -ne 0) { throw "Falha na importação da agência $id" }
}
```

O importador copia o snapshot completo da agência, incluindo o histórico bancário e a outbox pendente. Recusa sobrescrever um arquivo já existente. Confira o número de contas importadas. Se a instalação usa os antigos logs em `agencia/data/compose`, copie também o arquivo `eventos-agencia-N.jsonl` de cada agência para `/app/data` do seu volume antes da partida, para preservar o histórico de eleição. Por exemplo, execute para cada arquivo existente:

```powershell
foreach ($id in 0..2) {
    $nome = "eventos-agencia-$id.jsonl"
    if (Test-Path "agencia/data/compose/$nome") {
        docker compose run --rm --no-deps -v "./agencia/data/compose:/legado:ro" "agencia-$id" cp -n "/legado/$nome" "/app/data/$nome"
        if ($LASTEXITCODE -ne 0) { throw "Falha na cópia de $nome" }
    }
}
docker compose up -d --wait
```

Confira saldos e históricos com JWT. O arquivo JSON passa a ser a fonte de verdade do estado bancário. A remoção dos volumes apaga os dados da nova instalação.

### Verificação

Com PostgreSQL e RabbitMQ do Compose ativos, em `agencia/` execute `uv run --frozen python -m unittest discover -s tests -v`. O teste de integração inicia três processos isolados e usa schema e vhost exclusivos. `tests/test_participante.py` cobre reservas concorrentes, reinício, falha de escrita, duplicatas, autorização e saque offline.

`POST /2pc/preparar` recebe, por exemplo, `{"txId":"teste-1","coordenador":2,"operacao":{"tipo":"DEBITO","idConta":0,"valor":80}}`. Crie previamente a conta 0 com saldo 100. Envie o cabeçalho `x-token-interno`. Consulte a conta com JWT e confira saldo 100, reservado 80 e disponível 20. Recrie apenas a agência 0 com `docker compose up -d --no-deps --force-recreate --wait agencia-0` e consulte novamente. Para liberar a reserva, envie `{"txId":"teste-1","decisao":"ABORT"}` a `POST /2pc/decidir` com o token interno. Uma repetição da decisão mantém o saldo.
