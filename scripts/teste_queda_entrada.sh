#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
source "$ESTADO/ambiente.env"
API="http://$ALB_DNS"
ID="$(instancia_por_nome "${PROJ}-entrada-a")"
[ "$ID" != "None" ] || { echo "entrada-a nao existe; rode deploy.sh"; exit 1; }
TG="$(aws elbv2 describe-target-groups --names "$TG_NOME" --query 'TargetGroups[0].TargetGroupArn' --output text)"
estados() { aws elbv2 describe-target-health --target-group-arn "$TG" --query 'TargetHealthDescriptions[].TargetHealth.State' --output text; }
saude() { curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$API/saude" || true; }

log "alvos antes da queda: $(estados)"
log "derrubando $ID (entrada-a)"
T0="$(date +%s)"
aws ec2 stop-instances --instance-ids "$ID" --force >/dev/null
T_UNHEALTHY=""
for i in $(seq 1 40); do
  E="$(estados)"
  S="$(saude)"
  echo "$(date +%T) +$(( $(date +%s) - T0 ))s | alvos: $E | /saude: $S"
  if [ -z "$T_UNHEALTHY" ] && [ "$(echo "$E" | tr '\t' '\n' | grep -c '^healthy$')" -lt 2 ]; then
    T_UNHEALTHY="$(( $(date +%s) - T0 ))"
  fi
  sleep 3
done
echo
echo "=========== RESULTADO DA QUEDA DE ENTRADA ==========="
echo "Tempo ate o ALB marcar a instancia fora de rotacao: ${T_UNHEALTHY:-nao ocorreu} s"
echo "Esperado: ~20 s (2 falhas x 10 s)."
log "religando: ./scripts/start_session.sh"
