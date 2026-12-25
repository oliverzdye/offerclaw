#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
base=/opt/autojobfind
site=/etc/nginx/conf.d/xianshouai.conf
snippet=/etc/nginx/snippets/autojobfind.conf
install -d -m 0755 "$base/public"
install -m 0644 "$base/friend1/frontend/dist/"{flight.jpg,favicon.svg} "$base/public/"

for slot in $(seq 3 50); do
    identity="autojob-friend$slot"
    app="$base/friend$slot"
    if ! id "$identity" >/dev/null 2>&1; then
        useradd --system --no-create-home --shell /sbin/nologin "$identity"
    fi
    install -d -m 0750 -o root -g "$identity" "$app"
    install -d "$app/backend" "$app/frontend"
    cp -a "$base/friend1/src" "$app/"
    cp "$base/friend1/backend/"{api,auth,cloudbase}.py "$app/backend/"
    cp -a "$base/friend1/frontend/dist" "$app/frontend/"
    install -d -m 0700 -o "$identity" -g "$identity" "$app/config" "$app/logs" "$app/data"
    cp "$base/friend1/config/config.example.yaml" "$app/config/config.example.yaml"
    if [[ ! -f "$app/config/config.yaml" ]]; then
        install -m 0600 -o "$identity" -g "$identity" config.example.yaml "$app/config/config.yaml"
    fi
    cat > "/etc/systemd/system/autojobfind-slot@$slot.socket" <<UNIT
[Socket]
ListenStream=127.0.0.1:$((18500 + slot))
[Install]
WantedBy=sockets.target
UNIT
done

cat > /etc/systemd/system/offerclaw.slice <<'UNIT'
[Slice]
MemoryHigh=480M
MemoryMax=640M
CPUQuota=60%
TasksMax=160
UNIT

cat > /etc/systemd/system/autojobfind-slot@.service <<'UNIT'
[Service]
Slice=offerclaw.slice
User=autojob-friend%i
WorkingDirectory=/opt/autojobfind/friend%i
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=OFFERCLAW_ECS_SLOT=1
ExecStart=/opt/autojobfind/venv/bin/python -m uvicorn backend.cloudbase:app --fd 3
RuntimeMaxSec=1800
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=/opt/autojobfind/friend%i/data /opt/autojobfind/friend%i/config /opt/autojobfind/friend%i/logs
UNIT

systemctl daemon-reload
for slot in $(seq 3 50); do
    systemctl enable --now "autojobfind-slot@$slot.socket" >/dev/null 2>&1
done
for port in 18503 18550; do
    curl --max-time 20 -fsS -o /dev/null "http://127.0.0.1:$port/api/stats"
done

site_backup=$(mktemp)
snippet_backup=$(mktemp)
cp "$site" "$site_backup"
cp "$snippet" "$snippet_backup"
install -m 0644 nginx-autojobfind.conf "$snippet"
if ! nginx -t || ! systemctl reload nginx; then
    cp "$site_backup" "$site"
    cp "$snippet_backup" "$snippet"
    exit 1
fi
rm -f "$site_backup" "$snippet_backup"
install -m 0644 accounts.py "$base/accounts.py"
systemctl restart autojobfind-accounts
