#!/usr/bin/env bash
# Fresh host only. Does not enable the mail worker.
set -euo pipefail
umask 027
cd "$(dirname "$0")/.."
dest=/opt/metrazh
case "${1:---check}" in
  --check)
    uv sync --locked --no-dev --python 3.12
    .venv/bin/python -EsB -m n9n.agent check
    .venv/bin/python -EsB -c "import gmail_test"
    exit 0 ;;
  --install) ;;
  *) echo 'Укажите --check или --install'; exit 2 ;;
esac
[[ $EUID -eq 0 ]] || { echo 'Нужен sudo для установки.'; exit 1; }
for tool in systemd-creds systemd-ask-password systemctl uv /usr/bin/python3.12; do command -v "$tool" >/dev/null; done
[[ ! -e $dest && ! -L $dest ]] || { echo 'Каталог /opt/metrazh уже существует. Обновляйте вручную с сохранением data.'; exit 1; }
for unit in metrazh-mail.service metrazh-node.service metrazh-node.timer; do
  [[ ! -e /etc/systemd/system/$unit ]] || { echo "Уже существует $unit"; exit 1; }
done
if id metrazh >/dev/null 2>&1; then echo 'Нужен новый сервер без учётной записи metrazh.'; exit 1; fi
useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin metrazh
install -d -o root -g metrazh -m 0750 "$dest" "$dest/n9n" "$dest/deploy"
install -o root -g metrazh -m 0640 ./*.py pyproject.toml uv.lock company.json "$dest/"
install -o root -g metrazh -m 0640 n9n/*.py n9n/example.json n9n/agent.service n9n/agent.timer n9n/VPS.md "$dest/n9n/"
install -o root -g metrazh -m 0640 deploy/metrazh-mail.service deploy/set-credential.sh "$dest/deploy/"
install -d -o metrazh -g metrazh -m 0700 "$dest/data"
cd "$dest"
umask 022
uv sync --locked --no-dev --no-managed-python --python /usr/bin/python3.12
.venv/bin/python -EsB -m n9n.agent check
.venv/bin/python -EsB -m n9n.agent setup
chown root:metrazh .env.manager
chmod 0640 .env.manager
install -m 0644 mail.service /etc/systemd/system/metrazh-mail.service
install -m 0644 n9n/agent.timer /etc/systemd/system/metrazh-node.timer
install -m 0644 n9n/agent.service /etc/systemd/system/metrazh-node.service
if [[ $(.venv/bin/python -c 'import json;print(json.load(open("company.json"))["source"])') == http ]]; then
  for key in catalog-url catalog-token; do
    bash deploy/set-credential.sh "$key"
    echo "LoadCredentialEncrypted=$key:/etc/credstore.encrypted/metrazh-$key" >> /etc/systemd/system/metrazh-node.service
  done
fi
bash deploy/set-credential.sh agent
systemctl daemon-reload
systemctl enable --now metrazh-node.timer
echo 'Таймер установлен. Почта и автоответы выключены. Следующие шаги в n9n/VPS.md.'
