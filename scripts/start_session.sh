#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

PARADAS="$(instancias stopped,stopping)"
if [ -n "$PARADAS" ]; then
  log "ligando instâncias paradas: $PARADAS"
  aws ec2 start-instances --instance-ids $PARADAS >/dev/null
  aws ec2 wait instance-running --instance-ids $PARADAS
else
  log "nenhuma instância parada"
fi
"$RAIZ/scripts/deploy.sh"
