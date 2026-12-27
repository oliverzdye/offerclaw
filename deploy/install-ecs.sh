#!/usr/bin/env bash
set -euo pipefail
if [[ -e /etc/systemd/system/mistfold-accounts.socket ]]; then
    echo "Private installation detected. Use deploy/upgrade-private-ecs.sh." >&2
    exit 1
fi
source_dir=$(cd "$(dirname "$0")/.." && pwd)
base=/opt/autojobfind
nginx_site=/etc/nginx/conf.d/xianshouai.conf

install -d "$base"
python3 -m venv "$base/venv"
"$base/venv/bin/pip" install --disable-pip-version-check -r "$source_dir/requirements.txt" -r "$source_dir/backend/requirements.txt" webdriver-manager setuptools
install -m 0644 "$source_dir/deploy/accounts.py" "$base/accounts.py"
install -d -m 0755 "$base/public"
install -m 0644 "$source_dir/frontend/dist/favicon.svg" "$base/public/"
install -m 0644 "$source_dir/frontend/dist/assets/"index-*.css "$base/public/account.css"

for service in accounts friend1 friend2; do
    identity="autojob-$service"
    if ! id "$identity" >/dev/null 2>&1; then
        useradd --system --no-create-home --shell /sbin/nologin "$identity"
    fi
    app="$base/$service"
    install -d -m 0750 -o root -g "$identity" "$app"
    install -d -m 0700 -o "$identity" -g "$identity" "$app/data"

    if [[ $service == accounts ]]; then
        command="accounts:app --app-dir $base --port 18500"
        writable="$app/data"
    else
        install -d "$app/backend" "$app/frontend"
        cp -R "$source_dir/src" "$app/"
        cp "$source_dir/backend/auth.py" "$source_dir/backend/api.py" "$source_dir/backend/cloudbase.py" \
           "$source_dir/backend/task_progress.py" "$source_dir/backend/delivery_guard.py" "$app/backend/"
        cp -R "$source_dir/frontend/dist" "$app/frontend/"
        install -d -m 0700 -o "$identity" -g "$identity" "$app/config" "$app/logs"
        cp "$source_dir/config/config.example.yaml" "$app/config/config.example.yaml"
        # Let load_config initialize Web defaults on first use. Leave saved preferences intact.
        command="backend.cloudbase:app --port 1850${service: -1}"
        writable="$app/data $app/config $app/logs"
    fi

    cat > "/etc/systemd/system/autojobfind-$service.service" <<UNIT
[Unit]
Description=MistFold $service
After=network.target
[Service]
User=$identity
WorkingDirectory=$app
Environment=ACCOUNT_DB=$app/data/accounts.sqlite3
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=OFFERCLAW_ECS_SLOT=1
ExecStart=$base/venv/bin/python -m uvicorn $command --host 127.0.0.1
Restart=on-failure
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$writable
[Install]
WantedBy=multi-user.target
UNIT
done

systemctl daemon-reload
for service in accounts friend1 friend2; do
    systemctl enable "autojobfind-$service.service"
    systemctl restart "autojobfind-$service.service"
done

for endpoint in 18500/account/login 18501/api/stats 18502/api/stats; do
    curl --retry 5 --retry-connrefused -fsS -o /dev/null "http://127.0.0.1:$endpoint"
done

install -d /etc/nginx/snippets
install -m 0644 "$source_dir/deploy/nginx-autojobfind.conf" /etc/nginx/snippets/autojobfind.conf
printf 'limit_req_zone $binary_remote_addr zone=autojobfind_accounts:1m rate=10r/m;\n' > /etc/nginx/conf.d/01-autojobfind-limit.conf
backup=$(mktemp)
cp "$nginx_site" "$backup"
if ! grep -Fq 'include /etc/nginx/snippets/autojobfind.conf;' "$nginx_site"; then
    sed -i '/ssl_session_timeout 1d;/a\    include /etc/nginx/snippets/autojobfind.conf;' "$nginx_site"
fi
if ! nginx -t || ! systemctl reload nginx; then
    cp "$backup" "$nginx_site"
    rm -f /etc/nginx/conf.d/01-autojobfind-limit.conf "$backup"
    exit 1
fi
rm -f "$backup"
