#!/bin/zsh
set -eu

cabinet_dir="$(cd -- "$(dirname -- "$0")" && pwd)"
cabinet_runtime="$cabinet_dir/.run"
cabinet_base="${CABINET_1C_BASE:-$cabinet_dir/База 1С}"
cabinet_client="${CABINET_1C_CLIENT:-/Applications/1cv8t.localized/8.5.1.1150/1cv8t.app/Contents/MacOS/1cv8t}"
cabinet_port="${CABINET_PORT:-8774}"
cabinet_url="http://127.0.0.1:$cabinet_port"
cabinet_connection="$cabinet_runtime/connection.json"

if [[ ! -x "$cabinet_client" || ! -f "$cabinet_base/1Cv8.1CD" ]]; then
    print -u2 "Нужны исполняемый файл 1С и отдельная файловая база с конфигурацией кабинета."
    exit 1
fi

mkdir -p "$cabinet_runtime"
if ! curl --noproxy '*' -fsS --max-time 2 "$cabinet_url/api/session" >/dev/null 2>&1; then
    nohup python3 "$cabinet_dir/server.py" --port "$cabinet_port" --connection "$cabinet_connection" \
        >"$cabinet_runtime/site.log" 2>&1 </dev/null &
    for attempt in {1..20}; do
        if curl --noproxy '*' -fsS --max-time 2 "$cabinet_url/api/session" >/dev/null 2>&1; then
            break
        fi
        sleep 0.3
    done
fi
if [[ ! -s "$cabinet_connection" ]] || ! curl --noproxy '*' -fsS --max-time 2 "$cabinet_url/api/session" >/dev/null 2>&1; then
    print -u2 "Не удалось запустить локальный кабинет. Подробности в $cabinet_runtime/site.log"
    exit 1
fi

if [[ "${CABINET_NO_BROWSER:-0}" != 1 ]]; then
    open "$cabinet_url/"
fi
if ! lsof -t "$cabinet_base/1Cv8.1CD" >/dev/null 2>&1; then
    exec "$cabinet_client" ENTERPRISE /F "$cabinet_base" /C "portal-demo=$cabinet_connection" \
        /DisableStartupDialogs /Out "$cabinet_runtime/1c.log"
fi
