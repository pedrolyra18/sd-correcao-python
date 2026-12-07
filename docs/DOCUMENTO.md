<div class="titulo">
<p class="t1">CORREÇÃO AUTOMÁTICA DE EXERCÍCIOS DE PROGRAMAÇÃO</p>
<p class="t2">Documento de arquitetura de sistema distribuído na nuvem (Tema G)</p>
<p class="t3">João Pedro Silva, Pedro Lyra, Noam Geraldo e Rodrigo Marque</p>
<p class="t3">Sistemas Distribuídos e Paralelos · Centro Universitário do Estado do Pará (CESUPA)</p>
<p class="t3">Ambiente: AWS Academy Learner Lab, região <em>us-east-1</em> · Belém, 2026</p>
</div>

## 1 TEMA

O sistema recebe programas em Python enviados por alunos, executa cada programa contra 10 casos de teste, cada caso em um subprocesso isolado com limite de tempo, e devolve a nota de cada um (0 a 10) e o ranking da turma. Os usuários são alunos, que enviam o código e consultam a nota, e o professor, que consulta o ranking. O processamento é demorado (de 1 s a mais de 30 s por programa) e independente entre programas, o que permite executá-lo em paralelo.

O requisito principal é **disponibilidade com carga em rajada**: em uma entrega, dezenas de programas chegam ao mesmo tempo e nenhum pode ser perdido nem corrigido em dobro, mesmo que uma instância de processamento falhe no meio de uma correção. A carga mínima de demonstração é de 50 programas com 10 casos de teste cada.

## 2 ARQUITETURA

O padrão escolhido é **serviço de entrada, fila e trabalhadores**, com consumidores concorrentes na mesma fila (Amazon SQS) e uma segunda fila de eventos de conclusão (do Trabalho para a Entrada). O requisito que o justifica é a duração da correção: como ela demora e chega em rajadas, a Entrada responde de imediato (HTTP 202) e a fila absorve o pico, protege a Entrada e guarda o pedido enquanto um trabalhador falha. As alternativas descartadas estão na seção 8.

<p class="legenda">Figura 1 – Arquitetura da solução, com protocolos, zonas de disponibilidade e localização dos dados</p>

![Diagrama da arquitetura](diagrama.svg)

<p class="fonte">Fonte: elaborada pelos autores (2026). Nota: as duas Entradas são idênticas e as duas instâncias de Trabalho também; cada uma acessa os mesmos serviços (S3, DynamoDB e SQS). As setas aparecem uma única vez por simplicidade.</p>

O fluxo de um pedido é o seguinte. O cliente envia `POST /submissoes` com o cabeçalho `Idempotency-Key`. A Entrada valida o pedido, grava o código no S3, grava o metadado no DynamoDB com escrita condicional, envia a mensagem ao SQS e responde 202. Um Trabalhador recebe a mensagem, registra a posse em `resultados`, executa os 10 casos, grava o resultado, publica o evento de conclusão e só então apaga a mensagem. A Entrada consome o evento e marca a submissão como `CORRIGIDA`.

Em segurança (R8), nenhuma credencial está no código: os serviços usam o papel `LabRole`, pelo perfil `LabInstanceProfile`. O SSH (porta 22) aceita apenas o endereço da equipe, e a porta 8080 da Entrada aceita apenas o grupo de segurança do balanceador. O Trabalho não tem porta de entrada. O código do aluno roda como usuário `sandbox`, sem rede, com limites de CPU, memória e processos. Como os dados ficam em DynamoDB, S3 e SQS, acessados por papel e HTTPS, não há banco com senha nem regra de grupo de segurança para banco.

## 3 SERVIÇOS

<p class="legenda">Tabela 1 – Serviços, responsabilidades, dados, acesso e réplicas</p>

| Serviço | O que faz | Dados que possui | Como é chamado | Cópias e zonas |
|---|---|---|---|---|
| **Entrada** (`entrada/app.py`) | Valida e recebe exercícios e submissões; idempotência; enfileira; consulta status e ranking; consome eventos e projeta o resultado | Tabela `submissoes`; objetos `exercicios/*` e `submissoes/*` no S3 | REST/HTTP na porta 8080, pelo ALB | 2 (`t3.small`): 1a e 1b |
| **Trabalho** (`trabalho/worker.py`) | Consome a fila, deduplica, executa os 10 casos por programa em subprocessos isolados, grava o resultado e publica o evento | Tabela `resultados` (fonte da verdade de “já corrigido”, posse e tentativas) | Fila SQS (sem porta de entrada) | 2 (`t3.medium`): 1a e 1b |
| **ALB** | Balanceia a carga e verifica a saúde (`/saude`, a cada 10 s, 2 falhas) | Nenhum | HTTP na porta 80 | 1a e 1b |

<p class="fonte">Fonte: elaborada pelos autores (2026).</p>

Cada serviço é dono dos próprios dados: a Entrada nunca lê `resultados` e o Trabalho nunca lê `submissoes`. A única ligação entre os dados é o evento de conclusão. A Entrada é implementada em Flask com gunicorn, e o Trabalho em um `ProcessPoolExecutor` com dois processos por vCPU.

**Processamento paralelo (R2).** A carga mínima (50 programas × 10 casos, com 25 corretos, 5 lentos, 5 com defeito, 5 com erro, 5 constantes e 5 com laço infinito) foi corrigida em **25,5 s com uma instância de Trabalho** e em **16,8 s com duas**, ganho de 1,52 vez. Em outra rodada com duas instâncias, o tempo foi de 14,4 s (1,77 vez). O ganho é limitado pela CPU e pelos cinco programas com limite de tempo, que levam cerca de 6 s cada. Nas três rodadas, os 50 programas foram corrigidos e a validação por categoria e a idempotência foram confirmadas.

## 4 COMUNICAÇÃO

Todos os clientes da AWS têm tempo de conexão de 2 s e de leitura de 5 s (30 s no *long polling*), sem nova tentativa interna. A nova tentativa é explícita: até 4 tentativas, com espera de 0,5 s, 1 s e 2 s (0,5 × 2<sup>t</sup>) e variação aleatória de até 0,1 s. Erros lógicos, como `ConditionalCheckFailed`, não são repetidos.

<p class="legenda">Tabela 2 – Chamadas remotas: prazo, tentativas e proteção contra efeito duplicado</p>

| Chamada | Protocolo | Prazo | Tentativas | Como evita efeito duplicado |
|---|---|---|---|---|
| Cliente → ALB → Entrada (`POST /submissoes`) | REST/HTTP | 3 s conexão, 10 s leitura | 4 | `Idempotency-Key` obrigatório; `submissao_id` derivado da chave; `PutItem` condicional; mesma chave devolve o pedido original (200) e, com corpo diferente, 409 |
| Entrada → S3 | HTTPS | 2 s / 5 s | 4 | Chave S3 determinística: reescrever é inofensivo |
| Entrada → DynamoDB `submissoes` | HTTPS | 2 s / 5 s | 4 | Escritas condicionais; nunca regride `CORRIGIDA` |
| Entrada → SQS jobs | HTTPS | 2 s / 5 s | 4 | Entrega *at-least-once*; o Trabalho descarta duplicata. Se o envio falhar, o reenvio com a mesma chave reenfileira |
| SQS jobs → Trabalho | HTTPS (*long polling*) | 2 s / 30 s | 4 | `VisibilityTimeout` de 60 s com *heartbeat* a cada 20 s; fila de mensagens mortas (DLQ) após 5 recebimentos |
| Trabalho → DynamoDB `resultados` | HTTPS | 2 s / 5 s | 4 | Leitura forte de “já concluído” e escrita final condicional: o primeiro resultado vence |
| Trabalho → S3 (leitura) | HTTPS | 2 s / 5 s | 4 | Leitura é idempotente |
| Trabalho → SQS eventos | HTTPS | 2 s / 5 s | 4 | A Entrada aplica o evento de forma idempotente |
| SQS eventos → Entrada | HTTPS (*long polling*) | 2 s / 30 s | 4 | Apaga o evento só depois de gravar a projeção |
| Trabalho → processo do aluno | `subprocess` local | `timeout_s` do exercício (padrão 2 s) por caso | 0 | Cada caso é independente; estouro de tempo é veredito, não falha |

<p class="fonte">Fonte: elaborada pelos autores (2026).</p>

## 5 DADOS E CONSISTÊNCIA

<p class="legenda">Tabela 3 – Localização, réplica e consistência de cada dado</p>

| Dado | Onde fica | Escreve / lê | Réplica | Leitura desatualizada? |
|---|---|---|---|---|
| Código do aluno | S3 `submissoes/{id}.py` | Entrada / Trabalho | S3: 3 ou mais zonas | Não (leitura após escrita forte) |
| Exercício e casos de teste | S3 `exercicios/{id}/casos.json` | Entrada / Entrada e Trabalho | S3: 3 ou mais zonas | Não |
| Metadados e status da submissão | DynamoDB `submissoes` | Entrada / Entrada | DynamoDB: 3 zonas | Não: `GET /submissoes/{id}` usa `ConsistentRead` (primário) |
| Nota de cada programa (sem correção em dobro) | DynamoDB `resultados` (autoritativo) e projeção em `submissoes` | Trabalho / Trabalho; Entrada (projeção) lê para o cliente | DynamoDB: 3 zonas | Autoritativo: não (leitura forte). Projeção: até cerca de 1 a 2 s (latência do evento) |
| Ranking da turma | Derivado de `submissoes` com status `CORRIGIDA` | Ninguém / Entrada | Não se aplica | Sim, eventual (cerca de 1 a 2 s). `?forte=1` usa leitura forte e vai ao primário |
| Fila de jobs e DLQ | SQS `sdp-g-jobs` | Entrada / Trabalho | SQS: várias zonas | Contagens aproximadas; mensagem some só após `DeleteMessage` |
| Fila de eventos | SQS `sdp-g-eventos` | Trabalho / Entrada | SQS: várias zonas | Entrega *at-least-once* |
| Posse e tentativas da execução | DynamoDB `resultados` | Trabalho / Trabalho | DynamoDB: 3 zonas | Não (leitura forte) |

<p class="fonte">Fonte: elaborada pelos autores (2026).</p>

O ranking final de notas deve ser lido com `forte=1` e só depois de a fila esvaziar. A nota de cada programa nunca é desatualizada na fonte: a escrita é condicional (`status <> CONCLUIDO`), então uma mensagem duplicada só republica o evento. Segundo a documentação da AWS (2026), o S3 oferece consistência forte de leitura após escrita e o DynamoDB oferece leitura fortemente consistente por opção.

## 6 FALHAS

<p class="legenda">Tabela 4 – Falhas, efeito percebido pelo usuário e comportamento da arquitetura</p>

| O que falha | O que o usuário percebe | O que a arquitetura faz com o pedido |
|---|---|---|
| **Instância de Trabalho cai com pedido em andamento** | Status em correção por mais cerca de 40 a 60 s; depois chega o resultado correto | Sem *heartbeat*, o `VisibilityTimeout` (60 s) expira e a mensagem reaparece; outro Trabalhador a recebe, assume (`tentativas=2`) e refaz. A escrita condicional garante um só resultado |
| Trabalhador conclui, mas morre antes de apagar a mensagem | Nada | A mensagem reaparece; outro Trabalhador vê `CONCLUIDO`, republica o evento e apaga, sem corrigir em dobro |
| Instância de Entrada cai | No máximo alguns erros 5xx por cerca de 20 s | O ALB marca a instância como *unhealthy* e envia o tráfego à outra; o cliente repete com a mesma `Idempotency-Key` |
| Queda de uma zona inteira (1a) | Capacidade reduzida à metade; sem perda | `entrada-b` e `trabalho-b` (1b) continuam; ALB, SQS, DynamoDB e S3 são multizona |
| Programa de aluno com laço infinito ou abuso | Nota 0, status `TIMEOUT` | Limite de tempo por caso, `SIGKILL` no grupo de processos e limites de CPU, memória e processos |
| SQS ou DynamoDB lento ou indisponível por instantes | Latência maior ou 503 no `POST` | Nova tentativa com espera crescente; se o envio ao SQS falhar, o item fica `RECEBIDA` e o reenvio reenfileira sem duplicar |
| Mensagem que sempre falha | Submissão não corrigida | Após 5 recebimentos, vai para a DLQ sem travar a fila |

<p class="fonte">Fonte: elaborada pelos autores (2026).</p>

**Tempo de recuperação medido (R5).** O script `scripts/teste_falha.sh` enviou uma submissão de cerca de 35 s e, 9 s depois do início, derrubou a instância que a executava com reinício imediato do núcleo (`sysrq`), sem encerramento gracioso. O resultado ficou disponível **87 s após a queda** (cerca de 60 s de `VisibilityTimeout` mais cerca de 35 s de nova execução), com 10 acertos em 10, `tentativas=2` e um único resultado salvo. Uma primeira tentativa com `stop-instances --force` foi descartada como prova, porque o encerramento gracioso deixou o trabalhador terminar o pedido na própria instância.

**Queda de uma Entrada.** O script `scripts/teste_queda_entrada.sh` parou `entrada-a` e consultou o `/saude` a cada cerca de 3 s. A instância saiu de rotação em **25 s**. Nas 52 consultas seguintes, o serviço respondeu 200 em todas, exceto uma com 502 (em +6 s) e uma sem resposta (em +21 s), ambas antes de o ALB retirar o alvo.

## 7 CUSTO

A estimativa mensal foi feita recurso por recurso na AWS Pricing Calculator, em `us-east-1`, sob demanda, Linux, 730 h por mês (AWS, 2026). O total é de **US$ 138,94 por mês**.

<p class="legenda">Tabela 5 – Custo mensal estimado por recurso</p>

| Recurso | Premissa | US$/mês |
|---|---|---:|
| EC2 Entrada (com EBS) | 2 × `t3.small`; 2 volumes gp3 de 8 GB | 31,65 |
| **EC2 Trabalho (com EBS)** | 2 × `t3.medium`; 2 volumes gp3 de 8 GB | **62,02** |
| Application Load Balancer | 1 ALB, cerca de 1 GB/h (1 LCU) | 22,27 |
| IPv4 público | 6 endereços (4 instâncias e 2 do ALB) | 21,90 |
| DynamoDB | Sob demanda, 1 GB, 500 mil gravações e 500 mil leituras | 0,59 |
| SQS | Fila padrão, 1 milhão de requisições | 0,40 |
| S3 | 1 GB, 10 mil PUT e 100 mil GET | 0,11 |
| **Total** | | **138,94** |

<p class="fonte">Fonte: AWS Pricing Calculator (2026).</p>

O item mais caro são as duas instâncias de Trabalho, com US$ 62,02 (cerca de 45% do total), ligadas 24 horas por dia embora a correção ocorra em rajadas. A equipe colocaria o Trabalho em um grupo de escalonamento automático com mínimo 0, guiado pelo número de mensagens na fila, e usaria instâncias Spot. Com os trabalhadores ligados cerca de 160 h por mês, as instâncias passariam de US$ 60,74 para 2 × 0,0416 × 160 = US$ 13,31, uma economia de US$ 47,43 (78% do item) e total de cerca de US$ 91,5. A fila torna a interrupção Spot segura, pois a mensagem reaparece.

## 8 ALTERNATIVAS DESCARTADAS

<p class="legenda">Tabela 6 – Decisões de projeto e alternativas descartadas</p>

| Decisão | Alternativa descartada | Motivo do descarte |
|---|---|---|
| Como a Entrada passa o trabalho ao Trabalho | REST síncrono direto | A correção leva de 1 s a mais de 30 s e a conexão ficaria presa. Sem fila, uma queda perderia o pedido, e sob rajada a Entrada ficaria sem proteção. Exigiria também balanceador interno e descoberta de serviço |
| Separação da execução do código do aluno | Monolito, no mesmo processo da API | Um laço infinito ou *fork bomb* derrubaria a API inteira; não atende a R1 nem a R5 |
| Onde guardar metadados e resultados | RDS Multi-AZ | Exigiria senha, grupo de segurança de banco e mais de 10 min de criação. O acesso é por chave; o DynamoDB atende, replica em 3 zonas e dispensa credencial |
| Tipo de fila | SQS FIFO | Menor vazão e custo maior; a ordem não é necessária. A deduplicação é feita pela aplicação, o que também cobre duplicação por *visibility timeout* |
| Onde rodam os serviços | Contêineres (ECS/Fargate) | Complexidade e permissões extras no Learner Lab; EC2 com `systemd` é suficiente e simples de demonstrar |

<p class="fonte">Fonte: elaborada pelos autores (2026).</p>

## 9 USO DE IA

A ferramenta usada foi o Claude (Anthropic), no VS Code (Claude Code), modelo Claude Sonnet 5.5. Ela auxiliou na revisão e na estruturação do código e dos scripts (`entrada/`, `trabalho/`, `carga/` e `scripts/`) e na revisão do texto deste documento. As decisões de arquitetura e o texto do documento são da equipe. Todo trecho revisado ou estruturado com apoio da IA foi lido, executado e compreendido pela equipe, e cada integrante é capaz de explicá-lo na arguição individual.

## REFERÊNCIAS

<div class="ref" markdown="1">

AMAZON WEB SERVICES. **AWS Pricing Calculator**: estimativa salva do projeto. Disponível em: https://calculator.aws/#/estimate?id=561ee21463b5c24a86e3fd2ec96ebcb87231aef3. Acesso em: 6 dez. 2026.

AMAZON WEB SERVICES. **Amazon DynamoDB Developer Guide**: read consistency. Disponível em: https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html. Acesso em: 6 dez. 2026.

AMAZON WEB SERVICES. **Amazon Simple Storage Service User Guide**: Amazon S3 data consistency model. Disponível em: https://docs.aws.amazon.com/AmazonS3/latest/userguide/Welcome.html#ConsistencyModel. Acesso em: 6 dez. 2026.

AMAZON WEB SERVICES. **Amazon SQS Developer Guide**: visibility timeout. Disponível em: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html. Acesso em: 6 dez. 2026.

</div>
