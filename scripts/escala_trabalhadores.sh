#!/usr/bin/env bash
# Usado na medição do R2:  ./scripts/escala_trabalhadores.sh 1   (só trabalho-a)
#                          ./scripts/escala_trabalhadores.sh 2   (trabalho-a e trabalho-b)
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
N="${1:?uso: $0 1|2}"
B="$(instancia_por_nome "${PROJ}-trabalho-b")"
[ "$B" != "None" ] || { echo "trabalho-b não existe; rode deploy.sh"; exit 1; }
if [ "$N" = "1" ]; then
  aws ec2 stop-instances --instance-ids "$B" >/dev/null
  aws ec2 wait instance-stopped --instance-ids "$B"
  log "agora há 1 trabalhador ativo (trabalho-a)"
else
  aws ec2 start-instances --instance-ids "$B" >/dev/null
  aws ec2 wait instance-running --instance-ids "$B"
  log "trabalho-b ligado; aguarde ~30 s para o serviço subir. Agora há 2 trabalhadores"
fi
