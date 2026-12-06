# Correção Automática de Exercícios de Programação (Tema G) — Sistemas Distribuídos e Paralelos (CESUPA)

Equipe: João Pedro Silva, Pedro Lyra, Noam Geraldo e Rodrigo Marque.
Ambiente: AWS Academy Learner Lab, `us-east-1`, papel `LabRole` via `LabInstanceProfile`.

Alunos enviam programas Python; o sistema executa cada programa contra 10 casos de teste, cada caso
em um subprocesso isolado com *timeout*, vários programas em paralelo, e devolve a nota (0–10).

```
Cliente ──HTTP──► ALB ──► Entrada (2 inst., 1a/1b) ──► S3 (código, casos)
                              │  └─► DynamoDB `submissoes`
                              ▼
                     SQS jobs (+DLQ) ──► Trabalho (2 inst., 1a/1b; pool de processos)
                              ▲              │ └─► DynamoDB `resultados`, S3
                              │              ▼
                     SQS eventos ◄────── resultado concluído (Entrada projeta em `submissoes`)
```

Documentação completa (Seções 1–9 e PDF em `docs/DOCUMENTO.pdf`): [`docs/DOCUMENTO.md`](docs/DOCUMENTO.md) ·
Roteiro de apresentação e arguição: [`docs/APRESENTACAO.md`](docs/APRESENTACAO.md)

## Estrutura

```
.
├── README.md
├── docs/            DOCUMENTO.md (seções 1-9) e APRESENTACAO.md
├── entrada/         Serviço de Entrada (Flask): app.py, resiliencia.py
├── trabalho/        Serviço de Trabalho: worker.py, executor.py, resiliencia.py
├── carga/           gerar_carga.py  (50 programas x 10 casos; demo de falha)
└── scripts/         config.sh deploy.sh start_session.sh cleanup.sh
                     escala_trabalhadores.sh teste_falha.sh atualizar_codigo.sh userdata_base.sh
```

## Pré-requisitos

* Learner Lab iniciado ("Start Lab") e AWS CLI com as credenciais da sessão (use o **AWS CloudShell**
  ou copie as credenciais do "AWS Details" para o seu terminal — **nunca** as grave no repositório).
* `bash`, `curl`, `python3` (+ `pip install -r carga/requirements.txt` para o gerador de carga).

## 1. Implantação (1 comando, sem passos manuais no console)

```bash
git clone <URL-do-repositorio> && cd sd-correcao-python
./scripts/deploy.sh                 # força o IP:  SSH_CIDR=200.10.20.30/32 ./scripts/deploy.sh
export API=http://<DNS-do-ALB-impresso-no-final>
curl $API/saude
```

O script cria: 3 Security Groups, bucket S3, 2 tabelas DynamoDB, 3 filas SQS (jobs, eventos, DLQ),
par de chaves SSH, 2 instâncias de **entrada** e 2 de **trabalho** (uma em `us-east-1a`, outra em
`us-east-1b`), ALB com *health check* em `/saude`. É idempotente: pode ser repetido.
O primeiro boot leva ~3–5 min (instala dependências); o script espera os alvos ficarem *healthy*.

**A cada nova sessão do Lab** (as instâncias são paradas ao fim da sessão): `./scripts/start_session.sh`.

## 2. Enviar um pedido de teste

```bash
# cria o exercício (10 casos em produção; 1 aqui por brevidade)
curl -s -X POST $API/exercicios -H 'Content-Type: application/json' \
  -d '{"id":"soma","timeout_s":2,"casos":[{"entrada":"1 2\n","saida":"3\n"},{"entrada":"-5 3\n","saida":"-2\n"}]}'

# envia um programa (Idempotency-Key obrigatório; repetir a mesma chave NÃO cria outro pedido)
curl -s -X POST $API/submissoes -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-0001-joao' \
  -d '{"aluno":"joao","exercicio_id":"soma","codigo":"a,b=map(int,input().split())\nprint(a+b)"}'

curl -s $API/submissoes/<submissao_id>      # status e nota
curl -s "$API/ranking"                       # ranking da turma (eventual); ?forte=1 = leitura forte
```

Carga completa (50 programas × 10 casos, com loops infinitos, erros e lentos):

```bash
python3 carga/gerar_carga.py gerar                   # só grava os arquivos em carga/saida/ (inspeção)
python3 carga/gerar_carga.py executar --api $API     # envia, aguarda e imprime tempo + validação
```

## 3. Medição de desempenho (R2): 1 instância × 2 instâncias

```bash
./scripts/escala_trabalhadores.sh 1
python3 carga/gerar_carga.py executar --api $API --run um      # anote TEMPO_TOTAL_S
./scripts/escala_trabalhadores.sh 2                              # aguarde ~30 s
python3 carga/gerar_carga.py executar --api $API --run dois    # anote TEMPO_TOTAL_S
```

Use `--run` diferente a cada rodada (muda as `Idempotency-Key`; com a mesma chave o sistema,
corretamente, **não** corrige de novo). Preencha a medição da Seção 3 do documento.

## 4. Teste de falha (R5) — pedido > 30 s

```bash
./scripts/teste_falha.sh
```

Envia uma submissão de ~35 s, descobre qual instância a está executando, **derruba essa instância**
(reboot imediato do kernel via `sysrq`, sem encerramento gracioso), mede o tempo até o resultado aparecer e mostra no DynamoDB
`tentativas=2` e um único resultado. Acompanhe os logs em outra aba:
`ssh -i sdp-g-key.pem ec2-user@<ip> 'sudo journalctl -u sdp-trabalho -f'`.

## 5. Remoção de todos os recursos

```bash
./scripts/cleanup.sh        # pede confirmação; --sim para não perguntar
```

Remove ALB, target group, instâncias, filas, tabelas, bucket, Security Groups e chave SSH e imprime uma verificação final.

## Segurança (R8) em uma linha

Sem credenciais no código (tudo via `LabInstanceProfile`); SSH só do IP da equipe; entrada só aceita 8080 vindo do
SG do ALB; trabalhador sem nenhuma porta de entrada; código de aluno roda como usuário `sandbox` sem rede, com limites de CPU/memória/processos.
