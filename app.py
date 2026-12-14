"""Точка входа PortfolioForge: локальный FastAPI-бэкенд + рабочее окно pywebview.

Модуль поднимает uvicorn в фоновом потоке, отдаёт фронтенд и статику через FastAPI,
проксирует логи в браузер по WebSocket и запускает публикацию при нажатии кнопки.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import stat
import sys
import threading
import time
import webbrowser
from collections import deque
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
import webview
from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from github_manager import GitHubManager, GitPushConflictError, GitPushError, PublicationCancelled, ReleaseConflictError, RepositorySettingsError, _safe_github_call, is_git_oid
from github import GithubException
from readme_generator import generate_readme_content, load_existing_readme, extract_readme_metadata
from changelog_generator import ChangelogError, generate_changelog, list_changelog_refs
from project_templates import TemplateError, generate_templates
from local_output import OutputError, output_directory
from update_checker import (AUTHOR_URL, UpdateError, check_update, download_update,
                            validate_selection)
from project_scan import scan_project, open_project_entry, ScanFailure, MAX_FILES

BASE_DIR = Path(__file__).resolve().parent


def _installed_mode() -> bool:
    return os.getenv("PORTFOLIOFORGE_INSTALLED") == "1" or getattr(sys, "frozen", False)


def _data_directory() -> Path:
    # Source checkout retains its existing data. Installed launchers opt in
    # to per-user data independent of the installed version.
    if _installed_mode():
        if sys.platform == "win32":
            base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            if not base.is_absolute():
                base = Path.home() / "AppData" / "Local"
            return base.resolve() / "PortfolioForge" / "data"
        base = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        if not base.is_absolute():
            base = Path.home() / ".local" / "share"
        return base.resolve() / "portfolioforge" / "data"
    return BASE_DIR


def _plain_data_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise RuntimeError("Каталог данных PortfolioForge не должен быть ссылкой или точкой соединения.")


def _prepare_data_directory(path: Path) -> None:
    if _installed_mode():
        path.parent.parent.mkdir(parents=True, exist_ok=True)
        _plain_data_directory(path.parent)
        _plain_data_directory(path)
        _plain_data_directory(path / "logs")
    else:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)


DATA_DIR = _data_directory()
_prepare_data_directory(DATA_DIR)
ENV_PATH = DATA_DIR / ".env"
load_dotenv(ENV_PATH)

APP_TITLE = "PortfolioForge"
HOST = "127.0.0.1"
PORT = int(os.getenv("PORT", "8081"))
SESSION_HEADER = "X-PortfolioForge-Session"
WS_PROTOCOL = "portfolioforge.v1"
SESSION_SECRET = secrets.token_urlsafe(32)
_REVIEW_KEY = secrets.token_bytes(32)
_REVIEW_TTL = 30 * 60

# Имя тега Git: латиница, цифры, точка, дефис, подчёркивание.
TAG_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")

app = FastAPI(title=APP_TITLE, docs_url=None, redoc_url=None, openapi_url=None)
desktop_window: Any = None
_folder_dialog_lock = threading.Lock()
_manual_preflight_lock = threading.Lock()
_changelog_lock = threading.Lock()
_templates_lock = threading.Lock()
_updates_lock = threading.Lock()
_release_create_lock = threading.Lock()

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _local_authority() -> str:
    # Браузер не включает порт HTTP по умолчанию в location.origin.
    return HOST if PORT == 80 else f"{HOST}:{PORT}"


def _trusted_local_request(connection: HTTPConnection, *, require_origin: bool = False) -> bool:
    """Проверяем реального соседа и веб-границу независимо от авторизации."""
    try:
        if connection.client is None or not ipaddress.ip_address(connection.client.host).is_loopback:
            return False
    except ValueError:
        return False
    headers = connection.headers
    authority = _local_authority()
    if headers.getlist("host") != [authority]:
        return False
    origins = headers.getlist("origin")
    if (origins or require_origin) and origins != [f"http://{authority}"]:
        return False
    fetch_site = headers.getlist("sec-fetch-site")
    return fetch_site in ([], ["same-origin"], ["none"])


def _valid_session(value: str) -> bool:
    return secrets.compare_digest(value.encode("utf-8"), SESSION_SECRET.encode("ascii"))


@app.middleware("http")
async def protect_local_api(request: Request, call_next):
    if not _trusted_local_request(request):
        return JSONResponse({"error": "Запрос не из локального интерфейса."}, status_code=403)
    public = request.method in {"GET", "HEAD"} and (
        request.url.path == "/" or request.url.path.startswith("/static/")
    )
    if not public:
        values = request.headers.getlist(SESSION_HEADER)
        if len(values) != 1 or not _valid_session(values[0]):
            return JSONResponse({"error": "Требуется сессия приложения."}, status_code=401)
    response = await call_next(request)
    if not public or request.url.path == "/":
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


logger = logging.getLogger("portfolioforge")
logger.setLevel(logging.INFO)

# --- Брокер логов: рассылает записи фронтенду через WebSocket -----------------
ws_loop: asyncio.AbstractEventLoop | None = None
ws_clients: set[WebSocket] = set()
log_buffer: deque[dict[str, Any]] = deque(maxlen=200)
_log_buffer_lock = threading.Lock()
_publication_log_context = threading.local()
_ws_lock = asyncio.Lock()


@contextmanager
def _publication_log_scope(job_id):
    previous = getattr(_publication_log_context, "job_id", None)
    _publication_log_context.job_id = job_id
    try:
        yield
    finally:
        _publication_log_context.job_id = previous


class WebSocketLogHandler(logging.Handler):
    """Лог-обработчик: пересылает каждую запись всем подключённым клиентам."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:
            return
        frame = {"type": "log", "message": message}
        job_id = getattr(_publication_log_context, "job_id", None)
        if job_id is not None:
            frame["job_id"] = job_id
        with _log_buffer_lock:
            log_buffer.append(frame)
        _schedule_ws(frame)


def _schedule_ws(frame: dict[str, Any]) -> None:
    """Schedule on the server loop, never send directly from worker threads."""
    loop = ws_loop
    if loop is None or loop.is_closed():
        return
    payload = json.dumps(frame)
    try:
        loop.call_soon_threadsafe(lambda: asyncio.create_task(_broadcast_to_clients(payload)))
    except RuntimeError:
        pass


async def _broadcast_to_clients(payload: str) -> None:
    """Thread-safe broadcast to all WebSocket clients."""
    if ws_loop is None or not ws_clients:
        return
    async with _ws_lock:
        disconnected: list[WebSocket] = []
        for client in list(ws_clients):
            try:
                await client.send_text(payload)
            except Exception:
                disconnected.append(client)
        for client in disconnected:
            ws_clients.discard(client)


formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")

ws_handler = WebSocketLogHandler()
ws_handler.setFormatter(formatter)
logger.addHandler(ws_handler)

# Дублируем логи в консоль сервера
console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)
logger.addHandler(console_handler)

# --- Файловое логирование в папку logs/ --------------------------------------
LOGS_DIR = DATA_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

file_handler = RotatingFileHandler(
    LOGS_DIR / "app.log",
    maxBytes=5 * 1024 * 1024,  # 5 МБ на файл
    backupCount=5,             # хранить 5 старых файлов
    encoding="utf-8",
)
file_handler.setFormatter(formatter)
logger.addHandler(file_handler)


def log_info(message: str) -> None:
    logger.info(message)


class PublicationTasks:
    """One active publication per desktop server. All transitions share one lock."""

    ACTIVE = frozenset({"validating", "running", "cancelling", "committing"})
    TERMINAL = frozenset({"succeeded", "cancelled", "failed", "conflict", "uncertain"})
    TRANSITIONS = {
        "validating": {"running", "cancelling", "failed"},
        "running": {"running", "cancelling", "committing", "failed", "conflict"},
        "cancelling": {"cancelled", "failed", "conflict"},
        "committing": {"committing", "succeeded", "uncertain"},
    }

    # Do not evict receipts: a delayed POST must never become eligible again.
    # This is bounded and fail-closed; a fresh desktop process has a new session.
    MAX_REQUESTS = 16384

    def __init__(self):
        self._lock = threading.Lock()
        self._version = 0
        self._job = None
        self._event = None
        self._requests = {}
        self._settings_active = False

    def begin_settings(self):
        with self._lock:
            if self._settings_active or (self._job and self._job["state"] in self.ACTIVE):
                return False
            self._settings_active = True
            return True

    def end_settings(self):
        with self._lock:
            self._settings_active = False

    def _snapshot(self):
        # All public values are scalars; no request payload or credentials.
        return {"type": "publication", "version": self._version,
                "job": dict(self._job) if self._job is not None else None}

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def _change(self, state, message, **fields):
        assert state in self.TRANSITIONS[self._job["state"]]
        self._job.update(state=state, message=message,
                         cancellable=state in {"validating", "running"}, **fields)
        self._version += 1
        snapshot = self._snapshot()
        _schedule_ws(snapshot)
        return snapshot

    def reserve(self, request_id):
        with self._lock:
            if request_id is not None:
                if request_id in self._requests or len(self._requests) >= self.MAX_REQUESTS:
                    return None, None, self._snapshot()
                self._requests[request_id] = "discarded"
            if self._settings_active or (self._job and self._job["state"] in self.ACTIVE):
                return None, None, self._snapshot()
            if request_id is not None:
                self._requests[request_id] = "accepted"
            self._event = threading.Event()
            job_id = secrets.token_hex(16)
            self._job = {
                "id": job_id, "request_id": request_id, "state": "validating",
                "percent": 0, "message": "Сервер проверяет проект…", "cancellable": True,
                "url": None, "expected_remote_oid": None,
            }
            self._version += 1
            snapshot = self._snapshot()
            _schedule_ws(snapshot)
            return job_id, self._event, snapshot

    def resolve(self, request_id):
        """Atomically acknowledge acceptance or fence out an unaccepted POST."""
        with self._lock:
            resolution = self._requests.get(request_id)
            if resolution is None:
                resolution = "discarded"
                if len(self._requests) < self.MAX_REQUESTS:
                    self._requests[request_id] = resolution
                # A full ledger already rejects all new request IDs.
            return {**self._snapshot(), "resolved_request_id": request_id,
                    "resolution": resolution}

    def start(self, job_id):
        with self._lock:
            if self._job["id"] != job_id or self._job["state"] != "validating":
                return False
            self._change("running", "Подготовка публикации…")
            return True

    def progress(self, job_id, percent, message):
        with self._lock:
            if self._job["id"] == job_id and self._job["state"] in {"running", "committing"}:
                self._change(self._job["state"], message, percent=max(
                    self._job["percent"], min(99, max(0, percent))))

    def begin_remote(self, job_id):
        with self._lock:
            if self._job["id"] != job_id or self._job["state"] != "running":
                raise PublicationCancelled()
            self._change("committing", "Начата операция на GitHub. Отмена недоступна.")

    def cancel(self, job_id):
        with self._lock:
            if not self._job or self._job["id"] != job_id:
                return False, self._snapshot()
            state = self._job["state"]
            if state == "cancelling":
                return True, self._snapshot()
            if state not in {"validating", "running"}:
                return False, self._snapshot()
            self._event.set()
            return True, self._change("cancelling", "Отмена запрошена. Ожидаем завершения безопасного этапа…")

    def finish(self, job_id, state, message, **fields):
        with self._lock:
            if not self._job or self._job["id"] != job_id or self._job["state"] not in self.ACTIVE:
                return self._snapshot()
            old = self._job["state"]
            if old == "committing" and state != "succeeded":
                state = "uncertain"
                fields = {}
                message = ("Операция на GitHub началась, но итог не подтверждён полностью. "
                           "Проверьте репозиторий и ветку перед повтором. " + message)
            elif state not in self.TRANSITIONS[old]:
                state = "failed"
                fields = {}
                message = "Публикация не завершена. Итог операции не подтверждён."
            if state == "succeeded":
                fields["percent"] = 100
            return self._change(state, message, **fields)


publication_tasks = PublicationTasks()


# --- Хранилище сохранённых репозиториев ---------------------------------------
REPOS_FILE = DATA_DIR / "saved_repos.json"

# --- Хранилище последней выбранной папки -------------------------------------
LAST_FOLDER_FILE = DATA_DIR / "last_folder.json"


def _load_last_folder() -> str | None:
    """Возвращает последний выбранный пользователем путь к папке проекта."""
    if not LAST_FOLDER_FILE.exists():
        return None
    try:
        data = json.loads(LAST_FOLDER_FILE.read_text(encoding="utf-8"))
        folder = data.get("folder") if isinstance(data, dict) else None
        if isinstance(folder, str) and folder:
            path = Path(folder)
            if path.is_absolute() and path.is_dir():
                return str(path)
        return None
    except (ValueError, OSError):
        return None


def _save_last_folder(folder_path: str) -> None:
    """Сохраняет последний выбранный путь к папке между запусками приложения."""
    LAST_FOLDER_FILE.write_text(
        json.dumps({"folder": folder_path}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _load_repos() -> list[dict[str, Any]]:
    """Загружает список сохранённых репозиториев из JSON."""
    if not REPOS_FILE.exists():
        return []
    try:
        return json.loads(REPOS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def _save_repos(repos: list[dict[str, Any]]) -> None:
    """Сохраняет список репозиториев в JSON."""
    REPOS_FILE.write_text(json.dumps(repos, ensure_ascii=False, indent=2), encoding="utf-8")


def _get_last_published_url() -> str | None:
    """Возвращает URL последнего опубликованного репозитория из сохранённых."""
    repos = _load_repos()
    if not repos:
        return None
    # Берём самый новый по updated_at
    repos_sorted = sorted(
        repos,
        key=lambda r: r.get("updated_at", ""),
        reverse=True
    )
    return repos_sorted[0].get("url")


@app.on_event("startup")
async def _startup() -> None:
    """Запоминает запущенный event loop uvicorn для межпоточной отправки логов."""
    global ws_loop
    ws_loop = asyncio.get_running_loop()


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    """Отдаёт главную страницу UI."""
    html_path = BASE_DIR / "templates" / "index.html"
    content = html_path.read_text(encoding="utf-8")
    return HTMLResponse(content=content)


def _select_native_folder() -> JSONResponse:
    # pywebview marshals dialogs to the native UI thread on both GTK and
    # Windows. Never create a second window or start Tk from an ASGI thread.
    if not _folder_dialog_lock.acquire(blocking=False):
        return JSONResponse({"error": "Диалог выбора папки уже открыт."}, status_code=409)
    try:
        window = desktop_window
        if window is None:
            return JSONResponse({"error": "Нативное окно приложения недоступно."}, status_code=503)
        try:
            selected = window.create_file_dialog(
                webview.FileDialog.FOLDER,
                directory=_load_last_folder() or str(Path.home()),
                allow_multiple=False,
            )
            if not selected:
                return JSONResponse({"path": "", "cancelled": True})
            if isinstance(selected, (str, bytes)) or len(selected) != 1:
                raise ValueError("Invalid dialog result")
            path = Path(selected[0]).resolve(strict=True)
            if not path.is_dir():
                raise ValueError("Not a directory")
        except Exception:
            return JSONResponse({"error": "Не удалось открыть диалог или выбрать доступную папку."}, status_code=500)
        response = {"path": str(path), "repo_name": path.name}
        try:
            _save_last_folder(str(path))
        except OSError:
            response["warning"] = "Папка выбрана, но не удалось сохранить её для следующего запуска."
        return JSONResponse(response)
    finally:
        _folder_dialog_lock.release()


@app.post("/select-folder")
async def select_folder() -> JSONResponse:
    return await run_in_threadpool(_select_native_folder)


def _select_native_markdown() -> JSONResponse:
    """Only the native chooser can authorize reading a local Markdown file."""
    if not _folder_dialog_lock.acquire(blocking=False):
        return JSONResponse({"error": "Диалог выбора файла уже открыт."}, status_code=409)
    try:
        window = desktop_window
        if window is None:
            return JSONResponse({"error": "Нативное окно недоступно."}, status_code=503)
        selected = window.create_file_dialog(
            webview.FileDialog.OPEN, directory=_load_last_folder() or str(Path.home()),
            allow_multiple=False, file_types=("Markdown (*.md;*.markdown)",),
        )
        if not selected:
            return JSONResponse({"cancelled": True})
        if isinstance(selected, (str, bytes)) or len(selected) != 1:
            raise ValueError("Invalid selection")
        path = Path(selected[0])
        if not path.is_absolute() or path.suffix.casefold() not in {".md", ".markdown"}:
            raise ValueError("Invalid Markdown file")
        with open_project_entry(path.parent.resolve(strict=True), Path(path.name)) as (info, stream, linked):
            if linked or info.st_size > 2 * 1024 * 1024:
                raise ValueError("Invalid Markdown file")
            data = stream.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                raise ValueError("File too large")
        return JSONResponse({"content": data.decode("utf-8-sig"), "name": path.name})
    except (OSError, ValueError, UnicodeError, ScanFailure):
        return JSONResponse({"error": "Выберите обычный Markdown-файл UTF-8 размером до 2 МиБ."}, status_code=400)
    except Exception:
        return JSONResponse({"error": "Не удалось открыть диалог выбора Markdown."}, status_code=500)
    finally:
        _folder_dialog_lock.release()


@app.post("/select-markdown")
async def select_markdown() -> JSONResponse:
    return await run_in_threadpool(_select_native_markdown)


async def _changelog_request(request: Request, generate: bool) -> JSONResponse:
    try:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 32768:
                raise ValueError
            raw.extend(chunk)
        data = json.loads(raw)
        keys = {"folder", "base", "target", "version"} if generate else {"folder"}
        if not isinstance(data, dict) or set(data) != keys:
            raise ValueError
        for key, value in data.items():
            limit = 4096 if key == "folder" else 1024
            if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError
            value.encode("utf-8")
        if not Path(data["folder"]).is_absolute() or (generate and not data["target"]):
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        return JSONResponse({"error": "Укажите локальную папку и корректный диапазон Git."}, status_code=400)

    def read_history():
        if not _changelog_lock.acquire(blocking=False):
            return JSONResponse({"error": "Предыдущая генерация ещё выполняется."}, status_code=409)
        try:
            result = generate_changelog(**data) if generate else list_changelog_refs(data["folder"])
            return JSONResponse(result)
        except ChangelogError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except Exception:
            return JSONResponse({"error": "Не удалось безопасно прочитать историю Git."}, status_code=500)
        finally:
            _changelog_lock.release()
    return await run_in_threadpool(read_history)


@app.post("/changelog/refs")
async def changelog_refs(request: Request) -> JSONResponse:
    return await _changelog_request(request, False)


@app.post("/changelog/generate")
async def changelog_generate(request: Request) -> JSONResponse:
    return await _changelog_request(request, True)


async def _small_json(request: Request, limit=32768):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise ValueError
        raw.extend(chunk)
    return json.loads(raw)


def _local_receipt(kind, data, identity, expires):
    raw = json.dumps([kind, data, list(identity), expires], sort_keys=True,
                     ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    return hmac.new(_REVIEW_KEY, raw, hashlib.sha256).hexdigest()


async def _templates_request(request: Request, save: bool):
    try:
        body = await _small_json(request)
        if not isinstance(body, dict) or set(body) != (
                {"data", "proof", "expires", "confirm"} if save else {"data"}):
            raise ValueError
        data = body["data"]
        files = generate_templates(data)
        if not Path(data["folder"]).is_absolute():
            raise ValueError
        if save and (body["confirm"] is not True or type(body["expires"]) is not int or
                     not isinstance(body["proof"], str) or not re.fullmatch(r"[a-f0-9]{64}", body["proof"])):
            raise ValueError
    except TemplateError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except (ValueError, TypeError, UnicodeError):
        return JSONResponse({"error": "Некорректный запрос шаблонов."}, status_code=400)

    def operation():
        if not _templates_lock.acquire(blocking=False):
            return JSONResponse({"error": "Предыдущая операция с шаблонами выполняется."}, status_code=409)
        reserved = False
        created = []
        try:
            selected = _load_last_folder()
            if not selected or Path(selected) != Path(data["folder"]):
                raise OutputError("Сначала выберите эту папку в главном окне.")
            if save:
                reserved = publication_tasks.begin_settings()
                if not reserved:
                    return JSONResponse({"error": "Дождитесь завершения операции публикации."}, status_code=409)
            with output_directory(data["folder"]) as destination:
                existing = [name for name in files if destination.exists(name)]
                if not save:
                    expires = int(time.time()) + 1800
                    return JSONResponse({"files": files, "existing": existing, "expires": expires,
                                         "proof": _local_receipt("templates", data, destination.identity, expires)})
                if (body["expires"] < int(time.time()) or not hmac.compare_digest(
                        body["proof"], _local_receipt("templates", data, destination.identity, body["expires"]))):
                    return JSONResponse({"error": "Предпросмотр устарел. Сформируйте шаблоны заново."}, status_code=409)
                if existing:
                    return JSONResponse({"error": "Файлы уже существуют. Ничего не перезаписано.",
                                         "existing": existing, "created": []}, status_code=409)
                for name, content in files.items():
                    destination.write(name, lambda stream: stream.write(content.encode("utf-8")))
                    created.append(name)
            return JSONResponse({"ok": True, "created": created})
        except (OutputError, OSError):
            return JSONResponse({"error": "Не удалось безопасно завершить запись. Существующие файлы не перезаписываются.",
                                 "created": created}, status_code=409)
        finally:
            if reserved:
                publication_tasks.end_settings()
            _templates_lock.release()
    return await run_in_threadpool(operation)


@app.post("/templates/preview")
async def templates_preview(request: Request):
    return await _templates_request(request, False)


@app.post("/templates/save")
async def templates_save(request: Request):
    return await _templates_request(request, True)


def _update_check():
    if not _updates_lock.acquire(blocking=False):
        return JSONResponse({"error": "Операция обновления уже выполняется."}, status_code=409)
    try:
        result = check_update()
        if result["selection"] is not None:
            expires = int(time.time()) + 1800
            result.update(expires=expires, proof=_local_receipt("update", result["selection"], (), expires))
        return JSONResponse(result)
    except UpdateError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    except Exception:
        return JSONResponse({"error": "Не удалось безопасно проверить обновления."}, status_code=502)
    finally:
        _updates_lock.release()


@app.post("/updates/check")
async def updates_check(request: Request):
    try:
        if await _small_json(request) != {}:
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        return JSONResponse({"error": "Некорректный запрос."}, status_code=400)
    return await run_in_threadpool(_update_check)


@app.post("/updates/download")
async def updates_download(request: Request):
    try:
        body = await _small_json(request)
        if (not isinstance(body, dict) or set(body) != {"selection", "proof", "expires", "confirm"} or
                body["confirm"] is not True or type(body["expires"]) is not int or
                not isinstance(body["proof"], str) or not re.fullmatch(r"[a-f0-9]{64}", body["proof"])):
            raise ValueError
        selection = body["selection"]
        validate_selection(selection)
        def receipt_valid():
            return (body["expires"] >= int(time.time()) and hmac.compare_digest(
                body["proof"], _local_receipt("update", selection, (), body["expires"])))
        if not receipt_valid():
            return JSONResponse({"error": "Проверка обновлений устарела. Повторите её."}, status_code=409)
    except (ValueError, TypeError, UnicodeError):
        return JSONResponse({"error": "Некорректный выбор обновления."}, status_code=400)

    def operation():
        if not _updates_lock.acquire(blocking=False):
            return JSONResponse({"error": "Операция обновления уже выполняется."}, status_code=409)
        try:
            if not _folder_dialog_lock.acquire(blocking=False):
                return JSONResponse({"error": "Диалог выбора папки уже открыт."}, status_code=409)
            try:
                if desktop_window is None:
                    return JSONResponse({"error": "Нативное окно недоступно."}, status_code=503)
                selected = desktop_window.create_file_dialog(
                    webview.FileDialog.FOLDER, directory=str(Path.home()), allow_multiple=False)
                if not selected:
                    return JSONResponse({"cancelled": True})
                if isinstance(selected, (str, bytes)) or len(selected) != 1:
                    raise OutputError("Некорректная папка.")
                path = Path(selected[0])
            finally:
                _folder_dialog_lock.release()
            if not receipt_valid():
                return JSONResponse({"error": "Проверка обновлений устарела. Повторите её."}, status_code=409)
            with output_directory(path) as directory:
                if directory.exists(selection["name"]):
                    return JSONResponse({"error": "Файл уже существует. Выберите другую папку."}, status_code=409)
                digest = download_update(selection, directory)
            return JSONResponse({"ok": True, "path": str(path / selection["name"]), "sha256": digest})
        except UpdateError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        except (OutputError, OSError):
            return JSONResponse({"error": "Не удалось безопасно сохранить файл. Существующий файл не заменяется."}, status_code=409)
        except Exception:
            return JSONResponse({"error": "Загрузка не подтверждена. Проверьте папку назначения."}, status_code=502)
        finally:
            _updates_lock.release()
    return await run_in_threadpool(operation)


@app.post("/author/open")
async def author_open(request: Request):
    try:
        if await _small_json(request) != {}:
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        return JSONResponse({"error": "Некорректный запрос."}, status_code=400)
    try:
        if await run_in_threadpool(webbrowser.open, AUTHOR_URL, 2):
            return JSONResponse({"ok": True})
    except Exception:
        pass
    return JSONResponse({"error": "Не удалось открыть браузер. Скопируйте адрес профиля."}, status_code=502)


@app.post("/generate-readme")
async def generate_readme_endpoint(request: Request) -> JSONResponse:
    """Генерирует содержимое README.md для предпросмотра и редактирования."""
    data: dict[str, Any] = await request.json()
    project_name = (data.get("project_name") or "").strip()
    description = (data.get("description") or "").strip()
    tech_stack = (data.get("tech_stack") or "").strip()
    demo_link = (data.get("demo_link") or "").strip()
    private = bool(data.get("private"))

    if not project_name:
        return JSONResponse({"error": "Укажите название проекта"}, status_code=400)

    content = generate_readme_content(
        project_name, description, tech_stack, demo_link, private
    )
    return JSONResponse({"content": content})


_token_save_lock = threading.Lock()
_repos_lock = threading.RLock()


@app.post("/validate-token")
async def validate_token(request: Request) -> JSONResponse:
    data = await request.json()
    token = (data.get("token") or "").strip()

    def validate():
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            ok, message = manager.validate_token(token)
            return JSONResponse({"ok": ok, "message": message})
        except Exception:
            return JSONResponse({"ok": False, "message": "Не удалось проверить токен."}, status_code=502)
        finally:
            _close_publication_manager(manager)

    return await run_in_threadpool(validate)


@app.post("/save-token")
async def save_token(request: Request) -> JSONResponse:
    data = await request.json()
    token = (data.get("token") or "").strip()
    if not token:
        return JSONResponse({"ok": False, "message": "Токен не может быть пустым."}, status_code=400)

    def save():
        with _token_save_lock:
            manager = None
            try:
                manager = GitHubManager(env_path=ENV_PATH)
                ok, message = manager.validate_token(token)
                if not ok:
                    return JSONResponse({"ok": False, "message": message}, status_code=400)
                manager.save_token(token)
                log_info("GITHUB_TOKEN сохранён в .env и прошёл валидацию.")
                return JSONResponse({"ok": True, "message": "Токен сохранён и подтверждён."})
            except Exception:
                return JSONResponse({"ok": False, "message": "Не удалось проверить или сохранить токен."}, status_code=500)
            finally:
                _close_publication_manager(manager)

    return await run_in_threadpool(save)


def _repo_identity(repo: dict) -> str:
    name = repo.get("full_name")
    if isinstance(name, str) and _valid_release_repo(name):
        return name.casefold()
    url = repo.get("url")
    if isinstance(url, str) and url.startswith("https://github.com/"):
        name = url.removeprefix("https://github.com/").rstrip("/")
        if _valid_release_repo(name):
            return name.casefold()
    return ""


def _upsert_repo(data: dict) -> list:
    with _repos_lock:
        identity = _repo_identity(data)
        repos = [r for r in _load_repos() if not (
            _repo_identity(r) == identity if identity else r.get("name") == data.get("name") and not _repo_identity(r)
        )]
        repos.insert(0, data)
        _save_repos(repos)
        return repos


@app.get("/repos")
async def list_repos() -> JSONResponse:
    with _repos_lock:
        return JSONResponse(_load_repos())


@app.post("/repos")
async def add_repo(request: Request) -> JSONResponse:
    data = await request.json()
    return JSONResponse({"ok": True, "repos": _upsert_repo(data)})


def _remove_repo(name: str, remote: bool, *, canonical: bool) -> JSONResponse:
    with _repos_lock:
        repos = _load_repos()
        matches = [r for r in repos if (
            _repo_identity(r) == name.casefold() if canonical else r.get("name") == name
        )]
        if not matches:
            return JSONResponse({"ok": False, "message": "Репозиторий не найден в библиотеке"}, status_code=404)
        if not canonical and len(matches) != 1:
            return JSONResponse({"ok": False, "message": "Укажите полное имя owner/repo."}, status_code=409)
        identity = _repo_identity(matches[0])
        if remote and not identity:
            return JSONResponse({"ok": False, "message": "Нужно полное имя репозитория."}, status_code=400)
        if not remote:
            _save_repos([r for r in repos if r not in matches])
            return JSONResponse({"ok": True})
    if not _release_create_lock.acquire(blocking=False):
        return JSONResponse({"ok": False, "message": "Другая операция GitHub ещё выполняется."}, status_code=409)
    tasks = publication_tasks
    reserved = False
    manager = None
    try:
        reserved = tasks.begin_settings()
        if not reserved:
            return JSONResponse({"ok": False, "message": "Дождитесь завершения публикации."}, status_code=409)
        manager = GitHubManager(env_path=ENV_PATH)
        if not manager.github or not manager.token:
            return JSONResponse({"ok": False, "message": "Токен не задан"}, status_code=400)
        full_name = matches[0].get("full_name") or identity
        if not _valid_release_repo(full_name) or full_name.casefold() != identity:
            full_name = identity
        ok, message = manager.delete_repo(full_name)
        if not ok:
            return JSONResponse({"ok": False, "message": message}, status_code=502)
        with _repos_lock:
            _save_repos([r for r in _load_repos() if _repo_identity(r) != identity])
        return JSONResponse({"ok": True, "message": message})
    except Exception:
        return JSONResponse({"ok": False, "message": "Удаление не подтверждено. Проверьте GitHub."}, status_code=502)
    finally:
        try:
            _close_publication_manager(manager)
        finally:
            if reserved:
                tasks.end_settings()
            _release_create_lock.release()


@app.delete("/repos")
async def delete_repo_exact(full_name: str, remote: bool = False) -> JSONResponse:
    if not _valid_release_repo(full_name):
        return JSONResponse({"ok": False, "message": "Укажите полное имя owner/repo."}, status_code=400)
    return await run_in_threadpool(_remove_repo, full_name, remote, canonical=True)


@app.delete("/repos/{name}")
async def delete_repo(name: str) -> JSONResponse:
    return await run_in_threadpool(_remove_repo, name, False, canonical=False)


@app.delete("/repos/{name}/delete-github")
async def delete_github_repo(name: str) -> JSONResponse:
    return await run_in_threadpool(_remove_repo, name, True, canonical=False)


@app.get("/last-published")
async def get_last_published() -> JSONResponse:
    """Возвращает URL последнего опубликованного репозитория."""
    return JSONResponse({"url": _get_last_published_url()})


@app.get("/last-folder")
async def get_last_folder() -> JSONResponse:
    """Возвращает последний выбранный путь к папке проекта."""
    return JSONResponse({"folder": _load_last_folder()})


@app.get("/user-repos")
async def list_user_repos() -> JSONResponse:
    """Возвращает список репозиториев пользователя из GitHub API."""
    def load():
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"repos": [], "error": "Токен не задан"}, status_code=400)
            repos = [
                {"name": repo.name, "full_name": repo.full_name, "description": repo.description or "",
                 "url": repo.html_url, "private": repo.private}
                for repo in manager.github.get_user().get_repos()
            ]
            return JSONResponse({"repos": repos})
        except Exception:
            return JSONResponse({"repos": [], "error": "Не удалось загрузить репозитории."}, status_code=502)
        finally:
            _close_publication_manager(manager)

    return await run_in_threadpool(load)


@app.post("/repos/manual")
async def add_manual_repo(request: Request) -> JSONResponse:
    """Добавляет репозиторий в библиотеку вручную по ссылке с GitHub."""
    data: dict[str, Any] = await request.json()
    url = (data.get("url") or "").strip()
    if not url:
        return JSONResponse({"ok": False, "message": "Укажите ссылку на репозиторий"}, status_code=400)

    # Парсим ссылку вида https://github.com/owner/repo
    parts = url.rstrip("/").split("/")
    if len(parts) < 5 or parts[2] != "github.com":
        return JSONResponse(
            {"ok": False, "message": "Неверная ссылка. Ожидается https://github.com/owner/repo"},
            status_code=400,
        )
    owner = parts[3]
    repo_name = parts[4]
    full_name = f"{owner}/{repo_name}"

    if not _valid_release_repo(full_name) or url.rstrip("/") != "https://github.com/" + full_name:
        return JSONResponse({"ok": False, "message": "Неверная ссылка GitHub."}, status_code=400)

    def add():
        description = ""
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if manager.github and manager.token:
                repo = _safe_github_call(manager.github.get_repo, full_name)
                description = repo.description or ""
        except Exception:
            pass
        finally:
            _close_publication_manager(manager)
        repos = _upsert_repo({
            "name": repo_name, "full_name": full_name, "description": description,
            "url": url, "private": False, "manual": True,
            "added_at": datetime.datetime.now().isoformat(),
        })
        return JSONResponse({"ok": True, "repos": repos})

    return await run_in_threadpool(add)


@app.get("/repos/{name}/details")
async def get_repo_details(name: str) -> JSONResponse:
    """Возвращает детали репозитория для автозаполнения формы."""
    repos = _load_repos()
    for repo in repos:
        if repo.get("name") == name or repo.get("full_name") == name:
            # Дополняем данными из GitHub API, если возможно
            full_name = repo.get("full_name", "")
            description = repo.get("description", "")
            if full_name and "/" in full_name:
                try:
                    manager = GitHubManager(env_path=ENV_PATH)
                    if manager.github and manager.token:
                        gh_repo = _safe_github_call(manager.github.get_repo, full_name)
                        description = gh_repo.description or description
                except Exception:
                    pass
            return JSONResponse({
                "ok": True,
                "repo": {
                    "name": repo.get("name", ""),
                    "full_name": full_name,
                    "description": description,
                    "url": repo.get("url", ""),
                    "private": repo.get("private", False),
                }
            })
    return JSONResponse({"ok": False, "message": "Репозиторий не найден в библиотеке"}, status_code=404)


@app.get("/repos/branches")
async def list_publication_branches(name: str) -> JSONResponse:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) or name in {".", ".."}:
        return JSONResponse({"error": "Укажите корректное имя репозитория."}, status_code=400)

    def lookup():
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан."}, status_code=400)
            branches = manager.list_publication_branches(name)
            return JSONResponse({"branches": branches})
        except Exception:
            return JSONResponse({"error": "Не удалось получить ветки GitHub. Доступен ручной ввод."}, status_code=502)
        finally:
            _close_publication_manager(manager)

    return await run_in_threadpool(lookup)


@app.get("/repos/overview")
async def repository_overview(full_name: str) -> JSONResponse:
    if not _valid_release_repo(full_name):
        return JSONResponse({"error": "Укажите полное имя owner/repo."}, status_code=400)

    def lookup():
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан."}, status_code=400)
            return JSONResponse({"repo": manager.repository_overview(full_name)})
        except RepositorySettingsError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except GithubException as exc:
            status = exc.status if exc.status in (403, 404) else 502
            return JSONResponse({"error": "Не удалось получить обзор. Проверьте доступ к репозиторию."}, status_code=status)
        except Exception:
            return JSONResponse({"error": "Не удалось получить обзор репозитория."}, status_code=502)
        finally:
            _close_publication_manager(manager)

    return await run_in_threadpool(lookup)


def _validate_repository_settings(data, *, baseline=False):
    keys = {"description", "homepage", "topics", "default_branch"}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError
    for key, limit in (("description", 350), ("homepage", 2048), ("default_branch", 255)):
        value = data[key]
        if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError
        value.encode("utf-8")
    topics = data["topics"]
    if not isinstance(topics, list) or len(topics) > 20 or not all(
        isinstance(topic, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", topic) for topic in topics
    ) or len(set(topics)) != len(topics):
        raise ValueError
    if not baseline:
        homepage = data["homepage"]
        if homepage:
            url = urlsplit(homepage)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                    or url.password is not None or any(c.isspace() for c in homepage) or "\\" in homepage):
                raise ValueError
            _ = url.port
    return {**data, "topics": sorted(topics)}


@app.post("/repos/settings")
async def update_repository_settings(full_name: str, request: Request) -> JSONResponse:
    try:
        data = await request.json()
        if (not _valid_release_repo(full_name) or not isinstance(data, dict)
                or set(data) != {"repository_id", "expected", "desired", "confirm_default_branch"}
                or type(data["repository_id"]) is not int or not 0 < data["repository_id"] <= 9007199254740991
                or type(data["confirm_default_branch"]) is not bool):
            raise ValueError
        expected = _validate_repository_settings(data["expected"], baseline=True)
        desired = _validate_repository_settings(data["desired"])
        branch = desired["default_branch"]
        if branch != expected["default_branch"]:
            if (not data["confirm_default_branch"] or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,254}", branch)
                    or ".." in branch or "//" in branch or branch.endswith(("/", "."))
                    or any(part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))):
                raise ValueError
    except (ValueError, UnicodeError, TypeError):
        return JSONResponse({"error": "Некорректные настройки, ссылка, Topics или подтверждение ветки."}, status_code=400)

    def update():
        if not _release_create_lock.acquire(blocking=False):
            return JSONResponse({"error": "Другая операция GitHub ещё выполняется."}, status_code=409)
        tasks = publication_tasks
        reserved = False
        manager = None
        try:
            reserved = tasks.begin_settings()
            if not reserved:
                return JSONResponse({"error": "Дождитесь завершения публикации."}, status_code=409)
            errors, _ = scan_project(None, (desired["description"], desired["homepage"], *desired["topics"], branch))
            if errors:
                return JSONResponse({"error": "Настройки не прошли проверку содержимого."}, status_code=400)
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан."}, status_code=400)
            settings = manager.update_repository_settings(
                full_name, data["repository_id"], expected, desired, data["confirm_default_branch"])
            return JSONResponse({"ok": True, "settings": settings})
        except RepositorySettingsError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except GithubException as exc:
            status = exc.status if exc.status in (403, 404, 422) else 502
            return JSONResponse({"error": "Изменение не подтверждено; часть настроек могла сохраниться. Обновите обзор перед повтором."}, status_code=status)
        except Exception:
            return JSONResponse({"error": "Сохранение не подтверждено. Обновите обзор перед повтором."}, status_code=502)
        finally:
            try:
                _close_publication_manager(manager)
            finally:
                if reserved:
                    tasks.end_settings()
                _release_create_lock.release()

    return await run_in_threadpool(update)


@app.get("/repos/tags")
async def list_tags(full_name: str) -> JSONResponse:
    """Возвращает список тегов репозитория по полному имени (owner/repo)."""
    if not _valid_release_repo(full_name):
        return JSONResponse({"tags": [], "error": "Укажите полное имя репозитория (owner/repo)"}, status_code=400)

    def lookup():
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"tags": [], "error": "Токен не задан"}, status_code=400)
            ok, result = manager.get_tags(full_name)
            if not ok:
                return JSONResponse({"tags": [], "error": result}, status_code=502)
            return JSONResponse({"tags": result})
        except Exception:
            return JSONResponse({"tags": [], "error": "Не удалось получить теги."}, status_code=502)
        finally:
            _close_publication_manager(manager)

    return await run_in_threadpool(lookup)


@app.get("/repos/releases/{tag}")
async def get_release_info(tag: str, full_name: str) -> JSONResponse:
    """Возвращает информацию о релизе по тегу и полному имени репозитория."""
    if not _valid_release_repo(full_name) or not _valid_release_tag(tag):
        return JSONResponse({"error": "Некорректный репозиторий или тег."}, status_code=400)

    def lookup():
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан"}, status_code=400)
            ok, result = manager.get_release(full_name, tag)
            if not ok:
                return JSONResponse({"ok": False, "error": result}, status_code=502)
            return JSONResponse({"ok": True, "release": result})
        except Exception:
            return JSONResponse({"error": "Не удалось получить релиз."}, status_code=502)
        finally:
            _close_publication_manager(manager)

    return await run_in_threadpool(lookup)


@app.post("/repos/releases/{tag}/body")
async def update_release_body(tag: str, full_name: str, request: Request) -> JSONResponse:
    """Обновляет ChangeLog (описание) существующего релиза."""
    try:
        data = await request.json()
    except (ValueError, UnicodeError):
        data = None
    body = data.get("body") if isinstance(data, dict) else None
    if not _valid_release_repo(full_name) or not _valid_release_tag(tag) or not _valid_release_body(body):
        return JSONResponse({"error": "Некорректный репозиторий, тег или описание релиза."}, status_code=400)

    def update():
        if not _release_create_lock.acquire(blocking=False):
            return JSONResponse({"error": "Другая операция с релизом ещё выполняется."}, status_code=409)
        manager = None
        try:
            errors, _ = scan_project(None, (body,))
            if errors:
                return JSONResponse({"error": "ChangeLog не прошёл проверку содержимого."}, status_code=400)
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан."}, status_code=400)
            ok, message = manager.update_release_body(full_name, tag, body)
            return JSONResponse(
                {"ok": ok, "message": "ChangeLog сохранён." if ok else message},
                status_code=200 if ok else 502,
            )
        except Exception:
            return JSONResponse({"error": "Сохранение не подтверждено. Проверьте релиз."}, status_code=502)
        finally:
            try:
                _close_publication_manager(manager)
            finally:
                _release_create_lock.release()

    return await run_in_threadpool(update)


@app.post("/repos/releases/{tag}/assets")
async def upload_release_asset(tag: str, full_name: str, request: Request) -> JSONResponse:
    """Загружает файл (asset) на существующий релиз."""
    if not _valid_release_repo(full_name) or not _valid_release_tag(tag):
        return JSONResponse({"ok": False, "error": "Некорректный репозиторий или тег."}, status_code=400)
    try:
        async with request.form() as form:
            upload_file = form.get("file")
            asset_name = form.get("asset_name") or getattr(upload_file, "filename", None)
            if not hasattr(upload_file, "file") or not isinstance(asset_name, str) or not asset_name:
                return JSONResponse({"ok": False, "error": "Не указан файл для загрузки"}, status_code=400)

            def upload():
                import tempfile
                import shutil
                manager = None
                if not _release_create_lock.acquire(blocking=False):
                    return JSONResponse({"error": "Другая операция с релизом ещё выполняется."}, status_code=409)
                try:
                    manager = GitHubManager(env_path=ENV_PATH)
                    if not manager.github or not manager.token:
                        return JSONResponse({"ok": False, "error": "Токен не задан"}, status_code=400)
                    with tempfile.TemporaryDirectory() as directory:
                        tmp = Path(directory) / "asset"
                        with tmp.open("wb") as stream:
                            shutil.copyfileobj(upload_file.file, stream)
                        ok, _ = manager.upload_release_asset(full_name, tag, str(tmp), asset_name)
                    return JSONResponse({"ok": ok, "message": "Файл загружен." if ok else "Загрузка не подтверждена."}, status_code=200 if ok else 502)
                except Exception:
                    return JSONResponse({"ok": False, "error": "Загрузка не подтверждена."}, status_code=502)
                finally:
                    try:
                        _close_publication_manager(manager)
                    finally:
                        _release_create_lock.release()

            return await run_in_threadpool(upload)
    except Exception:
        return JSONResponse({"ok": False, "error": "Не удалось прочитать файл."}, status_code=400)


@app.delete("/repos/releases/{tag}/assets/{asset_id}")
async def delete_release_asset(tag: str, asset_id: int, full_name: str, name: str) -> JSONResponse:
    """Delete an explicitly confirmed asset, scoped to its exact repository and release."""
    if (not _valid_release_repo(full_name) or not _valid_release_tag(tag)
            or not 0 < asset_id <= 9007199254740991 or not name or len(name) > 255):
        return JSONResponse({"error": "Некорректный файл релиза."}, status_code=400)

    def remove():
        if not _release_create_lock.acquire(blocking=False):
            return JSONResponse({"error": "Другая операция с релизом ещё выполняется."}, status_code=409)
        manager = None
        try:
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан."}, status_code=400)
            ok, message = manager.delete_release_asset(full_name, tag, asset_id, name)
            return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 409)
        except Exception:
            return JSONResponse({"error": "Удаление не подтверждено. Обновите список файлов."}, status_code=502)
        finally:
            try:
                _close_publication_manager(manager)
            finally:
                _release_create_lock.release()
    return await run_in_threadpool(remove)


def _valid_release_repo(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", name)) and name.split("/")[1] not in {".", ".."}


def _valid_release_tag(tag: str) -> bool:
    return (len(tag) <= 100 and bool(TAG_NAME_RE.fullmatch(tag))
            and not tag.startswith((".", "-")) and not tag.endswith((".", ".lock")) and ".." not in tag)


def _valid_release_body(body: Any) -> bool:
    if not isinstance(body, str):
        return False
    try:
        return len(body.encode("utf-8")) <= 2 * 1024 * 1024
    except UnicodeError:
        return False


@app.post("/repos/releases/{tag}")
async def create_release(tag: str, full_name: str, request: Request) -> JSONResponse:
    """Создаёт релиз без явного повторного создания существующего тега."""
    try:
        data = await request.json()
    except (ValueError, UnicodeError):
        data = None
    if not isinstance(data, dict) or not _valid_release_repo(full_name):
        return JSONResponse({"error": "Укажите полное имя репозитория и корректные данные."}, status_code=400)
    body = data.get("body", "")
    reuse = data.get("use_existing_tag", False)
    if (data.get("tag_name", tag) != tag or not _valid_release_tag(tag)
            or not _valid_release_body(body) or type(reuse) is not bool):
        return JSONResponse({"error": "Некорректный тег или описание релиза."}, status_code=400)

    def create():
        if not _release_create_lock.acquire(blocking=False):
            return JSONResponse({"error": "Создание другого релиза ещё выполняется."}, status_code=409)
        manager = None
        try:
            errors, _ = scan_project(None, (body,))
            if errors:
                return JSONResponse({"error": "ChangeLog не прошёл проверку содержимого."}, status_code=400)
            manager = GitHubManager(env_path=ENV_PATH)
            if not manager.github or not manager.token:
                return JSONResponse({"error": "Токен не задан."}, status_code=400)
            manager.last_repo_full_name = full_name
            ok, msg = manager.create_release(tag, body, use_existing_tag=reuse)
            return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 502)
        except ReleaseConflictError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
        except Exception:
            return JSONResponse({"ok": False, "error": "Создание релиза не подтверждено. Проверьте GitHub перед повтором."}, status_code=502)
        finally:
            try:
                _close_publication_manager(manager)
            finally:
                _release_create_lock.release()

    return await run_in_threadpool(create)


@app.post("/readme/load")
async def readme_load(request: Request) -> JSONResponse:
    """Загружает существующий README.md из выбранной папки проекта."""
    try:
        data = await request.json()
    except (ValueError, UnicodeError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("folder_path", ""), str):
        return JSONResponse({"error": "Некорректная папка проекта."}, status_code=400)
    folder_path = data.get("folder_path", "").strip()
    if not folder_path:
        return JSONResponse({"content": None})
    def load():
        content = load_existing_readme(folder_path)
        return {"content": content, "metadata": extract_readme_metadata(content or "")}
    return JSONResponse(await run_in_threadpool(load))


@app.post("/git/pull-rebase")
async def git_pull_rebase() -> JSONResponse:
    """Старый вызов больше не изменяет исходный репозиторий."""
    return JSONResponse(
        {"error": "Объединение теперь выполняется через /publish во временной копии."},
        status_code=410,
    )


def _normalize_publish_data(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Ожидается объект с данными публикации.")
    data: dict[str, Any] = {}
    for key in ("project_name", "description", "tech_stack", "demo_link", "folder_path", "branch"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError("Название, путь, ветка и метаданные должны быть строками.")
        data[key] = (value or "").strip()
    data["branch"] = data["branch"] or "main"
    for key in ("update_if_exists", "private", "force_push"):
        value = raw.get(key, False)
        if not isinstance(value, bool):
            raise ValueError("Параметры публикации должны быть логическими значениями.")
        data[key] = value
    data["readme_content"] = raw.get("readme_content")
    data["expected_remote_oid"] = raw.get("expected_remote_oid")
    if "review" in raw:
        review = raw["review"]
        if (not isinstance(review, dict) or set(review) != {"stamp", "proof", "expires", "selected", "confirm_history"}
                or not all(isinstance(review[k], str) and re.fullmatch(r"[a-f0-9]{64}", review[k])
                           for k in ("stamp", "proof"))
                or type(review["expires"]) is not int
                or type(review["confirm_history"]) is not bool
                or not isinstance(review["selected"], list) or len(review["selected"]) > MAX_FILES
                or not all(isinstance(item, str) and re.fullmatch(r"[a-f0-9]{64}", item)
                           for item in review["selected"])
                or len(set(review["selected"])) != len(review["selected"])
                or data["force_push"]):
            raise ValueError("Некорректный выбор файлов. Повторите просмотр изменений.")
        data["review"] = review
    return data


def _review_proof(data, stamp, expires):
    base = {key: value for key, value in data.items() if key != "review"}
    encoded = json.dumps([base, stamp, expires], sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"), allow_nan=False).encode("ascii")
    return hmac.new(_REVIEW_KEY, encoded, hashlib.sha256).hexdigest()


def _review_valid(data):
    review = data.get("review")
    return review is None or (
        review["expires"] >= int(time.time()) and hmac.compare_digest(
            review["proof"], _review_proof(data, review["stamp"], review["expires"])))


def _publication_readme(data):
    if data["readme_content"] is not None:
        return data["readme_content"]
    return generate_readme_content(
        data["project_name"], data["description"], data["tech_stack"],
        data["demo_link"], data["private"],
    )


def _close_publication_manager(manager):
    if manager is not None:
        try:
            if manager.github is not None:
                manager.github.close()
        except Exception:
            log_info("Не удалось закрыть соединение GitHub.")


def _check_publish_data(data: dict[str, Any]) -> tuple[GitHubManager, dict[str, Any]]:
    manager = GitHubManager(env_path=ENV_PATH)
    try:
        result = manager.preflight(
            data["project_name"], data["folder_path"], data["branch"],
            description=data["description"], tech_stack=data["tech_stack"],
            demo_link=data["demo_link"], readme_content=data["readme_content"],
            update_if_exists=data["update_if_exists"], force_push=data["force_push"],
            expected_remote_oid=data["expected_remote_oid"],
        )
        return manager, result
    except BaseException:
        _close_publication_manager(manager)
        raise


async def _read_publish_request(request: Request):
    try:
        raw = await request.json()
        data = _normalize_publish_data(raw)
        if not _review_valid(data):
            raise ValueError("Просмотр изменений устарел или данные изменились. Повторите просмотр.")
        request_id = raw.get("request_id")
        if request_id is not None and (
            not isinstance(request_id, str) or re.fullmatch(r"[a-f0-9]{32}", request_id) is None
        ):
            raise ValueError("Некорректный идентификатор запроса.")
        return data, request_id, None
    except (ValueError, UnicodeError) as exc:
        # JSON parsing errors can contain fragments of untrusted input.
        message = str(exc) if type(exc) is ValueError else "Некорректный JSON запроса."
        return None, None, {"ok": False, "errors": [message], "warnings": []}


def _manual_preflight(data):
    # A browser timeout does not terminate a blocked filesystem syscall.
    # Keep the lock in the worker until cleanup, even after disconnection.
    if not _manual_preflight_lock.acquire(blocking=False):
        return {"ok": False, "errors": ["Предыдущая проверка ещё завершается. Повторите попытку позже."], "warnings": []}, 409
    manager = None
    try:
        manager, result = _check_publish_data(data)
        return result, 200
    except Exception:
        return {"ok": False, "errors": ["Не удалось выполнить локальную проверку публикации."], "warnings": []}, 200
    finally:
        try:
            _close_publication_manager(manager)
        finally:
            _manual_preflight_lock.release()


@app.post("/publish/preflight")
async def publish_preflight(request: Request) -> JSONResponse:
    """Выполняет только локальные проверки; не запускает публикацию."""
    data, _, error = await _read_publish_request(request)
    if error is not None:
        result, status = error, 400
    else:
        result, status = await run_in_threadpool(_manual_preflight, data)
    if status != 200:
        result = {**result, "error": result["errors"][0]}
    return JSONResponse(result, status_code=status)


@app.post("/publish/preview")
async def publish_preview(request: Request) -> JSONResponse:
    data, _, error = await _read_publish_request(request)
    if error is not None:
        return JSONResponse({**error, "error": " ".join(error["errors"])}, status_code=400)
    if data.get("review") is not None or data["force_push"]:
        return JSONResponse({"error": "Для просмотра начните новый выбор без принудительной отправки."}, status_code=400)

    def preview():
        if not _manual_preflight_lock.acquire(blocking=False):
            return JSONResponse({"error": "Предыдущая проверка ещё завершается."}, status_code=409)
        manager = None
        try:
            manager, result = _check_publish_data(data)
            if not result["ok"]:
                return JSONResponse({**result, "error": "Проверка проекта не пройдена."}, status_code=400)
            result = manager.preview_publication(
                data["project_name"], data["folder_path"], data["branch"],
                readme_content=_publication_readme(data), update_if_exists=data["update_if_exists"])
            expires = int(time.time()) + _REVIEW_TTL
            return JSONResponse({**result, "expires": expires,
                                 "proof": _review_proof(data, result["stamp"], expires)})
        except GitPushError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except Exception:
            return JSONResponse({"error": "Не удалось безопасно получить изменения проекта."}, status_code=502)
        finally:
            try:
                _close_publication_manager(manager)
            finally:
                _manual_preflight_lock.release()
    return await run_in_threadpool(preview)


@app.get("/publish/status")
async def publish_status() -> JSONResponse:
    return JSONResponse(publication_tasks.snapshot())


@app.post("/publish")
async def publish(request: Request) -> JSONResponse:
    data, request_id, error = await _read_publish_request(request)
    if error is not None:
        return JSONResponse({**error, "error": " ".join(error["errors"])}, status_code=400)

    tasks = publication_tasks
    job_id, cancel_event, snapshot = tasks.reserve(request_id)
    if job_id is None:
        return JSONResponse({**snapshot, "error":
            "Запрос уже обработан, отклонён или другая публикация ещё выполняется."}, status_code=409)

    def finish(state, message, **fields):
        return tasks.finish(job_id, state, message, **fields)

    # The slot belongs to this request even during the awaited local scan.
    manager = None

    def validate():
        with _publication_log_scope(job_id):
            return _check_publish_data(data)

    def close_manager():
        with _publication_log_scope(job_id):
            _close_publication_manager(manager)

    try:
        try:
            manager, result = await run_in_threadpool(validate)
        except Exception:
            result = {"ok": False, "errors": ["Не удалось выполнить локальную проверку публикации."], "warnings": []}
        if cancel_event.is_set():
            close_manager()
            return JSONResponse(finish("cancelled", "Публикация отменена до изменения GitHub."))
        if not result["ok"]:
            close_manager()
            snapshot = finish("failed", " ".join(result["errors"]))
            return JSONResponse({**result, **snapshot, "error": " ".join(result["errors"])}, status_code=400)

        def run():
            outcome = ("failed", "Работа публикации прервана.", {})
            with _publication_log_scope(job_id):
                try:
                    if not tasks.start(job_id):
                        outcome = ("cancelled", "Публикация отменена до изменения GitHub.", {})
                        return
                    readme_content = _publication_readme(data)
                    review_args = {"review": data["review"]} if "review" in data else {}
                    manager.create_and_push_repo(
                        data["project_name"], data["description"], data["folder_path"],
                        update_if_exists=data["update_if_exists"], private=data["private"],
                        branch=data["branch"], force_push=data["force_push"],
                        expected_remote_oid=data["expected_remote_oid"], readme_content=readme_content,
                        progress_callback=lambda percent, message: tasks.progress(job_id, percent, message),
                        cancel_event=cancel_event,
                        before_remote_mutation=lambda: tasks.begin_remote(job_id),
                        **review_args,
                    )
                    if manager.publication_cancelled is True:
                        outcome = ("cancelled", "Публикация отменена до изменения GitHub.", {})
                        return
                    url = manager.last_repo_url
                    if not isinstance(url, str) or re.fullmatch(
                        r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", url
                    ) is None:
                        outcome = ("failed", "Менеджер не подтвердил адрес опубликованного репозитория.", {})
                        return
                    # Save history before releasing the slot. A history failure
                    # does not negate a confirmed push and completed cleanup.
                    message = "Проект опубликован на GitHub."
                    try:
                        _upsert_repo({
                            "name": data["project_name"], "full_name": url.removeprefix("https://github.com/"),
                            "description": data["description"], "url": url,
                            "folder_path": data["folder_path"], "private": data["private"],
                            "updated_at": datetime.datetime.now().isoformat(),
                        })
                    except Exception:
                        message += " Не удалось сохранить историю."
                    outcome = ("succeeded", message, {"url": url})
                except PublicationCancelled:
                    outcome = ("cancelled", "Публикация отменена до изменения GitHub.", {})
                except GitPushConflictError as exc:
                    outcome = ("conflict", str(exc), {
                        "expected_remote_oid": exc.expected_remote_oid if is_git_oid(exc.expected_remote_oid) else None,
                    })
                except Exception as exc:
                    outcome = ("failed", str(exc) if isinstance(exc, GitPushError) else
                               "Публикация не завершена. Проверьте данные, доступ и состояние Git.", {})
                finally:
                    try:
                        _close_publication_manager(manager)
                    finally:
                        # Release the slot only after manager and temporary
                        # workspace cleanup, including exceptional exits.
                        state, message, fields = outcome
                        finish(state, message, **fields)

        threading.Thread(target=run, daemon=True).start()
    except BaseException as exc:
        close_manager()
        failure = finish("failed", "Не удалось запустить публикацию.")
        if not isinstance(exc, Exception):
            raise
        return JSONResponse({**failure, "error": "Не удалось запустить публикацию."}, status_code=500)
    return JSONResponse(snapshot)


async def _read_job_identifier(request, key):
    try:
        raw = await request.json()
        value = raw.get(key) if isinstance(raw, dict) else None
    except (ValueError, UnicodeError):
        return None
    return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) else None


@app.post("/publish/resolve")
async def publish_resolve(request: Request) -> JSONResponse:
    request_id = await _read_job_identifier(request, "request_id")
    if request_id is None:
        return JSONResponse({"ok": False, "error": "Укажите идентификатор запроса."}, status_code=400)
    return JSONResponse(publication_tasks.resolve(request_id))


@app.post("/publish/cancel")
async def publish_cancel(request: Request) -> JSONResponse:
    job_id = await _read_job_identifier(request, "id")
    if job_id is None:
        return JSONResponse({"ok": False, "error": "Укажите идентификатор задачи."}, status_code=400)
    accepted, snapshot = publication_tasks.cancel(job_id)
    return JSONResponse({**snapshot, "ok": accepted, **(
        {} if accepted else {"error": "Задача уже завершена, изменилась или отмена недоступна."}
    )}, status_code=200 if accepted else 409)


@app.websocket("/ws/logs")
async def ws_logs(websocket: WebSocket) -> None:
    """WebSocket-канал для стриминга логов в правую панель UI."""
    protocols = websocket.scope.get("subprotocols", [])
    if (
        not _trusted_local_request(websocket, require_origin=True)
        or len(protocols) != 2 or protocols[0] != WS_PROTOCOL
        or not _valid_session(protocols[1])
    ):
        await websocket.close(code=1008)
        return
    await websocket.accept(subprotocol=WS_PROTOCOL)
    try:
        async with _ws_lock:
            ws_clients.add(websocket)
            # Establish the authoritative job before replaying tagged logs.
            await websocket.send_text(json.dumps(publication_tasks.snapshot()))
            with _log_buffer_lock:
                buffered = list(log_buffer)
            for frame in buffered:
                await websocket.send_text(json.dumps(frame))
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        ws_clients.discard(websocket)


def parse_cli_args():
    """Парсит аргументы командной строки для автоматизации."""
    import argparse
    parser = argparse.ArgumentParser(description="PortfolioForge — публикация проектов на GitHub")
    parser.add_argument("--folder", type=str, help="Путь к папке проекта")
    parser.add_argument("--project-name", type=str, help="Название проекта")
    parser.add_argument("--description", type=str, default="", help="Описание проекта")
    parser.add_argument("--tech-stack", type=str, default="", help="Стек технологий (через запятую)")
    parser.add_argument("--demo-link", type=str, default="", help="Ссылка на демо")
    parser.add_argument("--private", action="store_true", help="Приватный репозиторий")
    parser.add_argument("--update-if-exists", action="store_true", help="Обновить существующий репозиторий")
    parser.add_argument("--token", type=str, help="GitHub Personal Access Token (только на этот запуск)")
    parser.add_argument("--no-gui", action="store_true", help="Запуск без GUI (headless режим)")
    parser.add_argument("--host", choices=("127.0.0.1", "localhost"), default=HOST, help="Локальный хост")
    parser.add_argument("--port", type=int, default=PORT, help="Локальный порт (0 — выбрать свободный)")
    return parser.parse_args()


async def publish_headless(args) -> int:
    """Публикация в headless режиме без GUI."""
    if not args.folder or not args.project_name:
        log_info("Ошибка: --folder и --project-name обязательны для headless режима")
        return 1

    folder_path = Path(args.folder).resolve()
    if not folder_path.exists():
        log_info(f"Папка не найдена: {folder_path}")
        return 1

    # Проверяем токен
    manager = GitHubManager(env_path=ENV_PATH, token=args.token)
    if not manager.token:
        log_info("GITHUB_TOKEN не задан. Укажите --token или сохраните через GUI")
        return 1

    readme_content = None
    if args.description or args.tech_stack or args.demo_link:
        readme_content = generate_readme_content(
            args.project_name, args.description, args.tech_stack, args.demo_link, args.private
        )

    # Публикуем
    def progress_cb(percent: int, message: str) -> None:
        log_info(f"[{percent}%] {message}")

    try:
        manager.create_and_push_repo(
            args.project_name,
            args.description,
            str(folder_path),
            update_if_exists=args.update_if_exists,
            private=args.private,
            progress_callback=progress_cb,
            readme_content=readme_content,
        )
        log_info(f"Опубликовано: {manager.last_repo_url}")
        return 0
    except GitPushConflictError as exc:
        log_info(f"Конфликт пуша: {exc}")
        return 2
    except Exception as exc:
        log_info(f"Ошибка: {exc}")
        return 1


def _authorize_desktop_window(window, origin: str) -> None:
    """Передаём секрет только основной странице доверенного окна."""
    # run_js не передаёт этот код доступному странице eval. Проверка origin
    # выполняется внутри самого скрипта, в том документе, где он сработает.
    window.run_js(
        f"if (this.top === this && this.location.origin === {json.dumps(origin)} "
        "&& this.location.pathname === '/' && typeof this.portfolioForgeStart === 'function') {"
        f"this.portfolioForgeStart({json.dumps(SESSION_SECRET)});"
        "}"
    )


def main() -> None:
    """Запускает uvicorn в фоновом потоке и открывает окно pywebview."""
    import sys
    args = parse_cli_args()

    # Обновляем хост/порт из CLI
    global HOST, PORT, desktop_window
    HOST = "127.0.0.1"  # localhost тоже привязываем к числовому loopback, без DNS
    PORT = args.port

    if args.no_gui:
        # Headless режим
        import asyncio
        exit_code = asyncio.run(publish_headless(args))
        sys.exit(exit_code)

    # Резервируем порт до навигации, чтобы не внедрить секрет в чужой
    # HTTP-сервер, который уже слушает этот адрес.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((HOST, PORT))
        listener.listen()
        PORT = listener.getsockname()[1]
        config = uvicorn.Config(
            app, host=HOST, port=PORT, log_level="warning", access_log=False, proxy_headers=False,
        )
        server = uvicorn.Server(config)
        threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True).start()

        origin = f"http://{_local_authority()}"
        window = webview.create_window(
            APP_TITLE,
            url=f"{origin}/",
            width=1250,
            height=850,
            min_size=(1000, 700),
            resizable=True,
        )
        desktop_window = window
        try:
            window.events.loaded += lambda: _authorize_desktop_window(window, origin)
            webview.start(debug=False, private_mode=True)
        finally:
            desktop_window = None


if __name__ == "__main__":
    main()
