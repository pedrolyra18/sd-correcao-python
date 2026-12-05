# Correção Automática de Exercícios de Programação (Tema G)
**Disciplina:** Sistemas Distribuídos e Paralelos — CESUPA · **Equipe:** João Pedro Silva, Pedro Lyra, Noam Geraldo, Rodrigo Marque
**Ambiente:** AWS Academy Learner Lab, `us-east-1`, `LabRole` via `LabInstanceProfile`

> Numeração das seções: 1 Padrão arquitetural · 2 Serviços · 3 Comunicação · 4 Dados e consistência · 5 Falhas · 6 Segurança · 7 Custo · 8 Implantação e medições · 9 Uso de IA. Ajuste para o modelo exato do professor, se diferir.

---

## 1. Padrão arquitetural e decisão

**Padrão:** *Entrada → Fila (SQS) → Trabalhadores*, com **consumidores concorrentes** na mesma fila e uma segunda fila de **eventos de conclusão** (trabalho → entrada). Dados em serviços gerenciados e replicados: DynamoDB, S3 e SQS.

```
                         ┌────────────────────────── us-east-1 ──────────────────────────┐
 Cliente ──HTTP──► ALB (1a+1b, health /saude)                                              │
                    │            │                                                         │
          ┌─────────▼───┐  ┌─────▼───────┐        ┌─────────────────────────┐              │
          │ Entrada  A  │  │ Entrada  B  │───────►│ S3: código, casos       │              │
          │  (1a)       │  │  (1b)       │        └─────────────────────────┘              │
          └──┬──────▲───┘  └──┬──────▲───┘        ┌─────────────────────────┐              │
   job       │      │ evento  │      │            │ DynamoDB `submissoes`   │ (dono: Entrada)
             ▼      │         ▼      │            └─────────────────────────┘              │
        ┌──────────────────────────────┐                                                   │
        │ SQS jobs (+DLQ)  SQS eventos │                                                   │
        └──┬────────────────▲──────────┘                                                   │
           ▼                │                      ┌─────────────────────────┐              │
   ┌──────────────┐  ┌──────┴───────┐             │ DynamoDB `resultados`   │ (dono: Trabalho)
   │ Trabalho A   │  │ Trabalho B   │────────────►│ + leitura de S3         │              │
   │ (1a) pool de │  │ (1b) pool de │             └─────────────────────────┘              │
   │ processos    │  │ processos    │                                                      │
   └──────────────┘  └──────────────┘                                                      │
                         └────────────────────────────────────────────────────────────────┘
```

**Fluxo:** (1) cliente envia `POST /submissoes` com `Idempotency-Key`; (2) a Entrada valida, grava o código no S3, grava o metadado no DynamoDB com `PutItem` condicional e envia a mensagem ao SQS; responde **202** na hora; (3) um Trabalhador recebe a mensagem, registra a "posse" em `resultados`, executa os 10 casos em subprocessos isolados com *timeout*, grava o resultado, publica o evento e **só então** apaga a mensagem; (4) a Entrada consome o evento e atualiza `submissoes` para `CORRIGIDA`; (5) o cliente consulta `GET /submissoes/{id}` ou `/ranking`.

### Alternativas descartadas

| Alternativa | Por que foi descartada |
|---|---|
| **REST síncrono direto Entrada → Trabalhador** | A correção leva de 1 s a mais de 30 s; a conexão HTTP ficaria presa, e sem fila uma queda do trabalhador perderia o pedido ou exigiria retry do cliente. Exigiria também balanceador interno e descoberta de serviço. Sob rajada (50 programas ao mesmo tempo) a Entrada ficaria sem proteção (sem *backpressure*). |
| **Monolito / execução no mesmo processo da API** | Código de aluno (loop infinito, fork bomb) derrubaria a API inteira; não atende R1 (serviços separados) nem R5; escala só verticalmente. |
| **RDS Multi-AZ em vez de DynamoDB** | Exigiria senha (Secrets Manager/credencial), SG de banco e ~10+ min de criação. Nosso acesso é por chave (`submissao_id`); DynamoDB atende, é replicado em 3 AZs, sem credencial (usa o `LabRole`) e sem servidor. |
| **SQS FIFO** | Throughput menor e custo maior; não precisamos de ordem. A deduplicação é feita pela aplicação (idempotência), o que também protege contra duplicação por *visibility timeout*, que o FIFO não resolveria sozinho. |
| **Contêineres (ECS/Fargate)** | Complexidade e permissões extras no Learner Lab; EC2 + `systemd` é suficiente e simples de demonstrar (logs, derrubar instância). |

**Por que atende cada requisito:** R1 dois serviços independentes, cada um dono de dados próprios; R2 pool de processos + subprocessos com timeout; R3 timeouts, retry exponencial e idempotência em toda chamada; R4 serviços gerenciados e replicados; R5 2+2 instâncias em 2 AZs e fila com *visibility timeout*; R6 scripts AWS CLI; R7 seção 7; R8 seção 6.

---

## 2. Serviços

| Serviço | Responsabilidade | Tecnologia | Instâncias / AZ | Dados que possui | Porta / acesso |
|---|---|---|---|---|---|
| **Entrada** (`entrada/app.py`) | Validar e receber exercícios e submissões; idempotência; enfileirar; consultar status/resultado; ranking; `/saude`; consumir eventos e projetar o resultado | Python 3.9 + Flask + gunicorn (1 worker, 8 threads), boto3 | 2 × `t3.small`: `entrada-a` (1a), `entrada-b` (1b) atrás do ALB | Tabela `submissoes` (metadados, status, projeção do resultado); S3 `exercicios/*` e `submissoes/*` | 8080 só a partir do SG do ALB; SSH só do IP da equipe |
| **Trabalho** (`trabalho/worker.py`, `executor.py`) | Consumir a fila; deduplicar; executar os 10 casos por programa em subprocessos isolados (timeout, limites); gravar resultado; publicar evento | Python 3.9, `ProcessPoolExecutor` (2 × vCPU processos) + `subprocess` | 2 × `t3.medium`: `trabalho-a` (1a), `trabalho-b` (1b); mesma fila | Tabela `resultados` (fonte da verdade de "já corrigido", posse, tentativas) | Nenhuma porta de entrada; SSH só do IP da equipe |
| **ALB** | Balanceamento e *health check* (`/saude`, 10 s, 2 falhas) das Entradas | ALB em 1a + 1b | — | — | 80 público |

---

## 3. Comunicação

Todos os clientes boto3 são criados com `connect_timeout=2 s`, `read_timeout=5 s` (30 s no *long polling*) e **sem retry interno**; o retry é explícito em `resiliencia.com_retry` (`espera = 0,5 × 2^tentativa + jitter ≤ 0,1 s`; esperas de 0,5 s, 1 s e 2 s). Erros lógicos (`ConditionalCheckFailed`, `NoSuchKey`, `AccessDenied`) **não** são repetidos.

| Chamada (origem → destino) | Protocolo | Timeout | Tentativas | Backoff | Idempotência |
|---|---|---|---|---|---|
| Cliente/gerador → ALB → Entrada (`POST /submissoes`) | REST/HTTP | 3 s conexão, 10 s leitura | 4 (erro de rede e 5xx) | `0,5 × 2^t` | Cabeçalho `Idempotency-Key` obrigatório → `submissao_id = uuid5(chave)`; `PutItem` com `attribute_not_exists` ("UNIQUE"); mesma chave devolve o pedido original (200); mesma chave com corpo diferente → 409 |
| Entrada → S3 (`PutObject`, `HeadObject`) | HTTPS (SDK) | 2 s / 5 s | 4 | `0,5 × 2^t` | Chave S3 determinística (`submissoes/{id}.py`): reescrever é inofensivo |
| Entrada → DynamoDB `submissoes` | HTTPS (SDK) | 2 s / 5 s | 4 | `0,5 × 2^t` | `PutItem` condicional; `UpdateItem` condicional (nunca regride `CORRIGIDA` → `ENFILEIRADA`) |
| Entrada → SQS jobs (`SendMessage`) | HTTPS (SDK) | 2 s / 5 s | 4 | `0,5 × 2^t` | Entrega *at-least-once*; duplicata é descartada pelo Trabalhador. Se o envio falhar, o item fica `RECEBIDA` e o reenvio com a mesma chave reenfileira |
| SQS jobs → Trabalho (`ReceiveMessage`, long polling) | HTTPS (SDK) | 2 s / 30 s (espera 10 s) | 4 | `0,5 × 2^t` | `VisibilityTimeout` = 60 s com *heartbeat* a cada 20 s; DLQ após 5 recebimentos |
| Trabalho → DynamoDB `resultados` | HTTPS (SDK) | 2 s / 5 s | 4 | `0,5 × 2^t` | Verificação "já CONCLUIDO" (leitura forte) + escrita final condicional: o 1º resultado vence |
| Trabalho → S3 (`GetObject`) | HTTPS (SDK) | 2 s / 5 s | 4 | `0,5 × 2^t` | Leitura é naturalmente idempotente |
| Trabalho → SQS eventos (`SendMessage`) | HTTPS (SDK) | 2 s / 5 s | 4 | `0,5 × 2^t` | Evento pode repetir; a Entrada o aplica de forma idempotente (`UpdateItem` com mesmos valores) |
| SQS eventos → Entrada (consumidor) | HTTPS (SDK) | 2 s / 30 s | 4 | `0,5 × 2^t` | Apaga o evento só **depois** de gravar a projeção |
| Trabalho → processo do aluno | `subprocess` local | `timeout_s` do exercício (padrão 2 s) por caso | 0 (TIMEOUT é veredito, não falha) | — | Cada caso é independente e sem estado |

---

## 4. Dados e consistência

| Dado | Onde fica | Quem escreve | Quem lê | Onde está a cópia | Leitura pode estar desatualizada? | Estratégia de consistência |
|---|---|---|---|---|---|---|
| **Código-fonte do aluno** | S3 `submissoes/{id}.py` | Entrada | Trabalho | S3 replica em ≥ 3 AZs | Não (S3 tem leitura-após-escrita forte) | Escrito **antes** do metadado/mensagem |
| **Exercício e casos de teste** | S3 `exercicios/{id}/casos.json` | Entrada | Entrada (validação), Trabalho | S3 (≥ 3 AZs) | Não | Sobrescrita idempotente |
| **Metadados da submissão e status** | DynamoDB `submissoes` | Entrada (criação, `ENFILEIRADA`, projeção do resultado) | Entrada | DynamoDB replica em 3 AZs | `GET /submissoes/{id}`: **não** (`ConsistentRead=True`) | Leitura de um item sempre forte |
| **Nota de cada programa enviado (sem correção em dobro)** | DynamoDB `resultados` (autoritativo) e projeção em `submissoes` | Trabalho (autoritativo); Entrada (projeção via evento) | Trabalho (checagem de duplicidade); Entrada (cliente) | 3 AZs | Autoritativo: **não** (leitura forte na checagem). Projeção: até ~1–2 s após a conclusão (latência do evento) | `UpdateItem` condicional `status <> CONCLUIDO` → **o primeiro resultado vence**; duplicata de mensagem só republica o evento |
| **Ranking da turma** | Derivado (calculado na hora a partir de `submissoes` com `status=CORRIGIDA`) | Ninguém (visão derivada) | Entrada (`GET /ranking`) | — | Padrão **eventual**: pode atrasar ~1–2 s (evento) + milissegundos de réplica DynamoDB. Resultado inclui `consistencia` e `gerado_em` | `?forte=1` usa `ConsistentRead=True` (vai ao primário). **Ranking final de nota deve ser lido com `forte=1` e só depois de a fila esvaziar** |
| **Fila de jobs** | SQS `sdp-g-jobs` (+ DLQ) | Entrada | Trabalho | SQS replica em múltiplas AZs | Contagens aproximadas | *At-least-once*; mensagem só some após `DeleteMessage` |
| **Fila de eventos** | SQS `sdp-g-eventos` | Trabalho | Entrada | idem | — | Idem |
| **Posse/tentativas da execução** | DynamoDB `resultados` (`worker_id`, `tentativas`, `inicio_ms`) | Trabalho | Trabalho, `teste_falha.sh` | 3 AZs | Leitura forte | Prova de que o pedido foi reassumido após falha |

**Propriedade (R1):** a Entrada nunca lê `resultados` e o Trabalho nunca lê `submissoes`; a única ligação de dados é o evento de conclusão.

---

## 5. Falhas

| O que falha | O que o usuário percebe | O que a arquitetura faz com o pedido | Como medir o tempo de recuperação |
|---|---|---|---|
| **Instância de Trabalho cai com pedido em andamento** | Status continua `ENFILEIRADA`/em correção por mais ~40–60 s; depois chega o resultado correto; nenhuma ação do usuário | Sem *heartbeat*, o `VisibilityTimeout` (60 s) expira e a mensagem reaparece; outro Trabalhador a recebe, vê `EM_EXECUCAO` (não `CONCLUIDO`), assume (`tentativas=2`) e refaz. Gravação condicional garante **1 só resultado**; a mensagem só é apagada após salvar | `scripts/teste_falha.sh`: cronometra da queda abrupta (reboot imediato do kernel) até `status=CORRIGIDA`. Esperado ≈ (≤ 60 s de espera) + 35 s de execução ≈ 75–95 s |
| **Trabalhador conclui, mas morre antes de apagar a mensagem** | Nenhum | Mensagem reaparece; outro Trabalhador vê `CONCLUIDO`, apenas republica o evento e apaga — **não corrige em dobro** | `tentativas` permanece 1 no item; logs: "ja corrigida: descartando duplicata" |
| **Instância de Entrada cai** | No máximo alguns erros 5xx por ~20 s; retry do cliente (mesma `Idempotency-Key`) é atendido pela outra | ALB marca *unhealthy* após 2 falhas × 10 s e deixa de enviar tráfego; a outra Entrada segue. Consumidor de eventos continua na sobrevivente | Tempo entre a queda e o alvo `unhealthy` (`describe-target-health`); taxa de erro no gerador de carga |
| **Queda de uma AZ inteira (1a)** | Capacidade reduzida à metade; sem perda de pedidos | `entrada-b` e `trabalho-b` (1b) continuam; ALB, SQS, DynamoDB e S3 são multi-AZ | Rodar `escala_trabalhadores.sh 1` e repetir a carga: tempo sobe (ver Seção 8), mas 50/50 corrigidos |
| **Programa de aluno com loop infinito / abuso** | Nota 0 com status `TIMEOUT` nos casos | `timeout` por caso + `SIGKILL` no grupo de processos; limites de CPU/memória/processos; disjuntor após 3 `TIMEOUT` seguidos | `casos[].status` e `tempo_ms` no resultado |
| **Erro de execução do aluno** | Nota 0/parcial com `ERRO_EXECUCAO` e trecho do erro | Veredito do caso; processamento continua | Idem |
| **SQS ou DynamoDB indisponível/limitado por instantes** | Latência maior ou 503 no `POST` | `com_retry` com backoff; se o envio ao SQS falhar, o item fica `RECEBIDA` e o **reenvio com a mesma chave** reenfileira sem duplicar | Contar tentativas nos logs (`falha em ...; tentativa n/4`) |
| **Mensagem "veneno" (sempre falha)** | Submissão não é corrigida | Após 5 recebimentos vai para a **DLQ**, sem travar a fila | `ApproximateNumberOfMessages` da DLQ |
| **Pool de processos quebra no Trabalhador** | Atraso até o reaparecimento da mensagem | Pool é recriado; mensagens em voo voltam à fila | Logs "pool quebrou" |

---

## 6. Segurança (R8)

* **Sem credenciais** no código/repositório: acesso a S3/SQS/DynamoDB pelo `LabInstanceProfile` (`LabRole`); `/etc/sdp.env` só contém nomes de recursos; `.pem` e `.estado/` estão no `.gitignore`.
* **Security Groups:** ALB — 80 do mundo; Entrada — 8080 **somente** do SG do ALB e 22 do IP da equipe (`SSH_CIDR`, detectado no deploy); Trabalho — **nenhuma** porta de entrada, 22 do IP da equipe. DynamoDB/S3/SQS não ficam em SG (acesso por IAM + HTTPS); se a equipe optar por RDS, a regra é 5432/3306 liberada **apenas** para o SG da Entrada e do Trabalho.
* **IMDSv2 obrigatório** (`HttpTokens=required`, hop limit 1) nas instâncias.
* **Sandbox do código do aluno:** usuário `sandbox` sem privilégios; `iptables --uid-owner sandbox -j REJECT` (sem rede, nem metadados da instância → credenciais do `LabRole` inalcançáveis); `python -I`; limites `RLIMIT_CPU/AS/FSIZE/NPROC/NOFILE`; saída em arquivo com limite; `killpg` ao estourar tempo; diretório temporário removido ao final. O worker **recusa iniciar** se o usuário `sandbox` não existir.
* **Validação de entrada:** tamanho máximo (64 KB), `compile()` sem executar, ids restritos por regex, bucket com *Block Public Access*.
* **Limitações assumidas:** a API não tem autenticação de aluno (escopo da disciplina); em produção usaríamos Cognito/API Gateway e contêiner/gVisor/Firecracker para o sandbox.

---

## 7. Estimativa de custo mensal (R7)

Base: 730 h/mês, `us-east-1`, sob demanda, Linux. Valores de tabela de preços de referência; **conferir cada linha na AWS Pricing Calculator** e substituir pelo link salvo.
**Link da estimativa salva:** `<COLE AQUI O LINK DA AWS PRICING CALCULATOR>`

| # | Recurso | Premissa | Cálculo | US$/mês |
|---|---|---|---|---:|
| 1 | EC2 Entrada | 2 × `t3.small` (US$ 0,0208/h) | 2 × 0,0208 × 730 | 30,37 |
| 2 | **EC2 Trabalho** | 2 × `t3.medium` (US$ 0,0416/h) | 2 × 0,0416 × 730 | **60,74** |
| 3 | ALB | 1 ALB (US$ 0,0225/h) + ~1 LCU (US$ 0,008/LCU-h) | 16,43 + 5,84 | 22,27 |
| 4 | EBS | 4 × 8 GB gp3 (US$ 0,08/GB-mês) | 4 × 8 × 0,08 | 2,56 |
| 5 | IPv4 público | 4 instâncias + 2 IPs do ALB (US$ 0,005/h) | 6 × 0,005 × 730 | 21,90 |
| 6 | DynamoDB | Sob demanda, ~ poucas centenas de milhares de requisições + < 1 GB | estimado | 1,00 |
| 7 | SQS | < 1 milhão de requisições (camada gratuita) | — | 0,00 |
| 8 | S3 | < 1 GB + requisições | estimado | 0,10 |
| 9 | Transferência de dados | Tráfego de saída desprezível (< 100 GB gratuitos) | — | 0,00 |
| | **Total** | | | **≈ 139** |

**Item mais caro:** as 2 instâncias de Trabalho (`t3.medium`), US$ 60,74 ≈ 44 % do total, ligadas 24×7 embora a correção seja uma carga em rajadas (provas/entregas).

**Proposta concreta de redução:** colocar o Trabalho em um **Auto Scaling Group com mínimo 0**, escalando pelo `ApproximateNumberOfMessagesVisible` da fila (ex.: 1 instância por 10 mensagens, máximo 2 em AZs distintas) e usando **Spot**. Com os trabalhadores ligados ~160 h/mês (período de entregas): 2 × 0,0416 × 160 = **US$ 13,31** (−US$ 47,43; −78 % neste item; total ≈ US$ 91,6). Spot agrega até ~60–70 % de desconto adicional, e a fila torna a interrupção segura (a mensagem reaparece). Adicional: remover o IPv4 público das instâncias de Trabalho usando VPC Endpoints (S3/DynamoDB gateway grátis; SQS interface), economizando 2 × US$ 3,65.

---

## 8. Implantação e medições

**Implantação (R6):** `./scripts/deploy.sh` (idempotente) cria tudo; `./scripts/start_session.sh` a cada nova sessão; `./scripts/cleanup.sh` remove tudo. Passo a passo no `README.md`.

**Medição da carga mínima (R2): 50 programas × 10 casos.** Cada programa roda em um processo do pool; os casos de um programa rodam em sequência, cada um em subprocesso com timeout de 2 s. Composição da carga: 25 corretos (~0,5 s cada), 5 lentos (~3,8 s), 5 com bug, 5 com erro (~1,2 s), 5 constantes, 5 de loop infinito (3 timeouts × 2 s ≈ 6 s, o resto é pulado pelo disjuntor).

| Cenário | Tempo total (50 × 10) | Origem do número |
|---|---:|---|
| Referência medida no desenvolvimento: 4 processos em uma máquina de teste | 21,0 s | **medido** (executor local) |
| 1 instância de Trabalho (`t3.medium`, 4 processos) | 25,5 s | **medido** no Learner Lab (`--run um`; 50/50 corrigidos, 50 pelo mesmo trabalhador) |
| 2 instâncias de Trabalho (1a + 1b) | 16,8 s | **medido** (`--run dois`; 32 programas em um trabalhador e 18 no outro) |
| 2 instâncias de Trabalho (1a + 1b), primeira rodada após o deploy | 14,4 s | **medido** (28 programas em um trabalhador e 22 no outro) |
| Ganho | 1,52× (25,5 / 16,8) a 1,77× (25,5 / 14,4) | `tempo(1)/tempo(2)`; o limite é a CPU e os 5 programas com timeout, que levam ~6 s cada |

**Resultado: 1 instância: 25,5 s · 2 instâncias: 16,8 s · ganho: 1,52×** (14,4 s e 1,77× na rodada anterior com 2 instâncias). Nas três rodadas a validação por categoria deu OK (corretos e lentos 10/10; bug 5,2; loop infinito 0 com `TIMEOUT`; erro 0 com `ERRO_EXECUCAO`; constante 0,6), a idempotência foi confirmada e o ranking saiu correto.

**Teste de falha (R5):** `scripts/teste_falha.sh` com submissão de ~35 s (10 casos × 3,5 s). A instância que a executava (`i-097f08af55481ac62`) foi derrubada 9 s após o início com reboot imediato do kernel (`sysrq`), sem encerramento gracioso. O resultado ficou disponível **87 s** depois da queda (≈ 60 s de `VisibilityTimeout` + nova execução de ~35 s), com **10/10 acertos**, `tentativas=2` e **um único resultado** salvo (`CONCLUIDO`). A mensagem reapareceu na fila e foi reassumida por um trabalhador (neste caso a própria instância, já reiniciada), sem perda nem correção em dobro.

**Primeira tentativa (descartada como prova):** com `stop-instances --force` o encerramento foi gracioso: o trabalhador tratou `SIGTERM` e terminou o pedido na própria instância (28 s, `tentativas=1`). O caso que estava em execução no momento do desligamento (caso 3) foi morto pelo sinal e terminou como `ERRO_EXECUCAO`, daí os 9/10. Por isso o script passou a simular queda abrupta.

**Queda de uma Entrada:** `scripts/teste_queda_entrada.sh` parou `entrada-a` (`stop-instances --force`) e consultou o ALB e o `/saude` a cada ~3 s. A instância saiu de rotação (estado `unused` no target group) em **25 s** (previsto ~20 s). Nas 52 consultas seguintes, o `/saude` respondeu **200** em todas, exceto duas: um **502** em +6 s e uma consulta sem resposta (timeout de 3 s) em +21 s, ambas antes de o ALB retirar o alvo. Depois disso o tráfego seguiu 100 % pela `entrada-b`, sem erro.

**Validação feita antes da entrega (local, AWS simulada com `moto`):** 50/50 programas corrigidos com 2 trabalhadores concorrentes em 18,3 s; reenvio com a mesma `Idempotency-Key` devolve o mesmo pedido (200); chave reutilizada com corpo diferente → 409; mensagem duplicada de pedido já concluído não gerou nova correção (`tentativas` continuou 1); fila vazia ao final e exatamente 50 itens em `resultados`.

---

## 9. Uso de IA (preencher pela equipe)

| Item | Preencher |
|---|---|
| **Ferramenta(s) de IA usada(s)** | _Ex.: Claude (Anthropic), versão/modelo ____, data de uso ____ _ |
| **Para que foi usada** | _Ex.: gerar a primeira versão do código e dos scripts; revisar a arquitetura; redigir rascunho da documentação_ |

| Parte do projeto | Arquivo(s) | Como a IA ajudou (marque/descreva) | O que a equipe alterou/validou | Quem domina na arguição |
|---|---|---|---|---|
| Serviço de Entrada | `entrada/app.py` | _gerou rascunho / revisou / não usou_ | _ex.: ajustou validações, testou idempotência_ | |
| Serviço de Trabalho | `trabalho/worker.py`, `executor.py` | | | |
| Retry/backoff | `*/resiliencia.py` | | | |
| Gerador de carga | `carga/gerar_carga.py` | | | |
| Scripts de implantação/limpeza | `scripts/*.sh` | | | |
| Documento e roteiro | `docs/*.md`, `README.md` | | | |
| Estimativa de custo | Seção 7 | | _ex.: refez no Pricing Calculator_ | |

**Declaração (manter):** as decisões arquiteturais, o texto final e a explicação do código na arguição individual são de responsabilidade da equipe; todo trecho gerado por IA foi lido, executado e compreendido por, no mínimo, os integrantes indicados na última coluna.
