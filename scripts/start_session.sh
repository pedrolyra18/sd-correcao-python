#!/usr/bin/env bash
# Rodar a cada nova sessão do Learner Lab: religa instâncias paradas, completa o que faltar
# (deploy.sh é idempotente) e espera o ALB ficar saudável. Os serviços sobem sozinhos (systemd).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

PARADAS="$(instancias stopped,stopping)"
if [ -n "$PARADAS" ]; then
  log "ligando instâncias paradas: $PARADAS"
  # shellcheck disable=SC2086
  aws ec2 start-instances --instance-ids $PARADAS >/dev/null
  # shellcheck disable=SC2086
  aws ec2 wait instance-running --instance-ids $PARADAS
else
  log "nenhuma instância parada"
fi
"$RAIZ/scripts/deploy.sh"      # recria/completa recursos ausentes e imprime a URL
