#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
source "$ESTADO/ambiente.env"
API="http://$ALB_DNS"
status() { curl -s --max-time 5 "$API/submissoes/$1" | python3 -c 'import sys,json; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || true; }

log "1) enviando submissão lenta (10 casos x 3,5 s = ~35 s)"
SAIDA="$(python3 "$RAIZ/carga/gerar_carga.py" demo-falha --api "$API")"
echo "$SAIDA"
SID="$(echo "$SAIDA" | sed -n 's/^SID=//p')"

log "2) descobrindo qual trabalhador pegou o pedido"
W=""
for i in $(seq 1 60); do
  W="$(aws dynamodb get-item --table-name "$TAB_RES" --consistent-read \
       --key "{\"submissao_id\":{\"S\":\"$SID\"}}" --query 'Item.worker_id.S' --output text 2>/dev/null || true)"
  [ -n "$W" ] && [ "$W" != "None" ] && break
  sleep 1
done
[ -n "$W" ] && [ "$W" != "None" ] || { echo "nenhum trabalhador pegou o pedido"; exit 1; }
log "   em execução em $W; aguardando 8 s para garantir que está no meio do processamento"
sleep 8

log "3) DERRUBANDO $W (reboot imediato do kernel, sem encerramento gracioso)"
IP="$(aws ec2 describe-instances --instance-ids "$W" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)"
T_KILL="$(date +%s)"
timeout 15 ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ServerAliveInterval=2 -o ServerAliveCountMax=1 -i "$RAIZ/$KEY_NAME.pem" "ec2-user@$IP"   "sudo sh -c 'echo 1 > /proc/sys/kernel/sysrq; echo b > /proc/sysrq-trigger'" || true
aws ec2 stop-instances --instance-ids "$W" --force >/dev/null || true
log "   $W mantida parada para que o outro trabalhador assuma o pedido"
echo "   status logo após a queda: $(status "$SID")  (ainda não corrigida)"

log "4) aguardando outro trabalhador assumir (a mensagem reaparece após o VisibilityTimeout de 60 s)"
for i in $(seq 1 120); do
  [ "$(status "$SID")" = "CORRIGIDA" ] && break
  sleep 2
done
T_FIM="$(date +%s)"
echo
echo "=========== RESULTADO DO TESTE DE FALHA ==========="
echo "Tempo de recuperação (queda -> resultado disponível): $((T_FIM - T_KILL)) s"
curl -s "$API/submissoes/$SID" | python3 -c '
import sys, json
r = json.load(sys.stdin)
print("status:", r["status"], "| acertos:", r.get("acertos"), "/", r.get("total"), "| nota:", r.get("nota"))
print("concluído pelo trabalhador:", r.get("worker_id"))'
aws dynamodb get-item --table-name "$TAB_RES" --consistent-read \
  --key "{\"submissao_id\":{\"S\":\"$SID\"}}" \
  --query 'Item.{status:status.S,tentativas:tentativas.N,worker_final:worker_id.S}' --output table
echo "Esperado: tentativas=2 (1 na instância derrubada + 1 na que assumiu), 1 único resultado salvo."
log "5) religando $W"
aws ec2 wait instance-stopped --instance-ids "$W"
aws ec2 start-instances --instance-ids "$W" >/dev/null
aws ec2 wait instance-status-ok --instance-ids "$W"
