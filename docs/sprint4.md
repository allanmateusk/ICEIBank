# Sprint 4 · Guia de execução

## Semana 1

O Compose usa três volumes exclusivos para contas, reservas, votos, histórico, vetor e outbox AMQP. O PostgreSQL continua atendendo o cadastro e o login. Na semana 1, a decisão era enviada manualmente ao participante. A semana 2 integra as duas fases à transferência pública.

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

## Semana 2

Com as agências ativas, obtenha um JWT e envie `POST /transferencias` com `idOrigem`, `idDestino` e `valor`. Use um UUID no cabeçalho `Idempotency-Key` para recuperar o resultado mesmo se a resposta se perder. O COMMIT retorna 200, o ABORT retorna 422 e um resultado incerto pode retornar 503. Consulte `GET /transferencias/{txId}` com o JWT. Repita a mesma chave e o mesmo corpo se precisar reenviar.

Da raiz, `node --env-file=.env agencia/transacoes.js` consulta as três agências. Um UUID opcional filtra a saída. Durante o bloqueio, o script identifica a agência sem resposta e ainda mostra o estado das demais.

Para repetir os cinco cenários no Windows, libere as portas do Compose e rode na raiz em PowerShell:

```powershell
$env:PYTHONUTF8 = "1"
agencia/.venv/Scripts/python.exe -u scripts/falhas-semana2.py
```

O ensaio cria seu próprio projeto Compose, configura as falhas por agência e usa `restart: no` somente para a líder no cenário 5. Ao terminar, desliga o projeto de teste e conserva os volumes. O marcador de cada ponto impede quedas repetidas após o reinício. A decisão pode chegar por reentrega da líder ou pela consulta periódica do participante, dependendo de qual chamada chegar primeiro.

### Validação da semana 2

Os cinco cenários foram executados duas vezes, na mesma sequência, em projetos Compose distintos. Em ambas as execuções as decisões finais foram ABORT, ABORT, ABORT, COMMIT e ABORT. A suíte do backend passou em 60 testes, incluindo novas transferências sob a líder 1 após parar a líder 2. O frontend passou em lint, build e no teste de ponta a ponta no Edge. Os 15 testes Flutter incluíram uma resposta 503 seguida de reenvio da mesma operação e 422 definitivo.

Os testes da Sprint 3 que esperavam crédito posterior via RabbitMQ após um destino indisponível foram adaptados à regra de ABORT do 2PC. O backend continua testando a deduplicação de créditos AMQP antigos e a reentrega das confirmações legadas.

## Semana 3 · Comprovantes e recuperação da publicação

A configuração testada usa o LocalStack Community 4.14.0 e runtimes Lambda Python 3.12 iniciados pelo Docker Desktop. A porta 4566 está publicada no loopback. As credenciais AWS do Compose são fictícias. O token interno das agências pertence ao arquivo local `.env`. O token opcional do LocalStack é lido da mesma forma e entregue somente ao container do emulador. Outras versões ou modalidades de licença podem exigir autenticação. [Planos do LocalStack](https://www.localstack.cloud/pricing)

Depois de configurar o segredo da semana 1, execute na raiz. O nome do projeto abaixo identifica os volumes do ensaio. Ao retomar outra instalação, preserve o nome utilizado nela.

```powershell
docker compose -p icei-semana3 up -d --build --wait
Invoke-RestMethod http://127.0.0.1:4566/_localstack/init/ready
docker compose -p icei-semana3 ps
```

Aguarde o script `10-iceibank.sh` aparecer como `SUCCESSFUL`. Ele provisiona o tópico SNS, a fila SQS e sua assinatura, as duas funções, o mapeamento da fila, a tabela, o bucket, as permissões e o estágio `local` do API Gateway. O Docker precisa acessar a imagem de runtime na primeira invocação. As agências podem iniciar e aceitar transferências durante essa preparação.

Envie a transferência pela API bancária com JWT e guarde o UUID de `Idempotency-Key`. A resposta bancária reflete a decisão do 2PC. O comprovante fica disponível após o consumo da fila, inclusive para ABORT. Para consultar pelo identificador devolvido:

```powershell
$apiId = docker compose -p icei-semana3 exec -T localstack awslocal apigateway get-rest-apis --query "items[?name=='iceibank-comprovantes'].id | [0]" --output text
$txId = Read-Host "txId da transferência"
Invoke-RestMethod "http://127.0.0.1:4566/_aws/execute-api/$apiId/local/comprovantes/$txId"
docker compose -p icei-semana3 exec -T localstack awslocal s3 ls s3://iceibank-comprovantes/comprovantes/
```

A consulta local pelo UUID dispensa autenticação. Em uma implantação bancária, a API teria de verificar a identidade e o direito de acesso à transferência. O endpoint bancário com JWT continua consultável em `GET /transferencias/{txId}`.

### Reproduzir o ensaio

Use o projeto exclusivo de teste iniciado acima, com as portas 4000–4002 e 4566. O ensaio cria contas de teste, interrompe o LocalStack e reinicia agências desse projeto. Nesta configuração, o reinício do LocalStack recria os recursos e descarta o conteúdo anterior de S3, SQS e DynamoDB. Os volumes bancários persistem. Uma mensagem ainda guardada na outbox volta a ser publicada quando a assinatura SNS estiver pronta. Um comprovante já entregue precisa de um backup do armazenamento para sobreviver à perda do próprio emulador.

```powershell
uv sync --project agencia --frozen
$env:PYTHONUTF8 = "1"
agencia/.venv/Scripts/python.exe -u scripts/comprovantes-semana3.py --projeto icei-semana3
```

O script verifica as respostas bancárias 200, 422 e 503, os objetos e índices por UUID, as consultas 200 e 404, reentrega de lote, reservas, saldos e a pendência no volume antes e depois de religar os serviços. [Execução registrada](../evidencias/sprint4/nuvem-semana3.txt)
