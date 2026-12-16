#!/usr/bin/env bash
# First install on Ubuntu 24.04. Neither the app nor nginx accepts a public connection.
set -euo pipefail
[ "$(id -u)" = 0 ]
cd /
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
base=/opt/quizstorage
test -s "$base/data/cloud.sqlite3"
test -s "$base/app/teacher/current/backend/cloud_server.py"
test -x "$base/venv/bin/python"
unit=/etc/systemd/system/quiz-teacher.service
if [ -e "$unit" ]; then
  grep -qx 'Description=QuizStorage teacher portal' "$unit" || exit 2
fi
cat > "$unit" <<'UNIT'
[Unit]
Description=QuizStorage teacher portal
After=network.target

[Service]
User=quizdeploy
Group=quizdeploy
WorkingDirectory=/opt/quizstorage/app/teacher/current
Environment=PYTHONUNBUFFERED=1
Environment=PATH=/opt/google/chrome:/usr/local/bin:/usr/bin:/bin
Environment=HOME=/tmp
ExecStart=/opt/quizstorage/venv/bin/python -B backend/cloud_server.py serve --state /opt/quizstorage --port 8081
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/opt/quizstorage/data
InaccessiblePaths=/opt/quizstorage/backups /opt/quizstorage/releases/incoming
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictRealtime=yes
IPAddressDeny=any
IPAddressAllow=localhost
MemoryHigh=1100M
MemoryMax=1400M

[Install]
WantedBy=multi-user.target
UNIT
chmod 644 "$unit"
systemd-analyze verify "$unit"
systemctl daemon-reload
systemctl enable quiz-teacher.service
systemctl restart quiz-teacher.service
curl -fsS --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8081/health
echo ' QUIZ_SERVICE_OK'

# Use only a fresh nginx installation or this script's own configuration.
site=/etc/nginx/conf.d/quiz-teacher.conf
if [ -e /etc/nginx/nginx.conf ] && [ ! -e "$site" ]; then
    echo 'An existing nginx configuration needs manual review.'
    exit 3
fi
if [ ! -e "$site" ]; then
    systemctl mask nginx.service
    apt-get -q update
    apt-get -qy --no-remove --no-install-recommends install nginx
    if [ "$(readlink -f /etc/nginx/sites-enabled/default || true)" = /etc/nginx/sites-available/default ]; then
        unlink /etc/nginx/sites-enabled/default
    fi
    cat > "$site" <<'NGINX'
limit_req_zone $binary_remote_addr zone=quiz_logins:2m rate=10r/m;
limit_req_zone $binary_remote_addr zone=quiz_exports:2m rate=12r/m;
server {
    listen 127.0.0.1:8082;
    server_name localhost;
    server_tokens off;
    access_log off;
    client_max_body_size 256k;
    client_body_timeout 15s;
    limit_req_status 429;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy no-referrer always;
    add_header X-Frame-Options DENY always;
    error_page 429 = @slow;
    location @slow {
        default_type application/json;
        return 429 '{"error":"Too many requests. Please retry later."}';
    }
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_read_timeout 135s;
    location = /api/login {
        client_max_body_size 8k;
        limit_req zone=quiz_logins burst=8 nodelay;
        proxy_pass http://127.0.0.1:8081;
    }
    location ~ ^/api/basket/(preview|docx)$ {
        limit_req zone=quiz_exports burst=8 nodelay;
        proxy_pass http://127.0.0.1:8081;
    }
    location / {
        proxy_pass http://127.0.0.1:8081;
    }
}
NGINX
fi
nginx -t
nginx -T 2>/dev/null | awk '$1=="listen"{if ($2!="127.0.0.1:8082;") exit 1;seen=1} END{if (!seen) exit 1}'
systemctl unmask nginx.service
systemctl enable nginx.service
systemctl restart nginx.service
curl -fsS http://127.0.0.1:8082/health
echo ' QUIZ_PROXY_OK'

if ! test -x /opt/google/chrome/chrome; then
    package=$(mktemp /var/tmp/quiz-chrome-XXXXXXXX.deb)
    trap 'rm -f -- "$package"' EXIT
    runuser -u quizdeploy -- cat "$base/releases/incoming/teacher-chrome.deb" > "$package"
    echo "$1  $package" | sha256sum -c -
    chmod 644 "$package"
    apt-get -qy --no-remove --no-install-recommends install "$package"
fi
/opt/google/chrome/chrome --version
systemctl is-active quiz-teacher.service nginx.service
echo QUIZ_INTERNAL_READY
