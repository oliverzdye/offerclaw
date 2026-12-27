#!/usr/bin/env bash
# In-place upgrade of an existing three-workspace installation only.
# Usage: bash deploy/upgrade-private-ecs.sh activate
set -euo pipefail
umask 022
cd "$(dirname "${BASH_SOURCE[0]}")/.."
base=/opt/autojobfind
python=$base/venv/bin/python
units=/etc/systemd/system
name=mistfold
nginx_snippet=/etc/nginx/snippets/autojobfind.conf
db=$base/accounts/data/accounts.sqlite3

# Each account owns only its mutable files. Do not use any old, unclaimed directories.
workspace() {
    if [[ $1 == 1 ]]; then echo "$base/friend1"; else echo "$base/workspace$1"; fi
}

write_service() {
    local id=$1 user=$2 dir=$3 module=$4 env=$5 writable=$6
    cat >"$units/$name-$id.socket" <<UNIT
[Socket]
ListenStream=/run/$name-$id.sock
SocketUser=nginx
SocketMode=0600
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
UNIT
    cat >"$units/$name-$id.service" <<UNIT
[Service]
User=$user
WorkingDirectory=$dir
Slice=$name.slice
Environment=PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
Environment=$env
ExecStart=$python -m uvicorn $module:app --fd 3 --no-access-log
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
PrivateNetwork=yes
ProtectSystem=strict
ProtectHome=yes
InaccessiblePaths=-$base/friend2 -$base/friend3
ReadWritePaths=$writable
UNIT
}

install_release() {
    cat >"$units/$name.slice" <<UNIT
[Slice]
MemoryAccounting=yes
CPUAccounting=yes
MemoryMax=512M
CPUQuota=40%
TasksMax=120
UNIT
    install -d -m 755 "$base/public"
    install -m 644 frontend/dist/{favicon.svg,mobile.html} "$base/public/"
    # Publish the exact compiled workbench theme without opening access to the app.
    install -m 644 frontend/dist/assets/index-*.css "$base/public/account.css"
    install -m 644 deploy/accounts.py "$base/accounts/accounts.py"
    write_service accounts autojob-accounts "$base/accounts" accounts \
        "ACCOUNT_DB=$db MISTFOLD_PRIVATE=1 MISTFOLD_ACCOUNT_LIMIT=3" "$base/accounts/data"

    local slot dir user
    for slot in 1 2 3; do
        dir=$(workspace "$slot")
        user=autojob-friend$slot
        install -d -m 750 -o root -g "$user" "$dir"
        install -d -m 700 -o "$user" -g "$user" "$dir"/{data,config,logs}
        # These are program files only. Never replace a user's data, config or logs.
        install -d -m 755 "$dir"/{backend,src,frontend}
        install -m 644 backend/*.py "$dir/backend/"
        install -m 644 src/*.py "$dir/src/"
        install -m 644 config/config.example.yaml "$dir/config/"
        rm -rf -- "$dir/frontend/dist"
        install -d -m 755 "$dir/frontend/dist/assets"
        install -m 644 frontend/dist/{index.html,mobile.html,favicon.svg} "$dir/frontend/dist/"
        install -m 644 frontend/dist/assets/*.{js,css} "$dir/frontend/dist/assets/"
        write_service "1850$slot" "$user" "$dir" backend.cloudbase \
            "OFFERCLAW_ECS_SLOT=1 MISTFOLD_SLOT=$slot" "$dir/data $dir/config $dir/logs"
    done
}

check_users() {
    runuser -u autojob-accounts -- "$python" -B - "$db" "$1" "$2" <<'PY'
import sqlite3, sys
path, initial, phase = sys.argv[1:]
with sqlite3.connect(path) as db:
    db.execute("BEGIN IMMEDIATE")
    used = {row[0] for row in db.execute("SELECT slot FROM users")}
    if 1 not in used or not used <= {1, 2, 3} or (initial == "yes" and used != {1}):
        raise SystemExit("Account ownership changed. Check the existing workspace mapping.")
    # A previously claimed workspace must never be reassigned on signup.
    db.execute("CREATE TABLE IF NOT EXISTS claimed_slots (slot INTEGER PRIMARY KEY)")
    db.execute("INSERT OR IGNORE INTO claimed_slots SELECT slot FROM users "
               "UNION SELECT slot FROM sessions WHERE slot IN (1, 2, 3)")
    if phase == "finish":
        db.execute("DROP TABLE IF EXISTS invites")
PY
}

activate() {
    [[ $EUID == 0 && -f "$db" && -d "$base/friend1/data" ]]
    grep -Fq "include $nginx_snippet;" /etc/nginx/conf.d/xianshouai.conf
    grep -Fq /mistfold/assets/ frontend/dist/index.html
    for user in autojob-accounts autojob-friend{1..3} nginx; do id "$user" >/dev/null; done
    "$python" -B -m pip check
    nginx -t
    local initial=yes
    if [[ -e $units/$name-accounts.socket ]]; then
        initial=no
    else
        [[ ! -e $base/workspace2 && ! -e $base/workspace3 ]]
    fi
    check_users "$initial" prepare
    install_release
    # Make the stylesheet available before switching the account service.
    install -m 644 deploy/nginx-mistfold-private.conf "$nginx_snippet.new"
    mv -fT "$nginx_snippet.new" "$nginx_snippet"
    nginx -t
    systemctl daemon-reload
    systemctl enable --now "$name"-{accounts,18501,18502,18503}.socket
    if [[ $initial == no ]]; then
        systemctl reload nginx
        systemctl try-restart "$name"-{accounts,18501,18502,18503}.service
    fi
    curl -fsS --max-time 30 --unix-socket "/run/$name-accounts.sock" http://localhost/preview >/dev/null
    for i in 1 2 3; do
        curl -fsS --max-time 45 --unix-socket "/run/$name-1850$i.sock" -H "X-Mistfold-Account: $i" \
            http://localhost/api/config >/dev/null
    done
    if [[ $initial == yes ]]; then systemctl reload nginx; fi
    systemctl disable --now autojobfind-accounts.service autojobfind-friend{1,2}.service \
        autojobfind-slot@{3..50}.socket
    systemctl stop autojobfind-slot@{3..50}.service
    check_users no finish
}
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    [[ ${1:-} == activate ]] || { echo 'Expected activate' >&2; exit 2; }
    activate
fi
