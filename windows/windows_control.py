"""Start, monitor and stop the Windows cabinet and its local processes."""

import argparse
import ctypes
from ctypes import wintypes
import json
import msvcrt
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from contextlib import contextmanager
from urllib.request import Request

# The Windows embeddable distribution leaves the script folder out of sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
from launch_windows import CABINET, HTTP, ROOT, RUNTIME, find_onec


STATE = RUNTIME / "windows-processes.json"
CONNECTION = RUNTIME / "connection.json"
DEMO_BASE = ROOT / "Результат" / "Конфигурация 1С" / "Демонстрационная база"
MODEL = "qwen3:8b"
OLLAMA = "http://127.0.0.1:11434"
NEW_SESSION = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
PSAPI = ctypes.WinDLL("psapi", use_last_error=True)
USER = ctypes.WinDLL("user32", use_last_error=True)
ENUM_WINDOW = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
SW_HIDE, WM_CLOSE, GW_OWNER = 0, 0x0010, 4
USER.EnumWindows.argtypes = (ENUM_WINDOW, wintypes.LPARAM)
USER.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
USER.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
USER.GetWindow.restype = wintypes.HWND
USER.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
USER.ShowWindowAsync.argtypes = (wintypes.HWND, wintypes.INT)
USER.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
KERNEL.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
KERNEL.OpenProcess.restype = wintypes.HANDLE
KERNEL.CloseHandle.argtypes = (wintypes.HANDLE,)
KERNEL.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
KERNEL.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
KERNEL.GetSystemTimes.argtypes = (ctypes.POINTER(wintypes.FILETIME),) * 3
KERNEL.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
KERNEL.CreateToolhelp32Snapshot.restype = wintypes.HANDLE


class MemoryCounters(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD),
                ("peak_working_set", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
                ("peak_paged_pool", ctypes.c_size_t), ("paged_pool", ctypes.c_size_t),
                ("peak_nonpaged_pool", ctypes.c_size_t), ("nonpaged_pool", ctypes.c_size_t),
                ("pagefile", ctypes.c_size_t), ("peak_pagefile", ctypes.c_size_t)]


class SystemMemory(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("load", wintypes.DWORD),
                ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                ("total_pagefile", ctypes.c_uint64), ("available_pagefile", ctypes.c_uint64),
                ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
                ("extended_virtual", ctypes.c_uint64)]


class ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("executable", wintypes.WCHAR * 260)]


PSAPI.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
KERNEL.GlobalMemoryStatusEx.argtypes = (ctypes.POINTER(SystemMemory),)
KERNEL.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
KERNEL.Process32NextW.argtypes = KERNEL.Process32FirstW.argtypes


def ticks(value):
    return (value.dwHighDateTime << 32) + value.dwLowDateTime


@contextmanager
def process_handle(pid, access=0x1000):  # PROCESS_QUERY_LIMITED_INFORMATION
    handle = KERNEL.OpenProcess(access, False, pid)
    try:
        yield handle
    finally:
        if handle:
            KERNEL.CloseHandle(handle)


def process_times(handle):
    created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
    if handle and KERNEL.GetProcessTimes(handle, created, exited, kernel, user) and not ticks(exited):
        return ticks(created), ticks(kernel) + ticks(user)
    return None


def identity(pid):
    with process_handle(pid) as handle:
        times = process_times(handle)
        return [pid, times[0]] if times else None


def owned_processes():
    try:
        records = json.loads(STATE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {name: record for name, record in records.items()
            if identity(record[0]) == record}


def save(owned):
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(owned), encoding="utf-8")
    for attempt in range(5):
        try:
            temporary.replace(STATE)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


@contextmanager
def switch_lock():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / "windows-switch.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        except OSError as error:
            raise RuntimeError("Другой запуск или остановка ТРПК ещё выполняется.") from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def spawn(owned, name, command, log, *, hidden=False, env=None):
    startup = subprocess.STARTUPINFO()
    if hidden:
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = SW_HIDE
    with (RUNTIME / log).open("ab") as output:
        child = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=subprocess.STDOUT,
                                 creationflags=NEW_SESSION, startupinfo=startup)
    record = identity(child.pid)
    if not record:
        raise RuntimeError(f"Процесс завершился при запуске. Журнал: {RUNTIME / log}")
    owned[name] = record
    save(owned)


def get_json(url, *, timeout=1, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with HTTP.open(request, timeout=timeout) as response:
            result = json.load(response)
            return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def eventually(check, timeout):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if check():
            return True
        time.sleep(0.25)
    return bool(check())


def bridge_windows(record):
    pid, started = record
    windows = []

    @ENUM_WINDOW
    def collect(window, _):
        owner_pid = wintypes.DWORD()
        USER.GetWindowThreadProcessId(window, ctypes.byref(owner_pid))
        if owner_pid.value == pid and not USER.GetWindow(window, GW_OWNER) and USER.GetWindowTextLengthW(window):
            windows.append(window)
        return True

    with process_handle(pid) as handle:
        times = process_times(handle)
        if times and times[0] == started:
            USER.EnumWindows(collect, 0)
    return windows


def hide_bridge(record):
    for window in bridge_windows(record):
        USER.ShowWindowAsync(window, SW_HIDE)


def can_bind(port):
    with socket.socket() as test:
        try:
            test.bind(("127.0.0.1", port))
        except OSError as error:
            if error.winerror in (10013, 10048):
                return False
            raise
    return True


def start_ollama(owned):
    if "ollama" not in owned and can_bind(11434):
        binary = shutil.which("ollama")
        if not binary:
            binary = Path(os.environ.get("LOCALAPPDATA", ROOT)) / "Programs/Ollama/ollama.exe"
        if not Path(binary).is_file():
            print("Ollama не найдена. Кабинет доступен с локальными правилами 1С.")
            return
        env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434", OLLAMA_NUM_PARALLEL="1",
                   OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_CONTEXT_LENGTH="2048")
        spawn(owned, "ollama", [str(binary), "serve"], "ollama.log", env=env)
    loaded = get_json(OLLAMA + "/api/ps").get("models", [])
    if "warm" not in owned and not qwen_model(loaded):
        spawn(owned, "warm", [sys.executable, "-X", "utf8", __file__, "warm"], "ollama.log")


def qwen_model(models):
    return next((model for model in models or [] if model.get("name", model.get("model")) == MODEL), None)


def warm():
    tags = {}

    def ready():
        tags.update(get_json(OLLAMA + "/api/tags"))
        return "models" in tags

    if not eventually(ready, 20):
        raise RuntimeError("Локальная Ollama не ответила на порту 11434.")
    if not qwen_model(tags["models"]):
        raise RuntimeError(f"Модель недоступна. Загрузите её командой ollama pull {MODEL}.")
    reply = get_json(OLLAMA + "/api/generate", timeout=180, payload={"model": MODEL, "stream": False,
                                                                    "keep_alive": "5m", "options": {"num_ctx": 2048}})
    if not reply.get("done"):
        raise RuntimeError("Ollama не завершила прогрев Qwen.")


def start(args, port, site):
    owned = owned_processes()
    onec = find_onec(args.onec_exe)
    base = CABINET / "База 1С"
    designer = CABINET / "Конфигуратор 1С"
    server = CABINET / "server.py"
    files = [server, base / "1Cv8.1CD"]
    if not args.no_designer:
        files.extend((designer / "1Cv8.1CD", DEMO_BASE / "1Cv8.1CD"))
    for file in files:
        if not file.is_file():
            raise RuntimeError(f"Не найден файл: {file}")

    if "site" not in owned:
        if not can_bind(port):
            raise RuntimeError(f"Порт {port} занят. Проверьте, открыт ли кабинет: {site}/")
        CONNECTION.unlink(missing_ok=True)
        spawn(owned, "site", [sys.executable, "-X", "utf8", str(server), "--port", str(port),
                              "--connection", str(CONNECTION)], "site.log")
    if not eventually(lambda: CONNECTION.is_file() and "connected" in get_json(site + "/api/session"), 8):
        raise RuntimeError(f"Кабинет не запустился. Журнал: {RUNTIME / 'site.log'}")
    if "bridge" not in owned:
        spawn(owned, "bridge", [str(onec), "ENTERPRISE", "/F", str(base), "/C", f"portal-demo={CONNECTION}",
                               "/Out", str(RUNTIME / "1c.log"), "/DisableStartupDialogs"],
              "1c-launch.log", hidden=True)
        eventually(lambda: bridge_windows(owned["bridge"]), 5)
    hide_bridge(owned["bridge"])
    if not args.no_designer and "designer" not in owned:
        spawn(owned, "designer", [str(onec), "DESIGNER", "/F", str(designer), "/DisableStartupDialogs"],
              "1c-launch.log")
    if not args.no_designer and "enterprise" not in owned:
        command = [str(onec), "ENTERPRISE", "/F", str(DEMO_BASE), "/C", "enterprise-start"]
        if args.onec_user:
            command.extend(["/N", args.onec_user, "/DisableStartupDialogs"])
        spawn(owned, "enterprise", command, "1c-launch.log")
    if os.environ.get("TRPK_SKIP_OLLAMA") != "1":
        try:
            start_ollama(owned)
        except (OSError, RuntimeError) as error:
            print(f"Ollama не запустилась. {error}")
    if os.environ.get("TRPK_SKIP_BROWSER") != "1":
        webbrowser.open(site + "/")
    print(f"Кабинет открыт по адресу {site}/", flush=True)


def terminate(record):
    pid, started = record
    with process_handle(pid, 0x1001) as handle:  # PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
        times = process_times(handle)
        if times and times[0] == started and not KERNEL.TerminateProcess(handle, 0):
            raise ctypes.WinError(ctypes.get_last_error())


def close_onec(records):
    for pid, started in records:
        command = (f"$p = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
                   f"if ($p -and $p.StartTime.ToFileTimeUtc() -eq {started}) {{ $null = $p.CloseMainWindow() }}")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=True)


def ollama_workers(owned):
    if "ollama" not in owned:
        return []
    parent, started = owned["ollama"]
    snapshot = KERNEL.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == ctypes.c_void_p(-1).value:
        return []
    children = {}
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        found = KERNEL.Process32FirstW(snapshot, entry)
        while found:
            children.setdefault(entry.parent, []).append(entry.pid)
            found = KERNEL.Process32NextW(snapshot, entry)
    finally:
        KERNEL.CloseHandle(snapshot)
    if identity(parent) != owned["ollama"]:
        return []
    workers, pending, visited = [], [(parent, started)], {parent}
    while pending:
        pid, birth = pending.pop()
        for child in children.get(pid, []):
            record = identity(child) if child not in visited else None
            if record and record[1] >= birth:
                visited.add(child)
                workers.append(record)
                pending.append(record)
    return workers


def stop():
    owned = owned_processes()
    native = [owned[name] for name in ("designer", "enterprise") if name in owned]
    workers = ollama_workers(owned)
    try:
        if "bridge" in owned:
            # A hidden window has no MainWindowHandle for CloseMainWindow().
            for window in bridge_windows(owned["bridge"]):
                USER.PostMessageW(window, WM_CLOSE, 0, 0)
        close_onec(native)
    finally:
        for name in ("warm", "ollama", "site"):
            if name in owned:
                terminate(owned[name])
        for record in workers:
            terminate(record)
        eventually(lambda: not owned_processes(), 8)
        remaining = owned_processes()
        save(remaining)
    if remaining.keys() & {"designer", "enterprise"}:
        raise RuntimeError("1С ожидает завершения. Сохраните изменения, закройте окно 1С и повторите выключение.")
    if "bridge" in remaining:
        raise RuntimeError("Сеанс обмена 1С ещё завершает работу. Повторите выключение.")
    if remaining:
        raise RuntimeError("Некоторые процессы проекта ещё завершаются. Повторите выключение.")
    print("Сайт и процессы проекта остановлены.")


def process_resources(record):
    with process_handle(record[0]) as handle:
        times = process_times(handle)
        if not times or times[0] != record[1]:
            return None
        memory = MemoryCounters()
        memory.size = ctypes.sizeof(memory)
        if not PSAPI.GetProcessMemoryInfo(handle, memory, memory.size):
            return None
        return memory.working_set, times[1]


def system_sample():
    idle, kernel, user = (wintypes.FILETIME() for _ in range(3))
    KERNEL.GetSystemTimes(idle, kernel, user)
    memory = SystemMemory()
    memory.size = ctypes.sizeof(memory)
    KERNEL.GlobalMemoryStatusEx(ctypes.byref(memory))
    return ticks(idle), ticks(kernel) + ticks(user), memory


def memory_label(value):
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.2f} ГиБ"
    return f"{value / 1024 ** 2:.0f} МиБ"


def monitor(site, continuous):
    previous_idle, previous_total, _ = system_sample()
    initial = owned_processes()
    previous = {tuple(record): metrics[1] for record in [*initial.values(), *ollama_workers(initial)]
                if (metrics := process_resources(record))}
    time.sleep(0.3)
    while True:
        owned = owned_processes()
        workers = ollama_workers(owned)
        session = get_json(site + "/api/session") if "site" in owned else {}
        online = isinstance(session.get("connected"), bool)
        frontend = False
        if online:
            try:
                with HTTP.open(site + "/", timeout=1) as response:
                    frontend = response.headers.get_content_type() == "text/html"
            except OSError:
                pass
        models = get_json(OLLAMA + "/api/ps").get("models")
        qwen = qwen_model(models)
        qwen_status = ("загружена" if qwen else "загружается" if "warm" in owned else
                       "выгружена из памяти" if models is not None else "Ollama недоступна")
        idle, total, memory = system_sample()
        delta = total - previous_total
        cpu = f"{100 * (1 - (idle - previous_idle) / delta):.1f}%" if delta else "—"
        current = {}

        def row(label, state, *roles, extra=()):
            ram, used, cpu_measured = 0, 0, False
            records = [owned[name] for name in roles if name in owned] + list(extra)
            for record in map(tuple, records):
                resources = process_resources(record)
                if resources:
                    size, now = resources
                    current[record] = now
                    ram += size
                    if record in previous and delta:
                        used += 100 * (now - previous[record]) / delta
                        cpu_measured = True
            ram_text = memory_label(ram) if ram else "—"
            cpu_text = f"{used:.1f}%" if cpu_measured else "—"
            return f"{label:<18} {state:<23} {ram_text:>10} {cpu_text:>8}"

        lines = [f"ТРПК  {time.strftime('%H:%M:%S')}   {site}/", "",
                 f"{'Компонент':<18} {'Состояние':<23} {'Память':>10} {'CPU':>8}",
                 row("Фронт", "доступен" if frontend else "недоступен"),
                 row("Бэк", "работает" if online else "выключен", "site"),
                 row("БД 1С", "подключена" if session.get("connected") else
                     "сеанс без связи" if "bridge" in owned else "отключена", "bridge"),
                 row("Конфигуратор 1С", "открыт" if "designer" in owned else "закрыт", "designer"),
                 row("1С:Предприятие", "открыто" if "enterprise" in owned else "закрыто", "enterprise"),
                 row("Модель Qwen", qwen_status, "ollama", "warm", extra=workers),
                 row("Проект", "", *owned, extra=workers), "",
                 f"Весь ПК  CPU {cpu}    Доступно ОЗУ {memory_label(memory.available)} из {memory_label(memory.total)}"]
        if qwen:
            lines.append(f"Qwen в памяти GPU: {memory_label(qwen.get('size_vram', 0))} по данным Ollama")
        if continuous:
            lines.append("Ctrl+C закрывает монитор. Для остановки проекта запустите Выкл.cmd.")
            os.system("cls")
        print("\n".join(lines), flush=True)
        if not continuous or not owned:
            return
        previous, previous_idle, previous_total = current, idle, total
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "status", "warm"), nargs="?", default="start")
    parser.add_argument("--onec-exe", type=Path, help="Путь к 1cv8t.exe или 1cv8.exe")
    parser.add_argument("--onec-user", help="Имя пользователя демонстрационной базы 1С")
    parser.add_argument("--no-designer", action="store_true", help="Только кабинет и сеанс обмена")
    args = parser.parse_args()
    try:
        port = int(os.environ.get("TRPK_PROJECT_PORT", "8774"))
        if not 1024 <= port <= 65535:
            raise ValueError("Некорректный локальный порт.")
        site = f"http://127.0.0.1:{port}"
        if args.action == "warm":
            warm()
        elif args.action == "status":
            monitor(site, False)
        else:
            with switch_lock():
                if args.action == "start":
                    start(args, port, site)
                else:
                    stop()
            if args.action == "start" and sys.stdout.isatty():
                monitor(site, True)
    except KeyboardInterrupt:
        print("\nМонитор закрыт.")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
