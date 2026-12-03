#!/usr/bin/env bash
# REMOVE TODOS os recursos do projeto (rodar depois da apresentação para não gastar crédito).
# Uso: ./scripts/cleanup.sh        (pede confirmação)   |   ./scripts/cleanup.sh --sim
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

if [ "${1:-}" != "--sim" ]; then
  read -r -p "Apagar ALB, instâncias, filas, tabelas, bucket $BUCKET e SGs do projeto $PROJ? [digite 'apagar'] " R
  [ "$R" = "apagar" ] || { echo "cancelado"; exit 1; }
fi

# 1) ALB, listeners e target group
ALB_ARN="$(aws elbv2 describe-load-balancers --names "$ALB_NOME" --query 'LoadBalancers[0].LoadBalancerArn' --output text 2>/dev/null)"
if [ -n "$ALB_ARN" ] && [ "$ALB_ARN" != "None" ]; then
  for L in $(aws elbv2 describe-listeners --load-balancer-arn "$ALB_ARN" --query 'Listeners[].ListenerArn' --output text); do
    aws elbv2 delete-listener --listener-arn "$L"
  done
  aws elbv2 delete-load-balancer --load-balancer-arn "$ALB_ARN" && log "ALB removido"
  aws elbv2 wait load-balancers-deleted --load-balancer-arns "$ALB_ARN" 2>/dev/null
fi
TG_ARN="$(aws elbv2 describe-target-groups --names "$TG_NOME" --query 'TargetGroups[0].TargetGroupArn' --output text 2>/dev/null)"
if [ -n "$TG_ARN" ] && [ "$TG_ARN" != "None" ]; then
  aws elbv2 delete-target-group --target-group-arn "$TG_ARN" && log "target group removido"
fi

# 2) Instâncias EC2
IDS="$(instancias pending,running,stopping,stopped)"
if [ -n "$IDS" ]; then
  # shellcheck disable=SC2086
  aws ec2 terminate-instances --instance-ids $IDS >/dev/null
  # shellcheck disable=SC2086
  aws ec2 wait instance-terminated --instance-ids $IDS && log "instâncias terminadas: $IDS"
fi

# 3) Filas SQS
for F in "$FILA_JOBS" "$FILA_EVENTOS" "$FILA_DLQ"; do
  U="$(aws sqs get-queue-url --queue-name "$F" --query QueueUrl --output text 2>/dev/null)"
  [ -n "$U" ] && aws sqs delete-queue --queue-url "$U" && log "fila $F removida"
done

# 4) Tabelas DynamoDB
for T in "$TAB_SUB" "$TAB_RES"; do
  aws dynamodb delete-table --table-name "$T" >/dev/null 2>&1 && log "tabela $T removida"
done

# 5) Bucket S3 (esvazia e remove)
if aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  aws s3 rb "s3://$BUCKET" --force >/dev/null && log "bucket $BUCKET removido"
fi

# 6) Security Groups (as ENIs do ALB demoram a soltar: tenta por até ~3 min)
for NOME in "$SG_ALB_NOME" "$SG_ENT_NOME" "$SG_TRB_NOME"; do
  for i in $(seq 1 18); do
    SG="$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$NOME" --query 'SecurityGroups[0].GroupId' --output text 2>/dev/null)"
    { [ -z "$SG" ] || [ "$SG" = "None" ]; } && break
    aws ec2 delete-security-group --group-id "$SG" 2>/dev/null && { log "SG $NOME removido"; break; }
    sleep 10
  done
done

# 7) Chave SSH e estado local
aws ec2 delete-key-pair --key-name "$KEY_NAME" >/dev/null 2>&1
rm -f "$RAIZ/$KEY_NAME.pem"
rm -rf "$ESTADO"

echo
log "Verificação final (devem estar vazios):"
echo "instâncias não terminadas: $(instancias pending,running,stopping,stopped)"
aws elbv2 describe-load-balancers --query "LoadBalancers[?contains(LoadBalancerName,'$PROJ')].LoadBalancerName" --output text
aws dynamodb list-tables --query "TableNames[?contains(@,'$PROJ')]" --output text
aws sqs list-queues --queue-name-prefix "$PROJ" --query 'QueueUrls' --output text 2>/dev/null
log "Limpeza concluída."
