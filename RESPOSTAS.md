# RESPOSTAS - Sprint 1: ICEIBank

**Alunos:** Lara Carvalho · Allan Mateus
**Linguagem escolhida:** Python (FastAPI) - mantida do Sprint 1 ao 4.

---

## Funcionalidade adicional (seção 2.1)

**Funcionalidade escolhida:** Histórico de transações por conta.

**O que faz:** novo endpoint `GET /contas/{id}/historico?limite=N` (protegido por
JWT). Lê o log de eventos da agência (`data/eventos-agencia-<id>.jsonl`), filtra
os eventos que envolvem aquela conta - olhando os campos `id`, `idConta`,
`idOrigem` e `idDestino` dentro de `detalhes` -, ordena por timestamp de Lamport
e devolve os `N` mais recentes (padrão 20, teto 500). A resposta traz
`total` (quantos eventos a conta tem no total) e a lista `eventos`. Cobre
criação, depósitos, saques e as duas pontas de transferência (débito, crédito,
crédito remoto e falha). Conta inexistente na agência → 404; `limite` fora de
1..500 → 422.

Código: `agencia/src/controllers/historico_controller.py` +
rota em `agencia/src/rotas.py`.

**Por que escolhemos:** é comportamento novo e observável (um endpoint que não
existia, com regra própria e parâmetro de consulta), encaixa direto no que o
sprint já produz (o log de eventos com Lamport) e é a base natural de um extrato
bancário - algo que os próximos sprints vão reaproveitar. Também exercita a
leitura do mesmo log que o `mesclar_logs.py` usa, reforçando a Parte E.

**Evidência:** `evidencias/sprint1/funcionalidade-adicional.png`
(gerar com `evidencias/sprint1/demos/08-historico.sh`).

---

## Parte B - Relógio de Lamport (seção 6.4)

**1. Por que o relógio de Lamport usa `max(contador_local, timestampRecebido) + 1`
ao receber uma mensagem, em vez de adotar o timestamp recebido diretamente?**

Porque o relógio precisa satisfazer duas propriedades ao mesmo tempo, e adotar o
timestamp recebido "cru" quebra pelo menos uma delas:

- **Monotonicidade (nunca retroceder).** Se o timestamp recebido for *menor* que
  o contador local (a outra agência estava atrasada), adotá-lo faria o relógio
  andar para trás. Eventos futuros ganhariam timestamps menores que eventos
  passados, e poderiam surgir timestamps repetidos. O `max` garante que o
  contador fica **pelo menos igual** ao que já era.
- **Causalidade estrita entre envio e recebimento.** O evento "receber" acontece
  *depois* do evento "enviar" da outra agência. Se adotássemos o timestamp
  recebido diretamente (caso ele fosse maior), "receber" ficaria com o **mesmo**
  valor de "enviar", sugerindo simultaneidade. O `+ 1` força
  `ts(enviar) < ts(receber)` e também `ts(último evento local) < ts(receber)`,
  preservando a relação "aconteceu antes".

Em resumo: `max(...)` impede retrocesso; `+ 1` garante que o recebimento é
estritamente posterior tanto ao último evento local quanto ao envio remoto.

**2. Se a Agência 0 está no evento de contador 10 e recebe uma mensagem com
timestamp 3 (de uma agência mais "atrasada"), qual o novo valor do contador da
Agência 0? O que isso implica sobre agências que processam muitos eventos
rapidamente versus agências mais lentas?**

`max(10, 3) + 1 = **11**`. A mensagem "atrasada" não puxa o relógio da Agência 0
para trás; ela apenas continua avançando (10 → 11). Isso está verificado em
`agencia/verificar_lamport.py` (`cenario_pergunta_6_4_2`).

Implicações:

- O relógio de cada agência avança no ritmo dos **próprios** eventos. Uma agência
  que processa muita coisa terá contador alto; uma agência ociosa terá contador
  baixo.
- Quando a agência lenta manda mensagem para a rápida, quase nada muda (a rápida
  já está à frente, faz só `+1`). Quando a rápida manda para a lenta, a lenta
  **salta** para perto do valor da rápida.
- Logo, o valor de Lamport **não** mede "quantidade de trabalho" nem "tempo", e a
  diferença numérica entre dois timestamps não significa nada além de ordem. Só a
  ordem relativa importa - e, mesmo assim, apenas para eventos causalmente
  ligados.

---

## Parte D - Transferências (seção 8.3)

**1. No trecho `agenciaDestino === idAgencia`, por que a transferência local não
precisa da lógica de `aoEnviar()`/`aoReceber()` do relógio de Lamport, enquanto a
transferência entre agências precisa?**

As regras 2 e 3 de Lamport (`ao_enviar` / `ao_receber`) só existem para ordenar
um evento de **um processo** em relação a um evento de **outro processo** - ou
seja, quando há troca de mensagem entre processos que têm contadores
independentes.

- **Transferência local:** débito e crédito acontecem no **mesmo processo** (a
  mesma agência, o mesmo contador). São dois eventos locais consecutivos -
  `evento_local()` para o débito, `evento_local()` para o crédito. O próprio
  incremento sequencial já garante `ts(débito) < ts(crédito)`. Nenhuma mensagem
  cruza a fronteira de processo, então não há timestamp externo para reconciliar.
- **Transferência entre agências:** o crédito acontece em **outro processo**, com
  outro contador que evoluiu de forma independente. A origem chama `ao_enviar()`
  (regra 2) para carimbar a mensagem com seu contador; o destino chama
  `ao_receber(ts)` (regra 3): `max(contador_local, ts) + 1`. Sem isso, o crédito
  remoto poderia ganhar um timestamp **menor** que o do débito que o causou,
  quebrando a relação causal "o débito aconteceu antes do crédito".

Isto aparece no `demos/02-transferencia-entre-agencias.sh`: a Ag0 debita em
`ts=2` e envia com `ts=3`; a Ag1, que estava em `ts=1`, recebe e registra o
crédito remoto em `ts = max(1, 3) + 1 = 4`.

**2. Reproduza a falha conhecida e observe o saldo da conta de origem depois do
erro. Ele foi revertido? O que isso significa em termos de consistência do
sistema bancário?**

**Não foi revertido.** No teste (`demos/03-falha-conhecida.sh`), a conta 0 foi de
**100 para 75** e ficou em 75, mesmo com a transferência retornando **HTTP 502** e
a conta 1 nunca tendo sido creditada. Os R$ 25 "desapareceram": não estão mais na
origem e nunca chegaram ao destino.

Em termos de consistência, o sistema violou:

- a **atomicidade** da operação (uma transferência deveria ser tudo-ou-nada);
- a **conservação do dinheiro total** - invariante do domínio bancário: numa
  transferência, a soma dos saldos deveria permanecer constante.

O sistema não corrompeu **silenciosamente** - ele gravou o evento
`TRANSFERENCIA_FALHOU` no log -, mas **registrar não é reparar**. Esse é
exatamente o problema que o Sprint 4 resolve.

**3. Pensando à frente para o Sprint 4: cite, em alto nível, duas formas
possíveis de corrigir esse problema.**

1. **Commit em duas fases (2PC).** Um coordenador (a agência de origem ou um
   serviço à parte) primeiro pergunta a todas as partes se conseguem executar
   (fase *prepare*): a origem **reserva** os R$ 25 sem efetivar, o destino
   confirma que a conta existe e pode receber. Só se **todas** responderem "sim"
   o coordenador manda *commit* e cada parte efetiva; se qualquer uma falhar ou
   não responder, manda *abort* e todas desfazem. O débito só se torna definitivo
   quando o crédito já está garantido.
2. **Saga com compensação.** A transferência vira uma sequência de passos locais,
   cada um com uma ação compensatória. Passo 1: debitar a origem (compensação:
   creditar de volta). Passo 2: creditar o destino. Se o passo 2 falhar, a saga
   dispara a compensação do passo 1 (estorna o débito), devolvendo o sistema a um
   estado consistente. Não dá isolamento como o 2PC, mas não trava recursos
   esperando e tolera melhor agências lentas ou instáveis.

*(Variante mais simples: tornar `creditar-remoto` idempotente e a origem
re-tentar em background até receber o ACK do destino, mantendo o débito como
"pendente" e só o consolidando depois - na prática, uma Saga com retry.)*

---

## Parte E - Linha do tempo unificada (seção 10.3)

**1. O relógio de Lamport garante que, se A aconteceu antes de B causalmente,
`timestamp(A) < timestamp(B)`. Ele não garante a volta. O que isso significa na
prática quando você vê dois eventos com timestamps diferentes na linha do tempo,
mas sem saber se um realmente influenciou o outro?**

Significa que a ordem numérica dos timestamps **não é prova de causalidade**.
Vendo `ts(A) < ts(B)`, há duas situações que o relógio de Lamport **não
distingue**:

- A de fato aconteceu antes de B e pode tê-lo influenciado (relação causal); ou
- A e B são **concorrentes** (nenhum influenciou o outro), e o `<` é só efeito de
  como os contadores avançaram - se as mensagens tivessem trafegado noutra ordem,
  esse `<` poderia até se inverter.

Ou seja, `ts(A) < ts(B)` autoriza dizer "B não aconteceu-antes de A", mas **não**
autoriza dizer "A causou B". Para eventos sem ligação causal, quem ficou com o
número menor é arbitrário.

**2. O relógio de Lamport, sozinho, seria suficiente para um sistema que precisa
distinguir com certeza "A e B são concorrentes" de "A aconteceu antes de B"? Por
que isso motiva o relógio vetorial do Sprint 2?**

Não seria suficiente. Com **um único inteiro por processo**, dado `ts(A) < ts(B)`
não há como saber se existe um caminho causal de A até B ou se são concorrentes;
e um empate `ts(A) == ts(B)` entre processos diferentes indica concorrência, mas
a **ausência** de empate não indica causalidade. O relógio de Lamport comprime
todo o histórico causal num número e **perde informação**.

O **relógio vetorial** guarda um contador por processo (um vetor). Comparando os
vetores de A e B decide-se com exatidão: se `V(A) < V(B)` em todas as
componentes, então A → B (causal); se nem `V(A) ≤ V(B)` nem `V(B) ≤ V(A)`, então
A e B são concorrentes. É essa capacidade de **detectar concorrência com
certeza** que o Sprint 2 acrescenta.

**Observação do passo 3 da tarefa (execução de `demos/04-linha-do-tempo.sh`):**

A linha do tempo mesclada trouxe vários timestamps de Lamport repetidos, vindos
de agências diferentes (os valores de `horaParede` abaixo variam a cada
execução - estes são de uma execução real):

| Lamport | Eventos (agências diferentes) | Relação |
|---|---|---|
| 1 | `CRIAR_CONTA` em agencia-0, agencia-1 e agencia-2 | concorrentes |
| 2 | `DEPOSITO` em agencia-0, agencia-1 e agencia-2 | concorrentes |
| 3 | `TRANSFERENCIA_DEBITO` (agencia-0) e `SAQUE` (agencia-2) | concorrentes |

Nenhum desses pares é causalmente relacionado: criar a conta 1 na agencia-1 não
depende de criar a conta 0 na agencia-0, o saque na agencia-2 não depende do
débito na agencia-0. São operações independentes que por acaso caíram no mesmo
ponto do contador de cada agência.

**A ordem por `horaParede` NÃO coincide com a ordem da linha do tempo:**

- No `[Lamport 3]`, o `TRANSFERENCIA_DEBITO` da agencia-0 tem `horaParede`
  `...930780` e o `SAQUE` da agencia-2 tem `...950166`: os dois compartilham o
  timestamp de Lamport 3, mesmo tendo acontecido em instantes físicos
  diferentes - são concorrentes.
- O evento `[Lamport 5]` (`TRANSFERENCIA_CREDITO_REMOTO` na agencia-1,
  `horaParede ...943366`) aparece na lista **depois** do `[Lamport 3]` `SAQUE` da
  agencia-2 (`horaParede ...950166`), mas pelo relógio **físico** o evento de
  Lamport 5 aconteceu **antes**. Isso **não é um erro**: os dois são
  concorrentes, então nenhuma das duas ordens é "a certa". O relógio de Lamport
  só se compromete a respeitar a ordem de eventos **causalmente ligados** - por
  exemplo, o `TRANSFERENCIA_DEBITO` de Lamport 3 (agencia-0) vem antes do
  `TRANSFERENCIA_CREDITO_REMOTO` de Lamport 5 (agencia-1), que é o seu efeito
  direto.

---

## Parte F - Autenticação JWT (seção 11.3)

### Justificativas de design

**Formato das credenciais escolhido e por quê:**

**Usuário + senha** (os integrantes: `lara` e `allan`). É o modelo mais familiar
e suficiente para o escopo. Como não há cadastro nem banco de dados neste sprint,
o store de usuários é fixo em memória (`agencia/src/seguranca.py`), mas as senhas
**não** ficam em texto puro: cada uma é guardada como hash
**PBKDF2-HMAC-SHA256** com 200 000 iterações e um **salt aleatório por usuário**,
e a verificação usa comparação em tempo constante (`hmac.compare_digest`).
Usuário inexistente ainda gasta o tempo de um hash, para não virar um oráculo de
timing. Em produção, esse store viria de um banco e o algoritmo seria bcrypt ou
argon2.

Não escolhemos "id de conta + senha" porque um mesmo aluno pode ter várias
contas (inclusive em agências diferentes): quem se autentica é a **pessoa**, não
a conta.

**A chamada interna agência-a-agência (`creditar-remoto`) carrega token ou é
tratada de forma diferente? Justificativa:**

É tratada **de forma diferente**. O endpoint `creditar-remoto` exige um JWT de
**escopo `"interno"`**, emitido pela própria agência de origem
(`sub = "agencia-<id>"`), com validade curta (30 s) e assinado com o mesmo
segredo. A dependency `requer_token_interno` rejeita (403) um token de usuário
comum nesse endpoint.

Não repassamos o token do usuário final por três motivos:

1. A chamada é **máquina-a-máquina**; não há um "usuário" a ser representado ali
   - quem age é a agência.
2. Repassar o token do usuário **espalharia a credencial** dele para além do
   necessário (mais superfície de vazamento) e **acoplaria** o sucesso de uma
   operação interna ao tempo de vida da sessão do usuário (o token poderia
   expirar no meio de uma transferência multi-salto).
3. Um escopo dedicado deixa a **fronteira de confiança explícita**: o
   `creditar-remoto` sabe que só aceita chamadas de outra agência.

Alternativa também aceitável: deixar `creditar-remoto` sem autenticação,
assumindo que as agências ficam numa rede isolada. Preferimos a autenticação
explícita para não depender dessa suposição de topologia.

### Questões

**1. Qual a diferença entre autenticação e autorização? Sua implementação
verifica só uma das duas, ou as duas? Um usuário autenticado consegue sacar de
uma conta que não é dele?**

**Autenticação** é provar *quem você é* (aqui: apresentar usuário + senha no
`/auth/login` e receber um token; depois, cada requisição prova a identidade pela
assinatura do token). **Autorização** é decidir se essa identidade *pode* fazer
aquela ação sobre aquele recurso.

Nossa implementação faz **essencialmente só autenticação**: qualquer token
válido pode operar qualquer conta da agência. Não há vínculo entre o `sub` do
token e o dono da conta. Então **sim** - um usuário autenticado (ex.: `allan`)
consegue sacar da conta da `lara`, porque não existe checagem de autorização por
recurso. A única exceção de "autorização" na implementação é o `creditar-remoto`,
que exige escopo `interno`. Corrigir o resto exigiria guardar o dono de cada
conta e comparar com o `sub` do token antes de cada operação (fica como melhoria
futura).

**2. Por que o servidor não precisa consultar um banco de dados para validar a
assinatura de um JWT a cada requisição? O que isso implica sobre escalabilidade
comparado a guardar sessões em memória?**

O JWT é **autocontido e assinado**. A assinatura HS256 é
`HMAC-SHA256(header + "." + payload, segredo)`. Para validar, o servidor
**recomputa** o HMAC com o segredo que só ele conhece e compara; se bater, o
conteúdo não foi adulterado e veio de quem tem o segredo. Os dados de identidade
(`sub`, `exp`) já estão dentro do token. Nada disso precisa de I/O - é só CPU.

Implicação: **estado zero de sessão no servidor**. Qualquer instância de qualquer
agência valida qualquer token sem coordenação e sem consultar um store
compartilhado. Escala horizontalmente "de graça" e não tem o gargalo nem o ponto
único de falha de um store de sessões. O preço: não dá para **revogar** um token
antes de ele expirar (com sessão em memória, bastaria apagar a entrada). Por isso
a expiração curta importa.

**3. O que aconteceria com a segurança do sistema se a chave secreta usada para
assinar o JWT vazasse?**

Quem tiver o segredo pode **forjar tokens válidos arbitrários**: escolher
qualquer `sub`, qualquer `escopo` (inclusive `interno`) e qualquer `exp` no
futuro. O servidor aceitaria todos como legítimos, porque a única verificação é
"a assinatura bate com o segredo". Na prática, o atacante se autentica como
qualquer usuário e chama qualquer rota protegida - inclusive o `creditar-remoto`
entre agências - e não há como distinguir o token forjado de um real.

Mitigação: rotacionar o segredo imediatamente (isso invalida **todos** os tokens
em circulação, inclusive os legítimos), manter segredos diferentes por ambiente,
guardá-los fora do código (variável de ambiente / cofre de segredos, nunca
commitados) e, idealmente, suportar rotação de chaves com `kid` no cabeçalho do
token.

---

## Parte G - Frontend (seção 12.3)

### Justificativas de design

**Framework escolhido e forma de guardar o token:**

**React + Vite** (JavaScript puro, sem TypeScript). Motivos: é o stack de
frontend mais usado como referência, o Vite dá servidor de desenvolvimento
rápido e build sem configuração, e ficar em JS puro reduz o número de peças para
um sprint. O app é montado em `src/main.jsx`; a árvore fica em `src/App.jsx`.

**Token guardado no `localStorage`** (chave `iceibank.token`). Vantagens: simples
e sobrevive a recarregar a página (o app já inicia autenticado se houver token).
Como enviamos o token no cabeçalho `Authorization` (e não em cookie), não há
exposição automática a CSRF. O risco conhecido do `localStorage` é um XSS
conseguir ler o token; mitigamos mantendo a expiração curta (30 min) e não
injetando HTML de terceiros. `sessionStorage` seria a alternativa se quiséssemos
que a sessão sumisse ao fechar a aba. A agência selecionada também é persistida
(`iceibank.agencia`).

### Questões

**1. Como o frontend "lembra" de reenviar o token em cada requisição depois do
login? Descreva o mecanismo implementado.**

No login bem-sucedido, o `access_token` devolvido por `/auth/login` é salvo no
`localStorage` (`setToken()` em `src/api/cliente.js`). **Toda** requisição à API
passa por uma única função, `requisitar()`, no mesmo arquivo - nenhum componente
chama `fetch` diretamente. Antes de cada `fetch`, `requisitar()` lê o token do
`localStorage` e adiciona o cabeçalho `Authorization: Bearer <token>`. Assim o
reenvio é automático e centralizado num só ponto, e o token sobrevive a um
reload da página.

**2. Se o token expirar enquanto alguém está usando o frontend no meio de uma
operação, o que acontece na sua implementação? A interface avisa a pessoa?**

A `requisitar()` inspeciona o status da resposta. Ao receber **401**, ela: (1)
apaga o token do `localStorage`; (2) lança um erro do tipo `SessaoExpirada` com
a mensagem vinda da API ("Token expirado."). No `App.jsx`, o wrapper
`executar()` reconhece esse tipo específico, volta o estado para
não-autenticado (a tela de login reaparece) e mostra a mensagem no **banner
vermelho** no topo. Ou seja, **a interface avisa explicitamente** - a pessoa vê
"Token expirado." / "Sua sessão expirou. Entre novamente." e volta ao login, em
vez de só um erro no console.

**3. Esta unidade trata de arquitetura MVC. No seu frontend, onde fica o "M"
(Model), o "V" (View) e o "C" (Controller)?**

- **Model - `src/api/`.** `cliente.js` (infra HTTP: injeta o token, trata 401,
  converte resposta != 2xx em `ErroApi`/`SessaoExpirada`, guarda token e agência
  no `localStorage`), `auth.js` (login) e `contas.js` (`consultarSaldo`,
  `depositar`, `sacar`, `transferir`, `criarConta`, `agenciaDaConta`). É onde
  mora "o que o sistema faz" e o acesso ao estado persistido.
- **View - `src/componentes/`.** `Login`, `FormCriarConta`, `ConsultaSaldo`,
  `FormValor` (reusado em Depósito e Saque), `FormTransferencia`, `Mensagem`.
  Componentes de apresentação: renderizam, capturam entrada, recebem tudo por
  props e avisam o pai por callbacks; não sabem como a API funciona.
- **Controller - `src/App.jsx`.** Guarda o estado da tela (autenticado, agência,
  conta consultada, mensagem, "ocupado"), liga os eventos da View às funções do
  Model (`aoEntrar`, `aoConsultar`, `aoDepositar`, `aoSacar`, `aoTransferir`) e
  decide o que exibir (login ou painel). O wrapper `executar()` concentra o
  fluxo comum: marca "ocupado", chama o Model e transforma sucesso/erro em
  mensagem visível.

A separação é razoavelmente clara. Onde ela "mistura" mais é o próprio
`App.jsx`, que acumula o papel de Controller e de container da View - comum em
apps React pequenos. Dava para extrair um hook `useSessao()` para isolar melhor
a lógica de autenticação.


---

## Sprint 2 — trabalho individual

As respostas das seções 6.4, 7.5 e 8.3, a confirmação de crédito e os testes observados estão em [docs/sprint2.md](docs/sprint2.md). O conteúdo acima preserva a documentação técnica da base sprint1.

## Sprint 3 — observações da implementação

As agências usam Bully: uma eleição consulta IDs superiores; se nenhum deles
responder, a própria agência anuncia a liderança. As seguidoras monitoram a
líder por HTTP e, após falhas sucessivas, iniciam outra eleição. A agência de
maior ID que retorna também inicia eleição. O histórico apresenta a hora de
parede para leitura e identifica a sessão e o vetor de cada evento; essa ordem
de exibição não prova causalidade entre agências.

O aplicativo guarda no SQLite o saldo confirmado e as operações pendentes.
O saldo estimado inclui operações ainda não enviadas e fica indisponível quando
há um envio com resultado incerto. Cada operação tem UUID persistente; uma versão de conta divergente
ou uma sessão de servidor diferente retorna 409 e bloqueia a fila da conta
para revisão. A transferência remota ainda precisa ser acompanhada até o
resultado do crédito no RabbitMQ. Com Postgres ativo, contas e deduplicação
persistem; um pedido sem resposta ainda exige consulta ou repetição com o mesmo
UUID, sem assumir que já foi ou não aplicado.

**Funcionalidade adicional:** o painel de diagnóstico consulta as três agências,
mostra a disponibilidade e a latência observadas e alerta quando suas respostas
indicam líderes diferentes. Mais detalhes e instruções de teste estão em
[docs/sprint3.md](docs/sprint3.md).

### 5.5 — Eleição

1. O Bully usa o maior ID como prioridade: cada participante consulta os IDs
   superiores e se declara líder quando nenhum responde. Uma regra invertida
   também poderia eleger uma única líder se todas as agências a seguissem;
   seria outra convenção de prioridade.
2. Declarações transitórias podem ocorrer porque as agências sobem em tempos
   diferentes e nem todas estão acessíveis imediatamente. Os logs desta
   execução mostram a agência 2 se declarando líder mais de uma vez; isso não
   implica que a liderança tenha mudado de mãos. A convergência após a rede
   estabilizar é o comportamento a verificar.
3. As rotas Bully não autenticam chamadas entre agências. No ambiente local
   acadêmico a exposição é limitada, mas numa rede acessível permitiria
   eleições indevidas e negação de serviço. Um ambiente real precisaria de
   autenticação entre serviços e restrições de rede.

### 6.4 — Heartbeat

1. Intervalos curtos detectam falhas mais depressa, mas fazem mais chamadas e
   podem aumentar falsas suspeitas; intervalos longos reduzem tráfego ao custo
   de demorar para detectar uma queda. A implementação usa dois segundos por
   padrão e exige duas falhas consecutivas para a seguidora iniciar eleição.
2. O retorno de um ID superior pode provocar nova troca de liderança. Isso
   mantém a prioridade do Bully, mas em sistemas reais pode interromper tarefas
   em andamento; seria necessário coordenar essas tarefas e evitar efeitos
   duplicados. Neste projeto a liderança é informativa.
3. Uma rede lenta pode provocar suspeitas falsas e líderes temporariamente
   divergentes. Timeout não prova que o processo caiu; depois da comunicação
   voltar, as agências tentam reconvergir.

### 7.3 — Observação

Na demonstração isolada de 15/11, por volta de 19:12 no horário local,
a agência 0 registrou que se elegeu e, em seguida, atualizou sua líder de 0
para 2. Houve, portanto, **uma mudança observada pela agência 0** nessa
subida. No reinício seguinte, as três agências convergiram para a líder 2,
como mostra `evidencias/sprint3/eleicao-inicial.png`. A ordem de hora de
parede entre processos não prova uma ordem causal global. As eleições custam
requisições, gravações e tempo de estabilização, e outra ordem de inicialização
pode produzir uma contagem diferente.

### 8.3 — Aplicativo

1. O app consulta o painel a cada cinco segundos. Um intervalo menor reage mais
   rápido, porém consome mais rede e bateria.
2. Quando respostas acessíveis divergem, o painel indica divergência em vez de
   apresentar um consenso inexistente. Pode ser transitório, mas uma partição
   prolongada exige atenção; não se pode garantir que a próxima consulta cure.
3. Ambos reaproveitam o contrato REST, JWT e operações bancárias. O mobile
   acrescenta armazenamento local, conectividade, sincronização e tratamento do
   ciclo de vida. O código da interface não é compartilhado com React.

### 9.6 — Sincronização no backend

1. O vetor detecta avanço causal mesmo quando operações diferentes deixam o
   saldo final igual; comparar apenas o saldo perderia essa informação.
2. O contrato do roteiro compara o vetor da agência inteira, então eventos de
   outra conta também podem gerar conflito. Para maior precisão, seria necessário
   manter e atualizar uma versão por conta; a rota usada pelo app adota essa
   alternativa e também verifica a sessão do servidor.
3. Ao receber 409, o app mostra o estado informado pelo servidor e bloqueia a
   fila da conta para revisão. Não reaplica automaticamente uma decisão tomada
   com dados antigos; a pessoa pode descartar a operação e decidir novamente.

### 10.3 — Offline-first

1. Foi usado SQLite via `sqflite`, por oferecer armazenamento estruturado e
   transações para a fila. Hive seria uma alternativa de chave e valor; arquivos
   simples exigiriam mais cuidado com alterações parciais e consulta da fila.
2. O tratamento implementado apresenta o conflito e o saldo atual recebido,
   bloqueando operações posteriores da conta até revisão. Esse comportamento
   foi verificado em Android físico com SQLite e backend reais, inclusive o 409.
   Nesse teste a rede foi simulada no cliente e o SQLite foi reaberto sem matar
   o processo Android; a demonstração de desligar a rede do aparelho e reiniciar
   o processo ainda precisa ser feita.
3. Uma UI otimista pode sugerir dinheiro disponível antes de a operação ser
   confirmada, ou apresentar saldo que depois conflita. O app distingue saldo
   estimado de confirmado, preserva UUIDs e deixa o resultado incerto visível;
   o servidor continua validando saldo e versão.

**Uso de IA:** houve apoio de assistente de IA na análise, implementação e
revisão. Os testes e limitações observados devem ser conferidos e compreendidos
antes da apresentação e entrega.

## Sprint 4 · Semana 1

### Persistência e rotas internas (5.10)

1. Uma queda durante a sobrescrita direta pode deixar metade de um JSON. A agência grava o snapshot em um temporário no mesmo volume, sincroniza o conteúdo, substitui o arquivo e, em Linux, sincroniza o diretório. No teste de falha de `os.replace`, os bytes do snapshot anterior permaneceram intactos e a reserva falhou antes do SIM.
2. O volume exclusivo conserva saldo e promessa quando o container é recriado. No teste real, a agência 0 voltou com outra sessão, saldo 100, reservado 80 e disponível 20. Perder o volume pode apagar justamente o voto que a coordenadora usou para decidir COMMIT.
3. Nesta implementação, o snapshot já guarda o vetor e a agência também lê os eventos locais durante a recuperação. Na recriação, a versão da conta se manteve. Se um nó esquecesse sua contagem depois de enviar, por exemplo, o evento [5,0,0], poderia registrar um novo evento [1,0,0] apesar de este acontecer depois. Persistir o contador e recuperar o maior valor local evita esse retrocesso.
4. Sem o cabeçalho ou com valor incorreto, o preparo retornou 401. Com o segredo correto, retornou 200 e SIM. O segredo compartilhado permite que qualquer portador represente qualquer agência. Uma rede privada limita a exposição, e TLS mútuo permite verificar separadamente a identidade de cada par. Login e operações do usuário continuam usando JWT.

### Reserva e participante (6.6)

1. O voto SIM representa uma promessa durável. Se ele saísse antes da gravação, uma queda poderia fazer o nó perder uma reserva que a coordenadora já considera garantida.
2. Preparos repetidos consultam o voto da mesma operação. Decisões repetidas reconhecem o estado final. No teste com duas contas da mesma agência, repetir o COMMIT manteve os saldos em 20 e 180 após uma transferência de 80. Isso permite repetir uma chamada cuja resposta se perdeu.
3. Um participante preparado conhece somente o próprio voto. A coordenadora pode já ter decidido COMMIT e comunicado ao destino. O participante deve guardar a reserva até conhecer a decisão. A consulta automática à coordenadora é uma etapa da semana 2.
4. Reservar na fase 1 conserva o saldo contábil e reduz o valor disponível. Duas requisições concorrentes de 80 contra saldo 100 produziram um SIM e um NAO. Com a reserva ativa, um saque de 21 foi recusado com 422. Após ABORT, o saldo continuou 100 e o disponível voltou a 100.

**Uso de IA.** O Codex apoiou o planejamento, a implementação, a execução dos testes e a redação deste registro da semana 1.

## Sprint 4 · Semana 2

A transferência pública passa pela agência de origem, que vincula a chave à coordenadora eleita pelo Bully antes do encaminhamento. Uma repetição conserva esse vínculo mesmo depois de uma nova eleição. A chamada interna registra a votação, persiste a decisão no volume da coordenadora e aguarda confirmação de cada agência. O acompanhamento por JWT usa `GET /transferencias/{txId}`. O RabbitMQ continua consumindo mensagens de operações legadas.

Antes de injetar falhas, a API encaminhou o pedido recebido pela agência 1 à líder. Em um ensaio complementar com o destino na própria líder 2, o envio de 30 retornou 200 COMMIT e a tentativa de 1.000 com fundos insuficientes retornou 422 ABORT. Ambas as consultas finais mostraram saldos 70 e 70 e reservas zeradas. [Logs das duas fases](evidencias/sprint4/transferencias-semana2.txt) · [COMMIT](evidencias/sprint4/2pc-commit.png) · [ABORT](evidencias/sprint4/2pc-abort.png)

### Ensaio das cinco falhas

Executado em 28/11/2026 com três processos em containers, volumes exclusivos e a líder 2. As únicas contas do ambiente eram 0 e 1. Cada pedido tentou transferir R$ 30 da primeira para a segunda. O script mediu as contas antes do pedido e após a confirmação final. Durante a distribuição de um COMMIT, leituras HTTP independentes podem ver momentos diferentes.

| Cenário e ação | Previsão | Observação e verificação final |
| --- | --- | --- |
| 1. Parar a agência 1 antes do pedido e religá-la depois | Ausência de voto do destino leva a ABORT | HTTP 422. Log `2PC_VOTO_INDISPONIVEL`. A origem liberou a reserva. Contas 100 e 40, soma 140, reservas 0 e 0. |
| 2. Derrubar a agência 1 com `participante-apos-votar` | O SIM está em disco, mas a líder não o recebe e aborta | HTTP 422. A agência 1 registrou `2PC_RESOLVIDA_POR_CONSULTA` com ABORT depois de reiniciar. Contas 100 e 40, soma 140, reservas 0 e 0. |
| 3. Derrubar a líder com `coordenador-antes-de-decidir` | A recuperação de PREPARANDO deve presumir ABORT | HTTP 503. Log da líder `2PC_ABORTO_PRESUMIDO`. A consulta final retornou ABORT. Contas 100 e 40, soma 140, reservas 0 e 0. |
| 4. Derrubar a líder com `coordenador-apos-decidir` | O COMMIT gravado deve sobreviver à queda | HTTP 503. Após a reentrega, `2PC_CONCLUIDA` registrou COMMIT. Reenviar a mesma chave pela agência 1 retornou HTTP 200 com o mesmo resultado. Contas 70 e 70, soma 140, reservas 0 e 0. |
| 5. Repetir a queda antes da decisão, desativando o reinício automático da líder | Reservas e participantes permanecem bloqueados até a volta da coordenadora original | HTTP 503. Dois participantes PREPARADO e líder sem resposta. Log `2PC_BLOQUEADA_AGUARDANDO_COORDENADOR`. Com saldo 70, reservado 30 e disponível 40, o saque de 41 retornou 422. Após religar a líder, ABORT. Contas 70 e 70, soma 140, reservas 0 e 0. |

Uma conexão recusada ou interrompida conta como voto ausente tão logo o erro chega. Isso explica o ABORT mesmo quando o prazo máximo de dois segundos não se esgota. A transcrição preserva os IDs completos, vetores dos logs, horários de Get-Date, saídas do observador e saldos. [Transcrição dos cinco cenários](evidencias/sprint4/cenarios-semana2.txt)

Os PNGs mostram a leitura da transcrição real em PowerShell. Cada trecho inclui a data do ensaio e o identificador usado para associar o pedido, os votos e a decisão. [Queda do participante](evidencias/sprint4/falha-participante.png) · [Queda da coordenadora](evidencias/sprint4/falha-coordenador.png) · [Bloqueio e saque](evidencias/sprint4/bloqueio.png) · [Saída de transacoes.js](evidencias/sprint4/transacoes-js.png)

### Coordenação (7.4)

1. A líder grava a decisão antes do primeiro envio. No cenário 4 isso permitiu entregar o mesmo COMMIT após o reinício. Comunicar primeiro permitiria que uma agência creditasse enquanto a líder voltava sem memória da decisão.
2. Na inicialização, PREPARANDO significa que nenhuma decisão podia ter sido comunicada por esta implementação. ABORT libera os participantes que votaram SIM. Presumir COMMIT poderia debitar apesar de um voto NAO do destino.
3. Uma agência pode exercer os dois papéis. O snapshot mantém coordenações e participações separadas. A líder envia preparo e decisão ao mesmo contrato HTTP inclusive quando uma das contas é sua. Se as duas contas estiverem na mesma agência, a participação distingue DEBITO de CREDITO e aplica ambos na mesma transação local.
4. A Sprint 3 já preservava a intenção de publicar no RabbitMQ e podia estornar. O 2PC exige o voto do destino antes de confirmar o débito. O custo observado foi o bloqueio da reserva no cenário 5, além das chamadas de votação e decisão.

### Recuperação (8.7)

1. SIM é uma promessa de obedecer à decisão final. No cenário 2 a agência 1 gravou SIM e, depois de reiniciar, consultou a líder e aplicou ABORT. Nenhum crédito foi aplicado.
2. O cenário 5 mostrou perda de disponibilidade. A recusa do saque preservou a segurança da operação enquanto ainda havia dois resultados possíveis.
3. HTTP 503 indica resultado incerto. O aplicativo deve guardar a chave e consultar o acompanhamento ou repetir exatamente o mesmo pedido. No cenário 4, tratar 503 como falha definitiva e gerar nova chave teria autorizado outra transferência.
4. A nova líder pode iniciar operações novas. Os participantes das antigas consultam a agência identificada no preparo. Sua decisão e seus votos sobrevivem em volumes diferentes. A perda definitiva da coordenadora exigiria replicação durável da decisão e um protocolo de sucessão que impeça decisões conflitantes.

### Observabilidade (9.3)

1. Os registros ocupam cada vez mais espaço. Um sistema real poderia arquivar após confirmação durável de todos e conservar o resultado e a chave de idempotência durante todo o prazo de reentrega. Apagar um COMMIT enquanto houver participantes em dúvida pode fazer um status desconhecido parecer ABORT. Aqui, status desconhecido mantém o participante em dúvida.
2. Um vetor transportado no preparo ou na decisão liga envio e recebimento mesmo com relógios de parede divergentes. Os votos das duas agências podem ser concorrentes entre si, mas a decisão COMMIT precisa ocorrer depois de ambos. No cenário 5, os logs das duas agências registraram a espera independente pela mesma coordenadora.

O Codex apoiou a implementação, os ensaios de falha e a elaboração deste registro. Os resultados numéricos acima vêm da execução em Docker.

## Sprint 4 · Semana 3

### Comprovantes no LocalStack

O ensaio de 28/11/2026 usou três agências em Docker e LocalStack Community 4.14.0. As duas Lambdas Python foram invocadas dentro do emulador. A transferência de R$ 30 gerou um comprovante COMMIT. A tentativa de R$ 1.000, com saldo insuficiente, retornou 422 e gerou um comprovante ABORT. Para cada caso, o ensaio confrontou o JSON no S3 com a resposta da API e conferiu o resultado, a chave S3 e o valor no DynamoDB. Uma consulta com UUID desconhecido retornou 404. [Saúde dos serviços](evidencias/sprint4/localstack-saude.png) · [S3 e DynamoDB](evidencias/sprint4/comprovante-s3-dynamo.png) · [API Gateway](evidencias/sprint4/api-comprovante.png)

### Funcionalidade adicional · Outbox do SNS

A líder grava a decisão e o evento na mesma transação local. Cada evento inclui o UUID e o instante da decisão. Um publicador assíncrono lê as pendências, espera a assinatura da fila estar disponível e remove o evento em uma nova transação após a confirmação do SNS. No teste que simula a falha dessa última gravação, a reinicialização recuperou a pendência e produziu duas publicações idênticas.

| Falha provocada | Resultado bancário | Resultado do comprovante |
| --- | --- | --- |
| LocalStack parado, seguido de reinício da coordenadora | R$ 10 retornaram HTTP 200. Contas com R$ 60 e R$ 80, reservas zeradas | O evento `80c9bf9f-3276-487a-bed2-bacb43336b57` ficou em disco após `NUVEM_PUBLICACAO_FALHOU`. Ao religar a nuvem, a API devolveu 200 para esse UUID e a outbox ficou sem essa pendência. |
| Participante caiu depois de votar, com SNS ativo | HTTP 422, ABORT. Saldos 60 e 80 | A API devolveu ABORT para `326d7664-3496-4ab6-b2c8-c31312ed7269`. |
| Coordenadora caiu antes de decidir, com SNS ativo | HTTP 503, depois ABORT presumido. Saldos 60 e 80 | A API devolveu ABORT para `e0b73d54-4a13-4b23-8964-6abc2197c6fb`. |
| Coordenadora caiu após gravar a decisão, com SNS ativo | HTTP 503, depois COMMIT. Saldos 55 e 85 | A API devolveu COMMIT para `e5935e6a-43ff-4e0b-87c5-41aaea570555`. |

A soma das duas contas permaneceu R$ 140 nas verificações após a recuperação, sempre com reservas zeradas. Um comprovante entregue antes da parada devolveu 404 depois do reinício do LocalStack. Nesta instalação o armazenamento emulado é efêmero. O volume da coordenadora conservou os eventos que ainda aguardavam publicação. [Transferência sem nuvem](evidencias/sprint4/nuvem-fora-do-ar.png) · [Recuperação da outbox](evidencias/sprint4/outbox-sns-recuperada.png) · [Transcrição completa](evidencias/sprint4/nuvem-semana3.txt)

### Nuvem e serverless (10.4)

1. Em `gravar`, o UUID determina tanto a chave do objeto quanto a chave primária da tabela. A escrita condicional no S3 preserva o primeiro conteúdo. Se ele já existir, a função compara os bytes e prossegue para completar o índice. A escrita condicional no DynamoDB também compara o registro existente. Se o processo cair entre as gravações, a próxima entrega completa o índice. No ensaio de reentrega, o objeto conservou o ETag e a data de modificação. [Implementação do gerador](serverless/gerar-comprovante/handler.py)
2. Uma exceção que escape do handler faz o lote inteiro ser considerado falho. Com `ReportBatchItemFailures`, o consumidor confirma os itens processados e pode repetir apenas os identificadores retornados. A invocação com um comprovante repetido e um corpo inválido devolveu apenas `invalida` em `batchItemFailures`. [Tratamento de falhas em lotes SQS](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-errorhandling.html)
3. Perder o evento depois de decidir deixaria o cliente sem comprovante para uma operação já efetivada. A outbox associa a decisão e a intenção de publicar à mesma gravação durável. Uma queda entre a confirmação do SNS e a remoção local ainda permite duplicatas. O gerador resolve essa janela com idempotência por UUID. [Publicador das agências](agencia/src/services/eventos_nuvem.py) · [Padrão transactional outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html)
4. Cada agência mantém identidade, volume, reservas e tarefas de recuperação. Um processo de longa duração facilita reentregar decisões de coordenadoras anteriores e atender participantes bloqueados. Sustentar esses processos consome recursos mesmo em repouso. O comprovante é uma tarefa curta por evento, com estado externo no S3 e DynamoDB. A fila absorve picos e permite aumentar consumidores, com custo de invocação e possível atraso de partida. Colocar o 2PC inteiro em uma única invocação exigiria externalizar o estado e reagendar cada espera, pois uma reserva pode durar mais que a execução da função.
5. O ensaio comprovou a integração funcional no emulador. Uma conta AWS pode aplicar políticas IAM e limites de concorrência que impeçam uma invocação ou atrasem a fila. Latência regional, custo de requisições e acesso autorizado ao comprovante precisariam ser avaliados com a configuração de implantação.

### Conferência das evidências

Os PNGs registram a consulta, em PowerShell, às transcrições das execuções. O horário do ensaio acompanha cada trecho. Na conferência final, a agência 0 manteve saldo 100, reservado 80 e disponível 20 após reiniciar. A rota interna devolveu 401 sem o segredo e 200 com ele. A consulta pública da líder devolveu 200. [Três agências](evidencias/sprint4/compose-up.png) · [Persistência no volume](evidencias/sprint4/persistencia-volume.png) · [Token interno](evidencias/sprint4/token-interno-401.png) · [Transcrição](evidencias/sprint4/base-semana1.txt)

Na branch final, passaram 62 testes Python e 15 testes Flutter. No frontend, lint e build concluíram com sucesso. O teste de ponta a ponta no Edge usou três agências e verificou cadastro, COMMIT, ABORT, histórico e apresentação em largura móvel. A validação móvel desta semana usou a suíte Flutter em Windows.

**Declaração de uso de IA.** O Codex auxiliou na implementação, na execução dos testes, na captura das evidências e na redação das respostas das três semanas da Sprint 4. Os identificadores, saldos e respostas HTTP acima foram obtidos na execução local com Docker Desktop.
