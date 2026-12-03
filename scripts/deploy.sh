#!/usr/bin/env bash
# Cria (ou completa) TODA a infraestrutura. Idempotente: pode ser executado várias vezes.
# Uso:  ./scripts/deploy.sh            (SSH_CIDR=x.x.x.x/32 ./scripts/deploy.sh  p/ forçar o IP)
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

# --- IP da equipe para o SSH (porta 22 NUNCA fica aberta ao mundo) -------------------------
if [ -z "${SSH_CIDR:-}" ]; then
  IP="$(curl -s --max-time 5 https://checkip.amazonaws.com | tr -d '[:space:]' || true)"
  [ -n "$IP" ] || { echo "Não consegui descobrir seu IP. Use: SSH_CIDR=x.x.x.x/32 $0"; exit 1; }
  SSH_CIDR="${IP}/32"
fi
log "Conta $CONTA | região $REGIAO | SSH liberado só para $SSH_CIDR"

# --- Rede: VPC padrão e uma sub-rede em cada AZ ---------------------------------------------
VPC="$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)"
sub_az() {
  aws ec2 describe-subnets --filters "Name=vpc-id,Values=$VPC" "Name=availability-zone,Values=$1" \
    "Name=default-for-az,Values=true" --query 'Subnets[0].SubnetId' --output text
}
SUB_A="$(sub_az "$AZ_A")"; SUB_B="$(sub_az "$AZ_B")"
log "VPC $VPC | sub-rede A $SUB_A ($AZ_A) | sub-rede B $SUB_B ($AZ_B)"

# --- Security Groups ------------------------------------------------------------------------
criar_sg() { # nome descrição
  local id
  id="$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$1" "Name=vpc-id,Values=$VPC" \
        --query 'SecurityGroups[0].GroupId' --output text)"
  if [ "$id" = "None" ]; then
    id="$(aws ec2 create-security-group --group-name "$1" --description "$2" --vpc-id "$VPC" \
          --tag-specifications "ResourceType=security-group,Tags=[{Key=Projeto,Value=$PROJ}]" \
          --query GroupId --output text)"
  fi
  echo "$id"
}
regra() { aws ec2 authorize-security-group-ingress --group-id "$1" "${@:2}" >/dev/null 2>&1 || true; }

SG_ALB="$(criar_sg "$SG_ALB_NOME" "ALB publico (HTTP 80)")"
SG_ENT="$(criar_sg "$SG_ENT_NOME" "Servico de entrada (8080 so do ALB)")"
SG_TRB="$(criar_sg "$SG_TRB_NOME" "Servico de trabalho (sem entrada, so SSH da equipe)")"
regra "$SG_ALB" --protocol tcp --port 80   --cidr 0.0.0.0/0
regra "$SG_ENT" --protocol tcp --port 8080 --source-group "$SG_ALB"
regra "$SG_ENT" --protocol tcp --port 22   --cidr "$SSH_CIDR"
regra "$SG_TRB" --protocol tcp --port 22   --cidr "$SSH_CIDR"
log "Security Groups: ALB=$SG_ALB ENTRADA=$SG_ENT TRABALHO=$SG_TRB"

# --- S3 (código dos alunos, casos de teste e pacote do sistema) ----------------------------
if ! aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  aws s3api create-bucket --bucket "$BUCKET" >/dev/null     # us-east-1: sem LocationConstraint
  log "bucket $BUCKET criado"
fi
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
tar -czf "$ESTADO/sdp.tar.gz" -C "$RAIZ" entrada trabalho
aws s3 cp "$ESTADO/sdp.tar.gz" "s3://$BUCKET/codigo/sdp.tar.gz" --only-show-errors
log "pacote de código enviado ao S3"

# --- DynamoDB (gerenciado, replicado em 3 AZs) --------------------------------------------
criar_tabela() {
  if aws dynamodb describe-table --table-name "$1" >/dev/null 2>&1; then log "tabela $1 já existe"; return; fi
  aws dynamodb create-table --table-name "$1" \
    --attribute-definitions AttributeName=submissao_id,AttributeType=S \
    --key-schema AttributeName=submissao_id,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST --tags Key=Projeto,Value="$PROJ" >/dev/null
  aws dynamodb wait table-exists --table-name "$1"
  log "tabela $1 criada"
}
criar_tabela "$TAB_SUB"
criar_tabela "$TAB_RES"

# --- SQS: fila de jobs (com DLQ) e fila de eventos ------------------------------------------
url_fila() { aws sqs get-queue-url --queue-name "$1" --query QueueUrl --output text 2>/dev/null || true; }
DLQ_URL="$(url_fila "$FILA_DLQ")"
[ -n "$DLQ_URL" ] || DLQ_URL="$(aws sqs create-queue --queue-name "$FILA_DLQ" \
  --attributes MessageRetentionPeriod=1209600 --query QueueUrl --output text)"
DLQ_ARN="$(aws sqs get-queue-attributes --queue-url "$DLQ_URL" --attribute-names QueueArn \
  --query Attributes.QueueArn --output text)"
cat > "$ESTADO/attr-fila.json" <<EOF
{"VisibilityTimeout":"60","MessageRetentionPeriod":"86400","RedrivePolicy":"{\"deadLetterTargetArn\":\"$DLQ_ARN\",\"maxReceiveCount\":\"5\"}"}
EOF
FILA_JOBS_URL="$(url_fila "$FILA_JOBS")"
[ -n "$FILA_JOBS_URL" ] || FILA_JOBS_URL="$(aws sqs create-queue --queue-name "$FILA_JOBS" \
  --attributes "file://$ESTADO/attr-fila.json" --query QueueUrl --output text)"
FILA_EVENTOS_URL="$(url_fila "$FILA_EVENTOS")"
[ -n "$FILA_EVENTOS_URL" ] || FILA_EVENTOS_URL="$(aws sqs create-queue --queue-name "$FILA_EVENTOS" \
  --attributes "file://$ESTADO/attr-fila.json" --query QueueUrl --output text)"
log "filas: jobs=$FILA_JOBS_URL eventos=$FILA_EVENTOS_URL"

# --- Par de chaves SSH (a .pem fica só local e é ignorada pelo git) ------------------------
if ! aws ec2 describe-key-pairs --key-names "$KEY_NAME" >/dev/null 2>&1; then
  aws ec2 create-key-pair --key-name "$KEY_NAME" --query KeyMaterial --output text > "$RAIZ/$KEY_NAME.pem"
  chmod 400 "$RAIZ/$KEY_NAME.pem"
  log "chave SSH criada: $KEY_NAME.pem (não commitar!)"
fi

# --- Instâncias: 2 de entrada e 2 de trabalho, uma em cada AZ -------------------------------
AMI="$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
      --query Parameter.Value --output text)"
gerar_userdata() { # papel
  {
    echo '#!/bin/bash'
    echo "PAPEL=$1"; echo "REGIAO=$REGIAO"; echo "BUCKET=$BUCKET"
    echo "TAB_SUB=$TAB_SUB"; echo "TAB_RES=$TAB_RES"
    echo "FILA_JOBS_URL=$FILA_JOBS_URL"; echo "FILA_EVENTOS_URL=$FILA_EVENTOS_URL"
    cat "$RAIZ/scripts/userdata_base.sh"
  } > "$ESTADO/userdata-$1.sh"
}
gerar_userdata entrada; gerar_userdata trabalho

lancar() { # papel nome sub-rede sg tipo  -> imprime o id
  local id
  id="$(instancia_por_nome "$2")"
  if [ "$id" != "None" ]; then echo "$id"; return; fi
  aws ec2 run-instances --image-id "$AMI" --instance-type "$5" --key-name "$KEY_NAME" \
    --subnet-id "$3" --security-group-ids "$4" --iam-instance-profile "Name=$PERFIL" \
    --user-data "file://$ESTADO/userdata-$1.sh" \
    --metadata-options HttpTokens=required,HttpPutResponseHopLimit=1,HttpEndpoint=enabled \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$2},{Key=Projeto,Value=$PROJ},{Key=Papel,Value=$1}]" \
    --query 'Instances[0].InstanceId' --output text
}
ENT_A="$(lancar entrada  "${PROJ}-entrada-a"  "$SUB_A" "$SG_ENT" "$TIPO_ENTRADA")"
ENT_B="$(lancar entrada  "${PROJ}-entrada-b"  "$SUB_B" "$SG_ENT" "$TIPO_ENTRADA")"
TRB_A="$(lancar trabalho "${PROJ}-trabalho-a" "$SUB_A" "$SG_TRB" "$TIPO_TRABALHO")"
TRB_B="$(lancar trabalho "${PROJ}-trabalho-b" "$SUB_B" "$SG_TRB" "$TIPO_TRABALHO")"
log "instâncias: entrada $ENT_A/$ENT_B | trabalho $TRB_A/$TRB_B"
aws ec2 wait instance-running --instance-ids "$ENT_A" "$ENT_B" "$TRB_A" "$TRB_B"

# --- ALB + Target Group com health check em /saude -----------------------------------------
TG_ARN="$(aws elbv2 describe-target-groups --names "$TG_NOME" --query 'TargetGroups[0].TargetGroupArn' --output text 2>/dev/null || true)"
if [ -z "$TG_ARN" ] || [ "$TG_ARN" = "None" ]; then
  TG_ARN="$(aws elbv2 create-target-group --name "$TG_NOME" --protocol HTTP --port 8080 --vpc-id "$VPC" \
    --target-type instance --health-check-path /saude --health-check-interval-seconds 10 \
    --health-check-timeout-seconds 5 --healthy-threshold-count 2 --unhealthy-threshold-count 2 \
    --query 'TargetGroups[0].TargetGroupArn' --output text)"
fi
aws elbv2 register-targets --target-group-arn "$TG_ARN" --targets "Id=$ENT_A" "Id=$ENT_B"

ALB_ARN="$(aws elbv2 describe-load-balancers --names "$ALB_NOME" --query 'LoadBalancers[0].LoadBalancerArn' --output text 2>/dev/null || true)"
if [ -z "$ALB_ARN" ] || [ "$ALB_ARN" = "None" ]; then
  ALB_ARN="$(aws elbv2 create-load-balancer --name "$ALB_NOME" --type application --scheme internet-facing \
    --subnets "$SUB_A" "$SUB_B" --security-groups "$SG_ALB" --tags Key=Projeto,Value="$PROJ" \
    --query 'LoadBalancers[0].LoadBalancerArn' --output text)"
  aws elbv2 wait load-balancer-available --load-balancer-arns "$ALB_ARN"
  aws elbv2 create-listener --load-balancer-arn "$ALB_ARN" --protocol HTTP --port 80 \
    --default-actions "Type=forward,TargetGroupArn=$TG_ARN" >/dev/null
fi
ALB_DNS="$(aws elbv2 describe-load-balancers --load-balancer-arns "$ALB_ARN" --query 'LoadBalancers[0].DNSName' --output text)"

# --- Espera ficar saudável (o 1º boot instala pacotes: ~3-5 min) ---------------------------
log "aguardando os alvos ficarem healthy no ALB (até 10 min)..."
for i in $(seq 1 60); do
  SAUDE="$(aws elbv2 describe-target-health --target-group-arn "$TG_ARN" \
           --query 'TargetHealthDescriptions[].TargetHealth.State' --output text)"
  [ "$(echo "$SAUDE" | tr '\t' '\n' | grep -c '^healthy$')" -ge 2 ] && break
  sleep 10
done
log "estado dos alvos: $SAUDE"

cat > "$ESTADO/ambiente.env" <<EOF
ALB_DNS=$ALB_DNS
ENT_A=$ENT_A
ENT_B=$ENT_B
TRB_A=$TRB_A
TRB_B=$TRB_B
EOF
echo
echo "=========================================================="
echo " PRONTO.  export API=http://$ALB_DNS"
echo " curl \$API/saude"
echo " python3 carga/gerar_carga.py executar --api \$API"
echo "=========================================================="
