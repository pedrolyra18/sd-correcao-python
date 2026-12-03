import logging
import random
import time

from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger("resiliencia")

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
    for t in range(tentativas):
        try:
            return fn(*args, **kwargs)
        except ClientError as e:
            codigo = e.response.get("Error", {}).get("Code", "")
            if codigo in NAO_RETENTAVEIS or t == tentativas - 1:
                raise
            erro = e
        except BotoCoreError as e:
            if t == tentativas - 1:
                raise
            erro = e
        espera = base * 2 ** t + random.uniform(0, 0.1)
        log.warning("falha em %s (%s); tentativa %d/%d; nova tentativa em %.2fs",
                    getattr(fn, "__name__", fn), erro, t + 1, tentativas, espera)
        time.sleep(espera)
