"""Loopback-only cabinet for the synthetic 1C training database."""
from __future__ import annotations

import argparse
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

HERE = Path(__file__).resolve().parent
PROTOCOL = "center-portal-demo-v1"
TEACHER_ACTIONS = {"schedule", "journal", "save_journal"}
ADMIN_ACTIONS = TEACHER_ACTIONS | {"students", "student", "refunds", "refund", "draft_refund", "explain"}
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_BODY = 128 * 1024
JOB_TTL = 900
BRIDGE_TTL = 12


@dataclass
class Session:
    role: str
    touched: float = field(default_factory=time.monotonic)


@dataclass
class Job:
    owner: str
    role: str
    action: str
    args: dict
    id: str = field(default_factory=lambda: str(uuid4()))
    created: float = field(default_factory=time.monotonic)
    state: str = "queued"
    started: float = 0
    outcome: dict | None = None

    def request(self):
        return dict(id=self.id, role=self.role, action=self.action, args=self.args)

    def status(self):
        return dict(id=self.id, state=self.state, outcome=self.outcome)


class Cabinet:
    def __init__(self, token):
        self.token = token
        self.lock = threading.Lock()
        self.sessions = {}
        self.jobs = {}
        self.bridge = {}
        self.last_seen = None

    def connected(self):
        return self.last_seen is not None and time.monotonic() - self.last_seen < BRIDGE_TTL

    def housekeep(self, now):
        self.sessions = {key: session for key, session in self.sessions.items() if now - session.touched < 8 * 3600}
        self.jobs = {key: job for key, job in self.jobs.items() if now - job.created < JOB_TTL}

    def login(self, role):
        with self.lock:
            self.housekeep(time.monotonic())
            token = secrets.token_urlsafe(24)
            self.sessions[token] = Session(role)
            return token

    def session(self, key):
        session = self.sessions.get(key)
        if session and time.monotonic() - session.touched < 8 * 3600:
            session.touched = time.monotonic()
            return session
        return None

    def info(self, key):
        with self.lock:
            session = self.session(key)
            return dict(role=session.role if session else None, connected=self.connected(), **self.bridge)

    def submit(self, owner, body):
        with self.lock:
            now = time.monotonic()
            self.housekeep(now)
            session = self.session(owner)
            if not session:
                raise RequestError(401, "Выберите роль учебного кабинета.")
            action = body.get("action")
            allowed = TEACHER_ACTIONS if session.role == "teacher" else ADMIN_ACTIONS
            if not isinstance(action, str) or action not in allowed:
                raise RequestError(403, "Действие недоступно для этой роли.")
            args = body.get("args", {})
            if not isinstance(args, dict):
                raise RequestError(400, "Некорректные параметры.")
            if not self.connected():
                raise RequestError(503, "Связь с 1С прервана. Откройте сеанс обмена.")
            for job in self.jobs.values():
                if (job.owner == owner and job.action == action and job.args == args
                        and job.state in ("queued", "running")):
                    return job.status()
            if sum(job.state in ("queued", "running") for job in self.jobs.values()) >= 32:
                raise RequestError(429, "1С обрабатывает запросы. Повторите через несколько секунд.")
            job = Job(owner, session.role, action, args)
            self.jobs[job.id] = job
            return job.status()

    def status(self, owner, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not self.session(owner) or not job or job.owner != owner:
                raise RequestError(404, "Запрос не найден.")
            return job.status()

    def next_job(self, body):
        if body.get("protocol") != PROTOCOL:
            raise RequestError(400, "Эта версия обмена не поддерживается.")
        date = body.get("today", "")
        lesson_day = body.get("lesson_day", "")
        teacher = body.get("teacher", "")
        if (not all(isinstance(value, str) for value in (date, lesson_day, teacher))
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", lesson_day)
                or not teacher):
            raise RequestError(400, "1С не передала параметры учебной базы.")
        with self.lock:
            now = time.monotonic()
            self.last_seen = now
            self.bridge = dict(today=date, lesson_day=lesson_day, teacher=teacher[:100])
            self.housekeep(now)
            for job in self.jobs.values():
                if job.state == "running":
                    if now - job.started <= 150:
                        return {"job": None}
                    job.state = "done"
                    job.outcome = dict(ok=False, error="Связь прервалась во время записи. Обновите документ в 1С.")
            for job in self.jobs.values():
                if job.state == "queued":
                    if now - job.created > 60:
                        job.state = "done"
                        job.outcome = dict(ok=False, error="1С не успела принять запрос. Обновите экран.")
                        continue
                    job.state = "running"
                    job.started = now
                    return {"job": job.request()}
            return {"job": None}

    def complete(self, body):
        with self.lock:
            self.last_seen = time.monotonic()
            job_id = body.get("id")
            outcome = body.get("outcome")
            if not isinstance(job_id, str) or not isinstance(outcome, dict) or type(outcome.get("ok")) is not bool:
                raise RequestError(400, "Некорректный результат 1С.")
            job = self.jobs.get(job_id)
            if job and job.state == "running":
                job.state, job.outcome = "done", outcome
            return {"received": True}


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Handler(BaseHTTPRequestHandler):
    server_version = "CenterCabinet"

    def do_GET(self):
        self.respond("GET")

    def do_POST(self):
        self.respond("POST")

    def respond(self, method):
        self._session_cookie = None
        try:
            path = urlsplit(self.path).path
            host = self.headers.get("Host", "")
            port = self.server.server_port
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                raise RequestError(403, "Кабинет доступен по локальному адресу.")
            if method == "GET" and path in STATIC:
                filename, media = STATIC[path]
                self.send_body(200, (HERE / filename).read_bytes(), media)
                return
            result = self.route(path, method, host)
            self.send_json(200, result)
        except RequestError as exc:
            self.send_json(exc.status, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            return

    def route(self, path, method, host):
        app = self.server.cabinet
        if path in ("/bridge/next", "/bridge/result") and method == "POST":
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), ("Bearer " + app.token).encode()):
                raise RequestError(403, "Сеанс обмена не подтвержден.")
            body = self.read_json()
            return app.next_job(body) if path.endswith("/next") else app.complete(body)
        if method == "POST" and self.headers.get("Origin") != "http://" + host:
            raise RequestError(403, "Запрос должен исходить из открытого кабинета.")
        key = self.session_key()
        if path == "/api/session" and method == "GET":
            return app.info(key)
        if path == "/api/login" and method == "POST":
            role = self.read_json().get("role")
            if role not in ("teacher", "admin"):
                raise RequestError(400, "Выберите преподавателя или администратора.")
            key = app.login(role)
            self._session_cookie = f"cabinet={key}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800"
            return app.info(key)
        if path == "/api/jobs" and method == "POST":
            return app.submit(key, self.read_json())
        if path.startswith("/api/jobs/") and method == "GET":
            return app.status(key, path.rsplit("/", 1)[-1])
        raise RequestError(404, "Страница не найдена.")

    def session_key(self):
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie["cabinet"].value if "cabinet" in cookie else ""

    def read_json(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RequestError(400, "Некорректный запрос.") from exc
        if not 0 < size <= MAX_BODY:
            raise RequestError(400, "Некорректный размер запроса.")
        try:
            body = json.loads(self.rfile.read(size))
        except (UnicodeError, ValueError) as exc:
            raise RequestError(400, "Некорректный JSON.") from exc
        if not isinstance(body, dict):
            raise RequestError(400, "Ожидается объект JSON.")
        return body

    def send_json(self, status, data):
        self.send_body(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def send_body(self, status, body, media):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        if self._session_cookie:
            self.send_header("Set-Cookie", self._session_cookie)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        if self.path not in ("/bridge/next", "/bridge/result") and not self.path.startswith("/api/jobs/"):
            super().log_message(fmt, *args)


def serve(port, connection):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.cabinet = Cabinet(secrets.token_urlsafe(32))
        connection.parent.mkdir(parents=True, exist_ok=True)
        temporary = connection.with_name(connection.name + "." + secrets.token_hex(4))
        with temporary.open("x", encoding="utf-8") as file:
            temporary.chmod(0o600)
            json.dump(dict(port=server.server_port, token=server.cabinet.token), file)
        temporary.replace(connection)
        print(f"Учебный кабинет: http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8774)
    parser.add_argument("--connection", type=Path, required=True)
    args = parser.parse_args()
    serve(args.port, args.connection)
