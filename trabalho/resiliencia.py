"""R3 - Retry com backoff exponencial para chamadas remotas (AWS SDK).

Todo cliente boto3 deste servico e criado com timeouts curtos e SEM retry
interno (total_max_attempts=1); o controle de tentativas fica aqui, de forma
explicita: espera = 0.5 * 2**tentativa (+ jitter de ate 100 ms).
"""
import logging
import random
import time

from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger("resiliencia")

# Erros que nao adianta repetir (erro logico, nao de rede/capacidade).
NAO_RETENTAVEIS = {
    "ConditionalCheckFailedException",
    "ValidationException",
    "AccessDeniedException",
    "ResourceNotFoundException",
    "NoSuchKey",
    "NoSuchBucket",
    "404",
    "NotFound",
    "AWS.SimpleQueueService.NonExistentQueue",
    "ReceiptHandleIsInvalid",
}


def com_retry(fn, *args, tentativas=4, base=0.5, **kwargs):
    """Executa fn(*args, **kwargs) com ate `tentativas` tentativas."""
    for t in range(tentativas):
        try:
            return fn(*args, **kwargs)
        except ClientError as e:
            codigo = e.response.get("Error", {}).get("Code", "")
            if codigo in NAO_RETENTAVEIS or t == tentativas - 1:
                raise
            erro = e
        except BotoCoreError as e:  # timeout, conexao, DNS...
            if t == tentativas - 1:
                raise
            erro = e
        espera = base * 2 ** t + random.uniform(0, 0.1)
        log.warning("falha em %s (%s); tentativa %d/%d; nova tentativa em %.2fs",
                    getattr(fn, "__name__", fn), erro, t + 1, tentativas, espera)
        time.sleep(espera)
