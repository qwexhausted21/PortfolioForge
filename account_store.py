"""Private per-user desktop account state. No GitHub network or renderer access."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

MAX_STORE = 256 * 1024
LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{8,512}")


class AccountError(ValueError):
    """Fixed diagnostic only; never includes credential content or raw JSON."""


def _plain(info, directory=False):
    return ((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def private_directory(path: Path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not _plain(info, True):
        raise AccountError("Небезопасный каталог настроек.")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise AccountError("Каталог настроек должен быть доступен только владельцу.")
    return path


def private_read(path: Path, limit=MAX_STORE):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not _plain(info) or info.st_size > limit or info.st_nlink != 1:
        raise AccountError("Небезопасный или слишком большой файл настроек.")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise AccountError("Файл настроек должен быть доступен только владельцу.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        actual = os.fstat(stream.fileno())
        if (not _plain(actual) or actual.st_nlink != 1 or
                (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino) or
                (os.name == "posix" and (actual.st_uid != os.geteuid() or actual.st_mode & 0o077))):
            raise AccountError("Файл настроек изменился.")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise AccountError("Файл настроек слишком большой.")
    return raw


def private_write(path: Path, raw: bytes, limit=MAX_STORE):
    if len(raw) > limit:
        raise AccountError("Файл настроек слишком большой.")
    private_directory(path.parent)
    private_read(path, limit)  # fail closed for links/foreign files
    fd, temp = tempfile.mkstemp(prefix=".pf-state-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def _dpapi(raw: bytes, decrypt=False):
    """Windows current-user DPAPI; no plaintext credential file on Windows."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    func.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    func.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
            raise AccountError("Не удалось открыть защищённое хранилище Windows.")
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        if target.pbData:
            kernel.LocalFree(ctypes.cast(target.pbData, ctypes.c_void_p))


def _encode(data):
    raw = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    return b"PFAC1W\n" + _dpapi(raw) if sys.platform == "win32" else b"PFAC1P\n" + raw


def _decode(raw):
    try:
        if sys.platform == "win32":
            if not raw.startswith(b"PFAC1W\n"):
                raise ValueError
            raw = _dpapi(raw[7:], True)
        else:
            if not raw.startswith(b"PFAC1P\n"):
                raise ValueError
            raw = raw[7:]
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {"active", "accounts"}
                or not isinstance(data["accounts"], list) or len(data["accounts"]) > 32):
            raise ValueError
        ids = set()
        for row in data["accounts"]:
            if (not isinstance(row, dict) or set(row) != {"id", "login", "token"}
                    or type(row["id"]) is not int or not 0 < row["id"] <= 9007199254740991
                    or row["id"] in ids or not isinstance(row["login"], str) or not LOGIN.fullmatch(row["login"])
                    or not isinstance(row["token"], str) or not CREDENTIAL.fullmatch(row["token"])):
                raise ValueError
            ids.add(row["id"])
        active = data["active"]
        if active is not None and (type(active) is not int or active not in ids):
            raise ValueError
        return data
    except (ValueError, TypeError, UnicodeError):
        raise AccountError("Не удалось прочитать хранилище аккаунтов.") from None


class AccountStore:
    """One desktop process pins its selected account; other processes cannot silently switch it."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.file = self.directory / "accounts.json"
        self._lock = threading.RLock()
        self._loaded = False
        self._state = None
        self._digest = None

    def _ensure(self):
        if not self._loaded:
            if os.path.lexists(self.directory):
                private_directory(self.directory)
                raw = private_read(self.file)
            else:
                raw = None
            self._state = _decode(raw) if raw is not None else None
            self._digest = hashlib.sha256(raw).digest() if raw is not None else None
            self._loaded = True

    def state(self):
        with self._lock:
            self._ensure()
            return copy.deepcopy(self._state)

    def assert_current(self):
        """Refuse stale credentials if another application instance changed the store."""
        with self._lock:
            self._ensure()
            if os.path.lexists(self.directory):
                private_directory(self.directory)
                raw = private_read(self.file)
            else:
                raw = None
            if (hashlib.sha256(raw).digest() if raw is not None else None) != self._digest:
                raise AccountError("Аккаунты изменились в другом окне. Перезапустите приложение.")

    def active(self):
        state = self.state()
        if state is None:
            return None
        return next((row for row in state["accounts"] if row["id"] == state["active"]), None)

    @contextmanager
    def _file_lock(self):
        private_directory(self.directory)
        path = self.directory / "accounts.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            info = os.fstat(fd)
            if not _plain(info) or info.st_nlink != 1 or (os.name == "posix" and
                    (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
                raise AccountError("Небезопасный файл блокировки аккаунтов.")
            if os.name == "posix":
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt
                if info.st_size == 0:
                    os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            yield
        except OSError:
            raise AccountError("Хранилище занято. Закройте другое окно и повторите.") from None
        finally:
            os.close(fd)

    def save(self, data, *, legacy_id=None, legacy_files=()):
        with self._lock, self._file_lock():
            self._ensure()
            raw = private_read(self.file)
            digest = hashlib.sha256(raw).digest() if raw is not None else None
            if digest != self._digest:
                raise AccountError("Аккаунты изменились в другом окне. Перезапустите приложение.")
            # Validate precisely what will be persisted, not renderer-supplied metadata.
            encoded = _encode(data)
            checked = _decode(encoded)
            if legacy_id is not None and self._state is None:
                directory = self.account_directory(legacy_id)
                for source in legacy_files:
                    if source.exists() and not os.path.lexists(directory / source.name):
                        info = source.lstat()
                        if (not _plain(info) or info.st_nlink != 1 or info.st_size > 8 * 1024 * 1024 or
                                (os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022))):
                            raise AccountError("Не удалось безопасно перенести данные прежнего аккаунта.")
                        fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
                                     getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
                        with os.fdopen(fd,"rb") as stream:
                            current = os.fstat(stream.fileno())
                            if (not _plain(current) or (current.st_dev,current.st_ino)!=(info.st_dev,info.st_ino) or
                                    current.st_nlink != 1):
                                raise AccountError("Не удалось безопасно перенести данные прежнего аккаунта.")
                            body = stream.read(8 * 1024 * 1024 + 1)
                        private_write(directory / source.name, body, 8 * 1024 * 1024)
            private_write(self.file, encoded)
            self._state = checked
            self._digest = hashlib.sha256(encoded).digest()

    def account_directory(self, account_id):
        private_directory(self.directory)
        root = private_directory(self.directory / "profiles")
        if account_id is not None and (type(account_id) is not int or not 0 < account_id <= 9007199254740991):
            raise AccountError("Некорректный аккаунт.")
        return private_directory(root / (str(account_id) if account_id is not None else "unconnected"))

    def data_path(self, legacy_path: Path):
        state = self.state()
        if state is None:
            return legacy_path
        return self.account_directory(state["active"]) / legacy_path.name

    def preferences(self):
        if not os.path.lexists(self.directory):
            return {}
        private_directory(self.directory)
        raw = private_read(self.directory / "preferences.json")
        if raw is None:
            return {}
        try:
            value = json.loads(raw)
            if not isinstance(value, dict) or set(value) != {"theme", "language"} or value["theme"] not in ("light", "dark") or value["language"] not in ("ru", "en"):
                raise ValueError
            return value
        except (ValueError, TypeError):
            raise AccountError("Не удалось прочитать настройки оформления.") from None

    def save_preferences(self, value):
        if not isinstance(value, dict) or set(value) != {"theme","language"} or value["theme"] not in ("light","dark") or value["language"] not in ("ru","en"):
            raise AccountError("Некорректные настройки оформления.")
        with self._lock:
            private_directory(self.directory)
            private_write(self.directory / "preferences.json", json.dumps(value, separators=(",", ":")).encode("ascii"))
