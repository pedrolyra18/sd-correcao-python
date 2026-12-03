"""Servico de ENTRADA (REST).

Responsabilidades (e dados proprios):
  * valida e recebe submissoes e exercicios;
  * idempotencia via cabecalho Idempotency-Key (PutItem condicional);
  * dono da tabela `submissoes` (metadados + status + projecao do resultado);
  * enfileira o trabalho no SQS e consome a fila de EVENTOS de conclusao;
  * expoe status/resultado, ranking da turma e /saude.
"""
import hashlib
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.config import Config
from botocore.exceptions import ClientError
from flask import Flask, jsonify, request

from resiliencia import com_retry

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s entrada %(message)s")
log = logging.getLogger("entrada")

BUCKET = os.environ["BUCKET"]
TAB_SUB = os.environ["TABELA_SUBMISSOES"]
FILA_JOBS = os.environ["FILA_JOBS_URL"]
FILA_EVENTOS = os.environ["FILA_EVENTOS_URL"]
INSTANCIA = socket.gethostname()

MAX_CODIGO = 64 * 1024
ID_RE = re.compile(r"[a-z0-9_-]{1,40}")
NS = uuid.UUID("6f1c2c1e-0d4a-4a52-9a53-5a1d5c3b7e10")  # namespace do uuid5

# Timeouts curtos e sem retry interno: o retry e feito em resiliencia.com_retry
CFG_CURTO = Config(connect_timeout=2, read_timeout=5,
                   retries={"mode": "standard", "total_max_attempts": 1})
CFG_LONGO = Config(connect_timeout=2, read_timeout=30,
                   retries={"mode": "standard", "total_max_attempts": 1})
s3 = boto3.client("s3", config=CFG_CURTO)
sqs = boto3.client("sqs", config=CFG_CURTO)
sqs_longo = boto3.client("sqs", config=CFG_LONGO)  # long polling da fila de eventos
tabela = boto3.resource("dynamodb", config=CFG_CURTO).Table(TAB_SUB)

app = Flask(__name__)


# ----------------------------------------------------------------- utilidades
def agora():
    return int(time.time() * 1000)


def limpar(o):
    """Decimal (DynamoDB) -> int/float serializavel."""
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    if isinstance(o, dict):
        return {k: limpar(v) for k, v in o.items()}
    if isinstance(o, list):
        return [limpar(v) for v in o]
    return o


def erro(codigo, msg):
    return jsonify(erro=msg), codigo


def publico(item):
    """Remove campos internos e calcula a nota (0-10)."""
    it = limpar(dict(item))
    for k in ("hash", "s3_codigo"):
        it.pop(k, None)
    if it.get("total"):
        it["nota"] = round(it["acertos"] / it["total"] * 10, 2)
    return it


def exercicio_existe(ex):
    try:
        com_retry(s3.head_object, Bucket=BUCKET, Key=f"exercicios/{ex}/casos.json")
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def buscar(sid):
    # ConsistentRead=True: status de UMA submissao sempre vem do primario
    return com_retry(tabela.get_item, Key={"submissao_id": sid},
                     ConsistentRead=True).get("Item")


def enfileirar(item):
    """Envia ao SQS (at-least-once; o trabalhador deduplica) e marca ENFILEIRADA."""
    corpo = {"submissao_id": item["submissao_id"],
             "exercicio_id": item["exercicio_id"],
             "s3_codigo": item["s3_codigo"], "enviado_em": agora()}
    com_retry(sqs.send_message, QueueUrl=FILA_JOBS, MessageBody=json.dumps(corpo))
    try:
        com_retry(
            tabela.update_item,
            Key={"submissao_id": item["submissao_id"]},
            UpdateExpression="SET #s = :e, enfileirado_em = :t",
            ConditionExpression="#s = :r",   # nunca regride CORRIGIDA -> ENFILEIRADA
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":e": "ENFILEIRADA", ":r": "RECEBIDA", ":t": agora()})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    log.info("submissao %s enfileirada", item["submissao_id"])


def reenvio(existente, h):
    """Mesma Idempotency-Key: devolve o pedido original (nunca cria outro)."""
    if existente.get("hash") != h:
        return erro(409, "Idempotency-Key ja usada com conteudo diferente")
    if existente.get("status") == "RECEBIDA":  # caiu antes de enfileirar: completa
        enfileirar(existente)
        existente = buscar(existente["submissao_id"]) or existente
    return jsonify(publico(existente)), 200


# ------------------------------------------------------------------ endpoints
@app.get("/saude")
def saude():
    if request.args.get("profundo"):
        try:
            tabela.load()
        except Exception as e:  # noqa
            return jsonify(status="degradado", erro=str(e)), 503
    return jsonify(status="ok", servico="entrada", instancia=INSTANCIA)


@app.post("/exercicios")
def criar_exercicio():
    d = request.get_json(silent=True) or {}
    ex = str(d.get("id", ""))
    casos = d.get("casos")
    timeout_s = d.get("timeout_s", 2)
    if not ID_RE.fullmatch(ex):
        return erro(422, "id invalido (use a-z, 0-9, _ ou -, ate 40 caracteres)")
    if not isinstance(casos, list) or not 1 <= len(casos) <= 50:
        return erro(422, "casos deve ser uma lista com 1 a 50 itens")
    for c in casos:
        if not (isinstance(c, dict) and isinstance(c.get("entrada"), str)
                and isinstance(c.get("saida"), str)):
            return erro(422, "cada caso precisa de 'entrada' e 'saida' (texto)")
    if not isinstance(timeout_s, (int, float)) or not 0.5 <= timeout_s <= 30:
        return erro(422, "timeout_s deve estar entre 0.5 e 30")
    corpo = json.dumps({"timeout_s": timeout_s, "casos": casos})
    com_retry(s3.put_object, Bucket=BUCKET, Key=f"exercicios/{ex}/casos.json",
              Body=corpo.encode(), ContentType="application/json")
    return jsonify(id=ex, casos=len(casos), timeout_s=timeout_s), 201


@app.post("/submissoes")
def enviar():
    chave = (request.headers.get("Idempotency-Key") or "").strip()
    if not 8 <= len(chave) <= 128:
        return erro(400, "cabecalho Idempotency-Key obrigatorio (8 a 128 caracteres)")
    d = request.get_json(silent=True) or {}
    aluno = str(d.get("aluno", "")).strip()
    ex = str(d.get("exercicio_id", "")).strip()
    codigo = d.get("codigo")
    if not 1 <= len(aluno) <= 80:
        return erro(422, "aluno obrigatorio (ate 80 caracteres)")
    if not ID_RE.fullmatch(ex):
        return erro(422, "exercicio_id invalido")
    if not isinstance(codigo, str) or not codigo.strip():
        return erro(422, "codigo obrigatorio (texto Python)")
    if len(codigo.encode("utf-8")) > MAX_CODIGO:
        return erro(413, "codigo maior que 64 KB")
    try:
        compile(codigo, "<aluno>", "exec")   # so compila, NUNCA executa
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        return erro(422, f"codigo Python invalido: {e}")
    if not exercicio_existe(ex):
        return erro(404, "exercicio inexistente")

    sid = str(uuid.uuid5(NS, chave))        # id deterministico a partir da chave
    h = hashlib.sha256(f"{aluno}|{ex}|{codigo}".encode()).hexdigest()

    existente = buscar(sid)
    if existente:
        return reenvio(existente, h)

    s3_codigo = f"submissoes/{sid}.py"      # chave deterministica => PUT idempotente
    com_retry(s3.put_object, Bucket=BUCKET, Key=s3_codigo, Body=codigo.encode())
    item = {"submissao_id": sid, "chave_idempotencia": chave, "aluno": aluno,
            "exercicio_id": ex, "status": "RECEBIDA", "criado_em": agora(),
            "hash": h, "s3_codigo": s3_codigo}
    try:
        com_retry(tabela.put_item, Item=item,
                  ConditionExpression=Attr("submissao_id").not_exists())  # "UNIQUE"
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return reenvio(buscar(sid), h)   # corrida entre duas instancias
        raise
    enfileirar(item)
    resp = jsonify(publico(buscar(sid) or item))
    resp.status_code = 202
    resp.headers["Location"] = f"/submissoes/{sid}"
    return resp


@app.get("/submissoes/<sid>")
def consultar(sid):
    item = buscar(sid)
    if not item:
        return erro(404, "submissao nao encontrada")
    return jsonify(publico(item))


@app.get("/ranking")
def ranking():
    """Ranking da turma: melhor nota de cada aluno por exercicio, somada/mediada.

    Leitura DERIVADA e eventualmente consistente (Scan sem ConsistentRead).
    Com ?forte=1 usa leitura fortemente consistente (custa 2x em RCU).
    """
    ex = request.args.get("exercicio")
    forte = request.args.get("forte") == "1"
    filtro = Attr("status").eq("CORRIGIDA")
    if ex:
        filtro = filtro & Attr("exercicio_id").eq(ex)
    itens, chave = [], None
    while True:
        kw = {"FilterExpression": filtro, "ConsistentRead": forte}
        if chave:
            kw["ExclusiveStartKey"] = chave
        r = com_retry(tabela.scan, **kw)
        itens += r["Items"]
        chave = r.get("LastEvaluatedKey")
        if not chave:
            break
    melhor = {}   # (aluno, exercicio) -> melhor nota
    for it in map(limpar, itens):
        nota = it["acertos"] / it["total"] * 10 if it.get("total") else 0
        k = (it["aluno"], it["exercicio_id"])
        melhor[k] = max(melhor.get(k, 0), nota)
    por_aluno = {}
    for (aluno, _ex), nota in melhor.items():
        por_aluno.setdefault(aluno, []).append(nota)
    linhas = [{"aluno": a, "exercicios": len(n), "nota_total": round(sum(n), 2),
               "nota_media": round(sum(n) / len(n), 2)} for a, n in por_aluno.items()]
    linhas.sort(key=lambda x: (-x["nota_media"], -x["nota_total"], x["aluno"]))
    for i, l in enumerate(linhas, 1):
        l["posicao"] = i
    return jsonify(consistencia="forte" if forte else "eventual",
                   gerado_em=agora(), ranking=linhas)


# ------------------------------------------- consumidor de eventos (resultado)
def aplicar_evento(ev):
    """Projeta o resultado do trabalhador na tabela `submissoes` (idempotente)."""
    try:
        com_retry(
            tabela.update_item,
            Key={"submissao_id": ev["submissao_id"]},
            UpdateExpression=("SET #s = :c, acertos = :a, #tot = :t, casos = :cs, "
                              "tempo_ms = :tm, worker_id = :w, concluido_ms = :cm"),
            ConditionExpression="attribute_exists(submissao_id)",
            ExpressionAttributeNames={"#s": "status", "#tot": "total"},   # "total" e palavra reservada
            ExpressionAttributeValues={
                ":c": "CORRIGIDA", ":a": int(ev["acertos"]), ":t": int(ev["total"]),
                ":cs": ev["casos"], ":tm": int(ev["tempo_ms"]),
                ":w": ev["worker_id"], ":cm": int(ev["concluido_ms"])})
        log.info("resultado aplicado: %s acertos=%s/%s worker=%s", ev["submissao_id"],
                 ev["acertos"], ev["total"], ev["worker_id"])
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        log.warning("evento de submissao desconhecida descartado: %s", ev["submissao_id"])


def consumir_eventos():
    while True:
        try:
            r = com_retry(sqs_longo.receive_message, QueueUrl=FILA_EVENTOS,
                          MaxNumberOfMessages=10, WaitTimeSeconds=10)
            for m in r.get("Messages", []):
                aplicar_evento(json.loads(m["Body"]))
                # so apaga o evento depois de gravar a projecao
                com_retry(sqs.delete_message, QueueUrl=FILA_EVENTOS,
                          ReceiptHandle=m["ReceiptHandle"])
        except Exception:  # noqa - o consumidor nunca pode morrer
            log.exception("erro no consumidor de eventos; tentando de novo em 2s")
            time.sleep(2)


if os.environ.get("INICIAR_CONSUMIDOR", "1") == "1":
    threading.Thread(target=consumir_eventos, name="eventos", daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
