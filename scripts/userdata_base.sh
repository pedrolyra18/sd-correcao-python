
# ---- Corpo do user-data (o deploy.sh antepõe as variáveis PAPEL, REGIAO, BUCKET, ...) ----
# Executado como root no 1º boot. Sem segredos: o acesso AWS vem do LabInstanceProfile.
set -euxo pipefail
exec > >(tee /var/log/sdp-userdata.log) 2>&1

dnf install -y python3-pip tar
mkdir -p /opt/sdp
aws s3 cp "s3://${BUCKET}/codigo/sdp.tar.gz" /tmp/sdp.tar.gz --region "$REGIAO"
tar -xzf /tmp/sdp.tar.gz -C /opt/sdp

cat > /etc/sdp.env <<ENV
AWS_DEFAULT_REGION=${REGIAO}
BUCKET=${BUCKET}
TABELA_SUBMISSOES=${TAB_SUB}
TABELA_RESULTADOS=${TAB_RES}
FILA_JOBS_URL=${FILA_JOBS_URL}
FILA_EVENTOS_URL=${FILA_EVENTOS_URL}
VISIBILITY_S=60
HEARTBEAT_S=20
ENV
chmod 640 /etc/sdp.env

if [ "$PAPEL" = "entrada" ]; then
  pip3 install -r /opt/sdp/entrada/requirements.txt
  cat > /etc/systemd/system/sdp-entrada.service <<UNIT
[Unit]
Description=SDP Servico de Entrada
After=network-online.target
Wants=network-online.target
[Service]
WorkingDirectory=/opt/sdp/entrada
EnvironmentFile=/etc/sdp.env
ExecStart=/usr/local/bin/gunicorn -w 1 --threads 8 --timeout 30 -b 0.0.0.0:8080 app:app
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --now sdp-entrada
else
  pip3 install -r /opt/sdp/trabalho/requirements.txt
  # usuário sem privilégios que executa o código dos alunos + firewall sem saída de rede
  # (bloqueia também o endpoint de metadados 169.254.169.254 => credenciais do LabRole)
  dnf install -y iptables-nft
  id sandbox >/dev/null 2>&1 || useradd -r -M -s /sbin/nologin sandbox
  cat > /usr/local/bin/sdp-sandbox-fw.sh <<'FW'
#!/bin/sh
iptables  -C OUTPUT -m owner --uid-owner sandbox -j REJECT 2>/dev/null || iptables  -I OUTPUT -m owner --uid-owner sandbox -j REJECT
ip6tables -C OUTPUT -m owner --uid-owner sandbox -j REJECT 2>/dev/null || ip6tables -I OUTPUT -m owner --uid-owner sandbox -j REJECT
FW
  chmod 755 /usr/local/bin/sdp-sandbox-fw.sh
  cat > /etc/systemd/system/sdp-sandbox-fw.service <<UNIT
[Unit]
Description=SDP firewall do usuario sandbox
After=network-pre.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/sdp-sandbox-fw.sh
[Install]
WantedBy=multi-user.target
UNIT
  cat > /etc/systemd/system/sdp-trabalho.service <<UNIT
[Unit]
Description=SDP Servico de Trabalho
After=network-online.target sdp-sandbox-fw.service
Wants=network-online.target
Requires=sdp-sandbox-fw.service
[Service]
User=root
WorkingDirectory=/opt/sdp/trabalho
EnvironmentFile=/etc/sdp.env
ExecStart=/usr/bin/python3 /opt/sdp/trabalho/worker.py
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --now sdp-sandbox-fw sdp-trabalho
fi
