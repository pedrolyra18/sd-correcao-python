#!/usr/bin/env bash
# Publica uma nova versão do código nas instâncias já criadas (via SSH, restrito ao IP da equipe).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
tar -czf "$ESTADO/sdp.tar.gz" -C "$RAIZ" entrada trabalho
aws s3 cp "$ESTADO/sdp.tar.gz" "s3://$BUCKET/codigo/sdp.tar.gz" --only-show-errors
for ID in $(instancias running); do
  PAPEL="$(aws ec2 describe-instances --instance-ids "$ID" --query 'Reservations[0].Instances[0].Tags[?Key==`Papel`].Value' --output text)"
  IP="$(aws ec2 describe-instances --instance-ids "$ID" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)"
  log "atualizando $ID ($PAPEL) em $IP"
  ssh -o StrictHostKeyChecking=accept-new -i "$RAIZ/$KEY_NAME.pem" "ec2-user@$IP" \
    "sudo aws s3 cp s3://$BUCKET/codigo/sdp.tar.gz /tmp/sdp.tar.gz --region $REGIAO && sudo tar -xzf /tmp/sdp.tar.gz -C /opt/sdp && sudo systemctl restart sdp-$PAPEL"
done
