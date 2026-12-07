# Roteiro da Apresentação (10 min) e Guia para Arguição Individual

## Antes de começar (5 min antes, fora do tempo)

1. `./scripts/start_session.sh` e conferir `curl $API/saude` (ou já ter implantado antes).
2. Duas abas de terminal: **A** (comandos) e **B** (`ssh ... 'sudo journalctl -u sdp-trabalho -f'` em cada Trabalho, se couber; senão, uma só).
3. Rodar **uma vez** `python3 carga/gerar_carga.py executar --api $API --run ensaio` para aquecer e ter o tempo de referência.
4. Confirmar **2 trabalhadores ativos**: `aws ec2 describe-instances --filters Name=tag:Projeto,Values=sdp-g Name=instance-state-name,Values=running --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,Placement.AvailabilityZone]' --output table`.
5. Console AWS aberto apenas para **mostrar** (EC2 por AZ, ALB targets, SQS) — nada é criado nele.

## Divisão do tempo (ordem obrigatória)

| # | Bloco | Tempo | Quem fala | Quem opera o terminal |
|---|---|---:|---|---|
| 1 | Implantação | 1:00 | **João Pedro Silva** | João Pedro |
| 2 | Arquitetura | 2:00 | **João Pedro Silva** | — (slide/diagrama) |
| 3 | Comunicação | 2:00 | **Pedro Lyra** | Pedro (mostra `resiliencia.py` e a idempotência) |
| 4 | Dados | 1:30 | **Noam Geraldo** | Noam (mostra o ranking eventual × forte) |
| 5 | Falha | 2:30 | **Rodrigo Marque** (narra) | **Noam** (executa `teste_falha.sh`) |
| 6 | Custo | 1:00 | **Pedro Lyra** | — (slide da tabela) |
| | **Total** | **10:00** | João 3:00 · Pedro 3:00 · Noam 1:30 (+ operação da falha) · Rodrigo 2:30 | |

> Todos devem saber responder sobre qualquer bloco (arguição individual). Ensaiar com cronômetro.

---

### 1. Implantação — 1:00 · João Pedro Silva

**Fala:** "Toda a infraestrutura sai de um único comando, sem clicar no console."
**Tela:** terminal já com `deploy.sh` rodado antes (o primeiro boot leva minutos) — mostrar a **saída final** e o repositório.

1. (0:00) Mostrar `ls scripts/` e dizer: `deploy.sh` cria SGs, S3, DynamoDB, SQS, 4 EC2 e ALB; `start_session.sh` religa a cada sessão; `cleanup.sh` remove tudo.
2. (0:20) Rodar `./scripts/deploy.sh` **de novo** para mostrar que é idempotente (termina em segundos: "já existe").
3. (0:40) `curl $API/saude` → `{"status":"ok","servico":"entrada","instancia":"ip-..."}` — repetir 2× para mostrar instâncias diferentes (ALB).
4. Frase final: "Sem credenciais no código: as instâncias usam o LabInstanceProfile; SSH só do nosso IP."

### 2. Arquitetura — 2:00 · João Pedro Silva

**Tela:** diagrama da Seção 2 do documento. Dizer que o desenho é simplificado: as duas Entradas são idênticas e as duas instâncias de Trabalho também, e todas acessam os mesmos S3, DynamoDB e SQS.

1. (0:00) "Padrão: **Entrada → fila SQS → Trabalhadores**." Dois serviços independentes, cada um dono dos seus dados: Entrada ↔ `submissoes`; Trabalho ↔ `resultados`.
2. (0:30) Caminho do pedido: POST → S3 + DynamoDB + SQS → **202 imediato** → Trabalhador executa → evento → Entrada atualiza.
3. (1:00) **Paralelismo:** cada Trabalhador processa vários programas ao mesmo tempo (pool de processos = 2×vCPU); cada caso de teste é um **subprocesso isolado** com timeout, usuário `sandbox` sem rede e limites de CPU/memória. Duas instâncias (1a e 1b) consomem a mesma fila.
4. (1:30) **Alternativas descartadas:** REST síncrono (prende conexão, perde pedido se cair, sem *backpressure*) e monolito (um loop infinito do aluno derruba a API).

### 3. Comunicação — 2:00 · Pedro Lyra

**Tela:** tabela da Seção 4 + `entrada/resiliencia.py` + terminal.

1. (0:00) "Toda chamada remota tem **timeout** (2 s conexão, 5 s leitura), **4 tentativas** e **backoff exponencial** `0,5·2^t` com jitter." Mostrar as 10 linhas de `com_retry`.
2. (0:40) **Idempotência na entrada:** rodar duas vezes o mesmo `curl` com `Idempotency-Key: demo-0001` → 1ª `202`, 2ª `200` com o **mesmo `submissao_id`**. Explicar: `uuid5(chave)` + `PutItem` com `attribute_not_exists` (equivale a UNIQUE). Mesma chave com outro código → `409`.
3. (1:20) **Idempotência no trabalhador:** SQS entrega *at least once*; antes de corrigir, o Trabalhador consulta `resultados` (leitura forte); se já `CONCLUIDO`, só reenvia o evento e descarta. A gravação final é condicional: **o primeiro resultado vence**.
4. (1:50) "A mensagem só é apagada depois de salvar o resultado." (gancho para a Falha).

### 4. Dados — 1:30 · Noam Geraldo

**Tela:** tabela da Seção 5.

1. (0:00) Dados em serviços gerenciados e replicados: **S3** (código/casos), **DynamoDB** (3 AZs) e **SQS**. Para cada dado declaramos dono, quem lê, cópia e frescor.
2. (0:30) **Forte × eventual:** status de uma submissão = `ConsistentRead=True` (sempre atual). **Ranking = eventual** (derivado, ~1–2 s de atraso por causa do evento). Mostrar:
   `curl "$API/ranking"` e `curl "$API/ranking?forte=1"` — campo `consistencia`.
3. (1:00) "Nota de cada programa, **sem correção em dobro**": escrita condicional em `resultados`; mostrar `tentativas` e `worker_id` no item (`aws dynamodb get-item ...`).
4. (1:20) Fechamento: "Ranking final só depois de a fila esvaziar e com `forte=1`."

### 5. Falha — 2:30 · Rodrigo Marque (narra) + Noam (opera)

**Meta:** derrubar um Trabalhador **no meio de um pedido de mais de 30 s** e medir a recuperação.

| Tempo | Ação (Noam digita) | O que Rodrigo diz |
|---|---|---|
| 0:00 | `./scripts/teste_falha.sh` | "Enviamos um programa que demora ~35 s (10 casos × 3,5 s) — maior que 30 s." |
| 0:15 | (script mostra "em execução em i-0abc…") | "Descobrimos que o Trabalhador da instância `i-0abc` pegou o pedido." |
| 0:25 | (script derruba a instância com reboot imediato do kernel) e imprime o status ainda não corrigido | "Derrubamos essa instância sem aviso. O trabalho em andamento morreu junto." |
| 0:30–1:30 | Mostrar no console: instância *stopping*; alvo do ALB; SQS com mensagem *in flight* → volta *available* | "A mensagem estava invisível por 60 s. Sem *heartbeat*, ela volta à fila. **Nada foi perdido** porque só apagamos a mensagem depois de salvar o resultado." |
| ~1:30–1:55 | O outro Trabalhador assume (log: "recebida … recebimentos=2") | "O Trabalhador da outra AZ pegou o pedido e refez do início." |
| ~2:00 | Script imprime **"Tempo de recuperação: NN s"** e `tentativas=2` | "Recuperação medida: NN s (≈ 60 s de visibilidade + 35 s de execução, descontando o tempo já decorrido). Um **único** resultado, sem duplicar." |
| 2:20 | Script religa a instância | "Para reduzir o tempo basta baixar o `VisibilityTimeout`/heartbeat, ao custo de mais risco de duplicata — que a idempotência neutraliza." |

**Plano B (se o tempo apertar):** fazer o teste antes e mostrar a saída gravada + o item no DynamoDB; **nunca** improvisar um teste novo ao vivo sem ter ensaiado.
**Variantes para a arguição:** derrubar uma Entrada (`stop-instances` em `entrada-a` e repetir `curl $API/saude`: o ALB tira a instância em ~20 s).

### 6. Custo — 1:00 · Pedro Lyra

**Tela:** tabela da Seção 7 e o link da AWS Pricing Calculator.

1. (0:00) "Estimativa em 730 h, `us-east-1`: **≈ US$ 139/mês**, recurso por recurso (EC2, ALB, EBS, IPv4, DynamoDB, SQS, S3)."
2. (0:20) **Mais caro:** os 2 Trabalhadores `t3.medium` = US$ 60,74 (44 %), ligados 24×7 para uma carga em rajadas.
3. (0:35) **Redução:** Auto Scaling Group de Trabalho com mínimo 0, escalando por `ApproximateNumberOfMessagesVisible`, + Spot. Com ~160 h/mês de uso: US$ 13,31 (−78 % do item; total ≈ US$ 92). A fila torna a interrupção segura.
4. (0:55) "E rodamos `cleanup.sh` ao final para não gastar crédito do Lab."

---

## Guia para Arguição Individual — perguntas e respostas objetivas

### Arquitetura
1. **Por que fila em vez de REST direto para o trabalhador?** Desacopla tempo: a API responde 202 em milissegundos; a fila absorve rajadas (*backpressure*), sobrevive à queda do trabalhador (a mensagem não some) e permite escalar trabalhadores sem mudar a entrada.
2. **O que garante que dois serviços são independentes (R1)?** Instâncias e código separados, comunicação só por SQS (e S3/DynamoDB pelas APIs), cada um dono da sua tabela: Entrada → `submissoes`; Trabalho → `resultados`. A única ligação de dados é o evento de conclusão.
3. **Por que uma segunda fila (eventos)?** Para não quebrar a propriedade dos dados: o Trabalhador não escreve na tabela da Entrada. A Entrada projeta o resultado ao receber o evento.
4. **Por que DynamoDB e não RDS?** Acesso por chave; sem senha (usa o `LabRole`); multi-AZ por padrão; sem servidor para operar. RDS Multi-AZ levaria ~10+ min para subir e exigiria segredo.
5. **Por que 2 Entradas e 2 Trabalhadores?** Uma em cada AZ (1a/1b): uma AZ pode cair sem parar o sistema (R5).
6. **Onde está o paralelismo?** Pool de processos por instância (vários programas ao mesmo tempo) + subprocesso por caso de teste + 2 instâncias consumindo a mesma fila.
7. **Por que processos e não threads?** O GIL impede paralelismo de CPU em threads; além disso precisamos de isolamento e de poder matar o processo (`SIGKILL`).

### Execução paralela e isolamento (`executor.py`)
8. **Como evita loop infinito?** `Popen.wait(timeout)`; ao estourar, `killpg(SIGKILL)` no grupo inteiro (`start_new_session=True`); `RLIMIT_CPU` como segunda barreira.
9. **E se o aluno imprimir sem parar?** stdout vai para arquivo com `RLIMIT_FSIZE=1 MB` (o processo é morto) e lemos no máximo 64 KB; não usamos pipe em memória.
10. **E se o aluno tentar roubar credenciais ou acessar a rede?** Roda como `sandbox`, e o `iptables --uid-owner sandbox -j REJECT` bloqueia toda a saída, inclusive `169.254.169.254` (metadados); IMDSv2 com hop limit 1.
11. **O que é o disjuntor?** Após 3 `TIMEOUT` seguidos os demais casos são marcados `TIMEOUT` sem executar — evita gastar 20 s de CPU num loop infinito.
12. **Como é comparada a saída?** Normalizamos quebras de linha e espaços à direita; igualdade exata do resto.
13. **Quantos processos por instância?** `WORKER_PROCS` (padrão 2 × vCPU); como há espera de I/O e `sleep`, usamos mais processos que núcleos.

### Comunicação e idempotência
14. **Mostre o backoff.** `espera = 0,5 * 2**t + jitter` → 0,5 s, 1 s, 2 s; 4 tentativas; erros lógicos não são repetidos.
15. **Como funciona o `Idempotency-Key`?** `submissao_id = uuid5(chave)`; `PutItem` condicional `attribute_not_exists`; se já existe devolve o original (200); hash do conteúdo diferente → 409. Se caiu antes de enfileirar, o reenvio completa o enfileiramento.
16. **E se o SQS entregar a mensagem duas vezes?** O Trabalhador lê `resultados` com leitura forte; `CONCLUIDO` → descarta. Se duas instâncias processarem juntas, o `UpdateItem` condicional faz o primeiro vencer.
17. **Por que `ConsistentRead=True` na checagem?** Uma leitura eventual poderia não ver um resultado recém-gravado e corrigir de novo.

### Dados
18. **O ranking pode estar desatualizado? Quanto?** Sim: ~1–2 s (evento + réplica). `?forte=1` lê do primário. O cliente recebe o campo `consistencia`.
19. **Onde fica cada cópia?** S3 e DynamoDB replicam em múltiplas AZs; SQS replica entre AZs. Não há cópia manual.
20. **Qual a política da DLQ?** `maxReceiveCount=5`; mensagem veneno sai da fila principal e fica 14 dias para análise.

### Falhas
21. **O que acontece se o Trabalhador morrer no meio?** Sem *heartbeat*, o `VisibilityTimeout` (60 s) expira → mensagem reaparece → outro assume (`tentativas=2`) → um único resultado.
22. **Por que o heartbeat?** Programas lentos passam de 60 s; sem estender o timeout, outro Trabalhador pegaria a mensagem enquanto o primeiro ainda roda. O heartbeat (a cada 20 s) mantém a mensagem invisível enquanto a instância está viva; se ela morre, o heartbeat para.
23. **E se o Trabalhador salvar o resultado e morrer antes do `DeleteMessage`?** A mensagem volta, o outro vê `CONCLUIDO`, republica o evento e apaga. Sem dupla correção.
24. **Como medir a recuperação?** `teste_falha.sh`: instante da queda até `status=CORRIGIDA` na API. Esperado ≈ 75–95 s.
25. **Como reduzir esse tempo?** Diminuir `VisibilityTimeout` e `HEARTBEAT_S` (ex.: 30/10 s); custo: mais chamadas ao SQS e maior chance de duplicata (neutralizada pela idempotência).
26. **E se uma Entrada cair?** ALB tira do ar após 2 *health checks* falhos (≈ 20 s); a outra atende; o cliente repete com a mesma chave.

### Custo e segurança
27. **Qual o item mais caro e como reduzir?** Os 2 `t3.medium` de Trabalho (44 %). ASG com mínimo 0 + Spot, escalando pela fila: ~ −78 % no item.
28. **Onde estão as senhas/chaves?** Não existem no código; as instâncias usam `LabInstanceProfile`. A `.pem` é local e está no `.gitignore`.
29. **Por que o SSH é restrito?** Porta 22 só para `SSH_CIDR` (IP da equipe, detectado pelo `deploy.sh`); o Trabalhador não tem nenhuma porta de entrada.
30. **O que melhoraríamos em produção?** Autenticação dos alunos (Cognito), sandbox por contêiner/Firecracker/gVisor, ASG com escala pela fila, observabilidade (CloudWatch), TLS no ALB, limites por aluno.

### Código — "aponte onde está…"
| Pedido | Onde |
|---|---|
| Idempotência da entrada | `entrada/app.py` → `enviar()` e `reenvio()` |
| Backoff | `*/resiliencia.py` → `com_retry()` |
| Envio ao SQS e transição de status | `entrada/app.py` → `enfileirar()` |
| Projeção do resultado | `entrada/app.py` → `aplicar_evento()` / `consumir_eventos()` |
| Ranking | `entrada/app.py` → `ranking()` |
| Loop SQS, heartbeat, dedupe | `trabalho/worker.py` → `Trabalhador.executar/tratar/heartbeat` |
| "Salvar antes de apagar" | `trabalho/worker.py` → `finalizar()` (update → `publicar` → `apagar`) |
| Timeout e isolamento | `trabalho/executor.py` → `rodar_caso()` / `_limites()` |
| Carga com 50 programas | `carga/gerar_carga.py` → `montar_programas()` |
| Criação de ALB, SGs, instâncias | `scripts/deploy.sh` |
