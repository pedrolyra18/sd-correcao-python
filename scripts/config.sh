#!/usr/bin/env bash
RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export AWS_DEFAULT_REGION="us-east-1"
export AWS_PAGER=""
REGIAO="$AWS_DEFAULT_REGION"
PROJ="sdp-g"
AZ_A="us-east-1a"
AZ_B="us-east-1b"
PERFIL="LabInstanceProfile"
TIPO_ENTRADA="${TIPO_ENTRADA:-t3.small}"
TIPO_TRABALHO="${TIPO_TRABALHO:-t3.medium}"

CONTA="$(aws sts get-caller-identity --query Account --output text)"
BUCKET="${PROJ}-${CONTA}"
TAB_SUB="${PROJ}-submissoes"
TAB_RES="${PROJ}-resultados"
FILA_JOBS="${PROJ}-jobs"
FILA_DLQ="${PROJ}-jobs-dlq"
FILA_EVENTOS="${PROJ}-eventos"
KEY_NAME="${PROJ}-key"
SG_ALB_NOME="${PROJ}-sg-alb"
SG_ENT_NOME="${PROJ}-sg-entrada"
SG_TRB_NOME="${PROJ}-sg-trabalho"
ALB_NOME="${PROJ}-alb"
TG_NOME="${PROJ}-tg"
ESTADO="$RAIZ/.estado"
mkdir -p "$ESTADO"

log() { echo "[$(date +%H:%M:%S)] $*"; }

instancias() {
  aws ec2 describe-instances \
    --filters "Name=tag:Projeto,Values=$PROJ" "Name=instance-state-name,Values=$1" \
    --query 'Reservations[].Instances[].InstanceId' --output text
}

instancia_por_nome() {
  aws ec2 describe-instances \
    --filters "Name=tag:Name,Values=$1" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[0].Instances[0].InstanceId' --output text
}
