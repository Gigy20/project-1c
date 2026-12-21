#!/bin/bash
# Run as root on the destination host. The secret never becomes a shell argument.
set -euo pipefail
set +x
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
if [[ $EUID != 0 || $# != 1 ]]; then
    echo 'Нужны root и одно имя настройки.' >&2
    exit 1
fi
case "$1" in
    supplier) prompt='Адрес тестового Gmail' ;;
    gmail-password) prompt='Пароль приложения Google' ;;
    openrouter) prompt='Обычный ключ OpenRouter с лимитом для одного клиента' ;;
    agent) prompt='Ключ узла из центра N9N' ;;
    catalog-url) prompt='HTTPS адрес тестовой выгрузки' ;;
    catalog-token) prompt='Ключ только чтения выгрузки' ;;
    *) echo 'Нет такой настройки.' >&2; exit 1 ;;
esac
validate_input() {
    local value
    IFS= read -r value || return 1
    case "$1" in
        supplier) [[ $value =~ ^[a-zA-Z0-9.]{3,64}@gmail[.]com$ ]] || return 1 ;;
        gmail-password) [[ ${value// /} =~ ^[a-zA-Z0-9]{16}$ ]] || return 1 ;;
        agent) [[ $value =~ ^[a-zA-Z0-9_-]{48}$ ]] || return 1 ;;
        catalog-url) [[ $value == https://* ]] || return 1 ;;
        catalog-token) [[ -n $value ]] || return 1 ;;
        openrouter) [[ $value =~ ^sk-or-[A-Za-z0-9_-]{20,}$ ]] || return 1 ;;
    esac
    builtin printf '%s' "$value"
}
store=/etc/credstore.encrypted
if [[ ! -d "$store" ]]; then
    install -d -o root -g root -m 0700 "$store"
fi
stage=$(mktemp -d "$store/.metrazh.XXXXXXXX")
trap 'rm -f -- "$stage/value"; rmdir -- "$stage"' EXIT
if ! systemd-ask-password "$prompt" | validate_input "$1" |
    systemd-creds encrypt --name="$1" - "$stage/value"; then
    echo 'Не удалось сохранить настройку. Проверьте ввод и поддержку systemd-creds.' >&2
    exit 1
fi
chmod 0600 "$stage/value"
mv -fT -- "$stage/value" "$store/metrazh-$1"
echo 'Зашифрованный файл обновлён. Проверьте конфигурацию перед перезапуском.'
