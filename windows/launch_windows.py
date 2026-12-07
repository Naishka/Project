"""Launch the transferred local web cabinet and two file-mode 1C sessions."""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parent
CABINET = ROOT / "Результат" / "Веб-кабинет"
RUNTIME = CABINET / ".run"
SITE = "http://127.0.0.1:8774"
HTTP = build_opener(ProxyHandler({}))


def version_of(executable):
    version = executable.parent.parent.name
    fields = version.split(".")
    return tuple(map(int, fields)) if all(field.isdecimal() for field in fields) else ()


def find_onec(override):
    if override is not None:
        executable = override.resolve()
        if executable.is_file():
            return executable
        raise RuntimeError(f"Файл платформы 1С не найден: {executable}")

    candidates = []
    for location in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
        folder = os.environ.get(location)
        if folder:
            base = Path(folder)
            if location == "LOCALAPPDATA":
                base /= "Programs"
            for name in ("1cv8t.exe", "1cv8.exe"):
                candidates.extend(base.glob(f"1cv8*/8*/bin/{name}"))
    for name in ("1cv8t.exe", "1cv8.exe"):
        executable = shutil.which(name)
        if executable:
            candidates.append(Path(executable))
    if not candidates:
        raise RuntimeError("Установите учебную платформу 1С 8.5 или укажите её файл через --onec-exe.")
    return max(candidates, key=lambda exe: (
        version_of(exe) == (8, 5, 1, 1150), version_of(exe), exe.name.lower() == "1cv8t.exe",
    ))


def session_ready(backend, connection):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if backend.poll() is not None:
            return False
        if connection.is_file():
            try:
                with HTTP.open(SITE + "/api/session", timeout=1) as response:
                    if isinstance(json.load(response).get("connected"), bool):
                        return True
            except (OSError, ValueError):
                pass
        time.sleep(0.25)
    return False


def launch(args):
    onec = find_onec(args.onec_exe)
    base = CABINET / "База 1С"
    designer = CABINET / "Конфигуратор 1С"
    server = CABINET / "server.py"
    for file in (base / "1Cv8.1CD", designer / "1Cv8.1CD", server):
        if not file.is_file():
            raise RuntimeError(f"Не найден файл: {file}")

    try:
        with socket.socket() as port_check:
            port_check.bind(("127.0.0.1", 8774))
    except OSError as error:
        if error.winerror in (10013, 10048):
            raise RuntimeError("Порт 8774 недоступен. Проверьте, открыт ли кабинет: " + SITE) from error
        raise

    RUNTIME.mkdir(exist_ok=True)
    connection = RUNTIME / "connection.json"
    connection.unlink(missing_ok=True)
    log_path = RUNTIME / "site.log"
    with log_path.open("ab") as log:
        backend = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(server), "--port", "8774", "--connection", str(connection)],
            stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    try:
        if not session_ready(backend, connection):
            raise RuntimeError(f"Веб-кабинет не запустился. Журнал: {log_path}")
        subprocess.Popen(
            [str(onec), "ENTERPRISE", "/F", str(base), "/C", f"portal-demo={connection}",
             "/Out", str(RUNTIME / "1c.log"), "/DisableStartupDialogs"],
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        if not args.no_designer:
            subprocess.Popen(
                [str(onec), "DESIGNER", "/F", str(designer), "/DisableStartupDialogs"],
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        webbrowser.open(SITE + "/")
        print(f"Кабинет открыт по адресу {SITE}/. Платформа: {onec}", flush=True)
        print("Для завершения закройте окна 1С, затем нажмите Ctrl+C здесь.", flush=True)
        if backend.wait() != 0:
            raise RuntimeError(f"Веб-кабинет завершился с ошибкой. Журнал: {log_path}")
    except KeyboardInterrupt:
        print("\nКабинет остановлен.")
    finally:
        if backend.poll() is None:
            backend.terminate()
            backend.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onec-exe", type=Path, help="Путь к 1cv8t.exe или 1cv8.exe")
    parser.add_argument("--no-designer", action="store_true", help="Открыть только веб-кабинет и сеанс обмена")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.exit(1, "Этот файл служит для запуска на Windows. На Mac используйте Вкл.command.\n")
    try:
        launch(args)
    except (RuntimeError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
