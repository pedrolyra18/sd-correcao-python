"""Servico de TRABALHO (trabalhador de correcao).

  * consome a fila SQS de jobs (varias instancias, em AZs diferentes);
  * processa varios programas EM PARALELO (pool de processos) e cada caso de
    teste em subprocesso isolado com timeout (ver executor.py);
  * dono da tabela `resultados` (fonte da verdade de "ja corrigido");
  * idempotencia: se ja CONCLUIDO, so republica o evento e descarta a duplicata;
    gravacao final condicional => o primeiro resultado vence (nunca ha 2);
  * a mensagem so e apagada DEPOIS de salvar o resultado e publicar o evento;
  * heartbeat prorroga o VisibilityTimeout enquanto o programa roda; se a
    instancia morrer, a mensagem reaparece e outro trabalhador a assume.
"""
import json
import logging
import os
import signal
import socket
import time
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from decimal import Decimal

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from executor import corrigir_programa
from resiliencia import com_retry

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s trabalho %(message)s")
log = logging.getLogger("trabalho")

BUCKET = os.environ["BUCKET"]
TAB_RES = os.environ["TABELA_RESULTADOS"]
FILA_JOBS = os.environ["FILA_JOBS_URL"]
FILA_EVENTOS = os.environ["FILA_EVENTOS_URL"]
PROCS = int(os.environ.get("WORKER_PROCS") or (os.cpu_count() or 1) * 2)
VISIBILITY_S = int(os.environ.get("VISIBILITY_S", "60"))
HEARTBEAT_S = int(os.environ.get("HEARTBEAT_S", "20"))
MAX_PROC_S = int(os.environ.get("MAX_PROCESSAMENTO_S", "600"))
SANDBOX_USER = os.environ.get("SANDBOX_USER", "sandbox") if os.geteuid() == 0 else None

CFG_CURTO = Config(connect_timeout=2, read_timeout=5,
                   retries={"mode": "standard", "total_max_attempts": 1})
CFG_LONGO = Config(connect_timeout=2, read_timeout=30,
                   retries={"mode": "standard", "total_max_attempts": 1})
s3 = boto3.client("s3", config=CFG_CURTO)
sqs = boto3.client("sqs", config=CFG_CURTO)
sqs_longo = boto3.client("sqs", config=CFG_LONGO)
tab = boto3.resource("dynamodb", config=CFG_CURTO).Table(TAB_RES)


def agora():
    return int(time.time() * 1000)


def inteiro(v):
    return int(v) if isinstance(v, Decimal) else v


def limpar(o):
    if isinstance(o, Decimal):
        return int(o)
    if isinstance(o, dict):
        return {k: limpar(v) for k, v in o.items()}
    if isinstance(o, list):
        return [limpar(v) for v in o]
    return o


def descobrir_id():
    """ID da instancia EC2 (IMDSv2); serve de worker_id nos logs e no resultado."""
    try:
        r = urllib.request.Request("http://169.254.169.254/latest/api/token", method="PUT",
                                   headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        tok = urllib.request.urlopen(r, timeout=2).read().decode()
        r = urllib.request.Request("http://169.254.169.254/latest/meta-data/instance-id",
                                   headers={"X-aws-ec2-metadata-token": tok})
        return urllib.request.urlopen(r, timeout=2).read().decode()
    except Exception:  # noqa
        return socket.gethostname()


WORKER_ID = descobrir_id()
N_COND = "ConditionalCheckFailedException"


class Trabalhador:
    def __init__(self):
        self.pool = ProcessPoolExecutor(max_workers=PROCS)
        self.inflight = {}      # future -> info
        self.ultimo_hb = time.monotonic()
        self.parar = False

    # ------------------------------------------------------------- SQS
    def receber(self, n, espera):
        r = com_retry(sqs_longo.receive_message, QueueUrl=FILA_JOBS,
                      MaxNumberOfMessages=n, WaitTimeSeconds=espera,
                      AttributeNames=["ApproximateReceiveCount"])
        return r.get("Messages", [])

    def apagar(self, msg):
        com_retry(sqs.delete_message, QueueUrl=FILA_JOBS, ReceiptHandle=msg["ReceiptHandle"])

    def publicar(self, item):
        ev = {"submissao_id": item["submissao_id"], "acertos": inteiro(item["acertos"]),
              "total": inteiro(item["total"]), "casos": limpar(item["casos"]),
              "tempo_ms": inteiro(item["tempo_ms"]), "worker_id": item["worker_id"],
              "concluido_ms": inteiro(item["concluido_ms"])}
        com_retry(sqs.send_message, QueueUrl=FILA_EVENTOS, MessageBody=json.dumps(ev))

    # ---------------------------------------------------------- fluxo
    def tratar(self, msg):
        corpo = json.loads(msg["Body"])
        sid = corpo["submissao_id"]
        n = msg["Attributes"].get("ApproximateReceiveCount", "?")
        log.info("recebida %s (recebimentos=%s)", sid, n)
        item = com_retry(tab.get_item, Key={"submissao_id": sid}, ConsistentRead=True).get("Item")
        if item and item.get("status") == "CONCLUIDO":
            log.info("%s ja corrigida: descartando duplicata (nao corrige em dobro)", sid)
            self.publicar(item)      # garante que a entrada recebeu o evento
            self.apagar(msg)
            return
        try:
            com_retry(
                tab.update_item, Key={"submissao_id": sid},
                UpdateExpression="SET #s = :e, worker_id = :w, inicio_ms = :i ADD tentativas :um",
                ConditionExpression="attribute_not_exists(#s) OR #s <> :c",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":e": "EM_EXECUCAO", ":c": "CONCLUIDO",
                                           ":w": WORKER_ID, ":i": agora(), ":um": 1})
        except ClientError as e:
            if e.response["Error"]["Code"] == N_COND:   # concluida entre os dois passos
                self.apagar(msg)
                return
            raise
        codigo = com_retry(s3.get_object, Bucket=BUCKET, Key=corpo["s3_codigo"])["Body"].read().decode()
        cfg = json.loads(com_retry(
            s3.get_object, Bucket=BUCKET,
            Key=f"exercicios/{corpo['exercicio_id']}/casos.json")["Body"].read())
        fut = self.pool.submit(corrigir_programa, codigo, cfg["casos"],
                               float(cfg.get("timeout_s", 2)), SANDBOX_USER)
        self.inflight[fut] = {"msg": msg, "sid": sid, "inicio": time.monotonic()}
        log.info("%s em execucao (%d/%d processos ocupados)", sid, len(self.inflight), PROCS)

    def finalizar(self, fut, info):
        sid = info["sid"]
        try:
            res = fut.result()
        except BrokenProcessPool:
            log.error("pool quebrou ao corrigir %s; recriando (mensagem volta para a fila)", sid)
            if getattr(self.pool, "_broken", True):   # recria uma unica vez
                self.pool = ProcessPoolExecutor(max_workers=PROCS)
            return
        except Exception:  # noqa
            log.exception("falha ao corrigir %s; mensagem volta para a fila", sid)
            return
        fim = agora()
        try:
            com_retry(
                tab.update_item, Key={"submissao_id": sid},
                UpdateExpression=("SET #s = :c, acertos = :a, #tot = :t, casos = :cs, "
                                  "tempo_ms = :tm, concluido_ms = :f, worker_id = :w"),
                ConditionExpression="attribute_not_exists(#s) OR #s <> :c",
                ExpressionAttributeNames={"#s": "status", "#tot": "total"},   # "total" e palavra reservada
                ExpressionAttributeValues={
                    ":c": "CONCLUIDO", ":a": res["acertos"], ":t": res["total"],
                    ":cs": res["casos"], ":tm": res["tempo_ms"], ":f": fim, ":w": WORKER_ID})
            item = {"submissao_id": sid, "acertos": res["acertos"], "total": res["total"],
                    "casos": res["casos"], "tempo_ms": res["tempo_ms"],
                    "worker_id": WORKER_ID, "concluido_ms": fim}
            log.info("%s concluida: %d/%d em %d ms", sid, res["acertos"], res["total"],
                     res["tempo_ms"])
        except ClientError as e:
            if e.response["Error"]["Code"] != N_COND:
                raise
            item = com_retry(tab.get_item, Key={"submissao_id": sid},
                             ConsistentRead=True)["Item"]
            log.warning("%s: outro trabalhador concluiu antes; mantendo o 1o resultado", sid)
        self.publicar(item)          # 1) resultado salvo  2) evento publicado
        self.apagar(info["msg"])     # 3) so entao apaga a mensagem

    def heartbeat(self):
        if time.monotonic() - self.ultimo_hb < HEARTBEAT_S:
            return
        self.ultimo_hb = time.monotonic()
        for info in self.inflight.values():
            if time.monotonic() - info["inicio"] > MAX_PROC_S:
                log.error("%s excedeu %ds; deixando a mensagem expirar", info["sid"], MAX_PROC_S)
                continue
            try:
                com_retry(sqs.change_message_visibility, QueueUrl=FILA_JOBS,
                          ReceiptHandle=info["msg"]["ReceiptHandle"],
                          VisibilityTimeout=VISIBILITY_S, tentativas=2)
            except Exception as e:  # noqa
                log.warning("heartbeat falhou para %s: %s", info["sid"], e)

    def executar(self):
        log.info("iniciado worker_id=%s processos=%d visibilidade=%ds sandbox=%s",
                 WORKER_ID, PROCS, VISIBILITY_S, SANDBOX_USER)
        try:   # parada graciosa (systemctl stop): termina o que está em execução
            signal.signal(signal.SIGTERM, lambda *_: setattr(self, "parar", True))
        except ValueError:   # fora da thread principal (testes)
            pass
        while not (self.parar and not self.inflight):
            try:
                livres = PROCS - len(self.inflight)
                if livres > 0 and not self.parar:
                    for m in self.receber(min(livres, 10), 1 if self.inflight else 10):
                        try:
                            self.tratar(m)
                        except Exception:  # noqa
                            log.exception("erro ao tratar mensagem; ela voltara a fila")
                if self.inflight:
                    feitos, _ = wait(list(self.inflight), timeout=0.5, return_when=FIRST_COMPLETED)
                    for f in feitos:
                        info = self.inflight.pop(f)
                        try:
                            self.finalizar(f, info)
                        except Exception:  # noqa
                            log.exception("erro ao finalizar %s; mensagem voltara a fila", info["sid"])
                    self.heartbeat()
            except Exception:  # noqa
                log.exception("erro no loop principal")
                time.sleep(2)
        log.info("encerrado")


if __name__ == "__main__":
    if SANDBOX_USER:
        import pwd
        try:
            pwd.getpwnam(SANDBOX_USER)
        except KeyError:   # falha cedo: nunca executar codigo de aluno como root
            raise SystemExit(f"usuario '{SANDBOX_USER}' nao existe; abortando por seguranca")
    Trabalhador().executar()
