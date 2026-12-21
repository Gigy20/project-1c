#!/usr/bin/env bash
# First installation on the operator's own Ubuntu 24.04 host. No public listener.
set -euo pipefail
set +x
cd "$(dirname "$0")/.."
dest=/opt/metrazh-hub
envfile=/etc/metrazh-hub.env
if [[ $EUID -ne 0 ]]; then echo 'Запустите установку через sudo.'; exit 1; fi
for f in "$dest" "$envfile" /etc/systemd/system/metrazh-hub.service; do
    if [[ -e $f || -L $f ]]; then echo "Уже существует $f. Автоматическая замена отключена."; exit 1; fi
done
for tool in systemctl uv /usr/bin/python3.12; do command -v "$tool" >/dev/null; done
umask 022
useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin metrazh-hub
install -d -m 0755 "$dest" "$dest/n9n" "$dest/deploy" "$dest/data"
install -d -o metrazh-hub -g metrazh-hub -m 0700 "$dest/data/control"
install -m 0644 ./*.py pyproject.toml uv.lock "$dest/"
install -m 0644 n9n/*.py n9n/example.json n9n/agent.timer n9n/agent.service n9n/install.sh n9n/VPS.md n9n/index.html n9n/app.js n9n/style.css n9n/m.svg "$dest/n9n/"
install -m 0644 deploy/metrazh-mail.service deploy/set-credential.sh "$dest/deploy/"
install -m 0644 n9n/hub.service /etc/systemd/system/metrazh-hub.service
cd "$dest"
uv sync --locked --no-dev --no-managed-python --python /usr/bin/python3.12
.venv/bin/python -EsB -c 'from n9n.hub import ROOT,FILES; assert all((ROOT/f).is_file() for f in FILES)'
umask 077
/usr/bin/python3.12 -I -c 'import secrets
for role in ("ADMIN","N8N","BILLING"):
    print("METRAZH_"+role+"="+secrets.token_urlsafe(36))' > "$envfile"
systemctl daemon-reload
systemctl enable --now metrazh-hub.service
echo 'Центр доступен на 127.0.0.1:8787. Ключи находятся в /etc/metrazh-hub.env, доступ только у root.'
