"""Local, bounded publication-content checks. Findings never contain matched values."""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterable


MIB = 1024 * 1024
WARN_FILE_BYTES = 50 * MIB
MAX_FILE_BYTES = 100 * MIB
MAX_SCAN_BYTES = 512 * MIB
MAX_FILES = 20_000
MAX_OBJECTS = 50_000
MAX_LIST_BYTES = 16 * MIB
MAX_METADATA_BYTES = 2 * MIB
MAX_BATCH_BYTES = 8 * MIB
MAX_FINDINGS = 30
CHUNK = 256 * 1024
OVERLAP = 4096
GIT_TIMEOUT = 30
SCAN_TIMEOUT = 45

# Cheap necessary conditions, not substitute signatures. Every alternative
# in the regexes below has at least one of these literal fragments.
_SIGNATURE_MARKERS = (
    b"-----BEGIN ", b"ghp_", b"gho_", b"ghu_", b"ghs_", b"ghr_",
    b"github_pat_", b"AKIA", b"ASIA", b"AIza", b"xox", b"sk-", b"eyJ",
    b"http://", b"https://",
)
_ASSIGNMENT_MARKERS = (b"key", b"token", b"password", b"passwd", b"secret")

_SIGNATURES = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]{0,32} )?PRIVATE KEY-----"
    rb"|(?:gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_[A-Za-z0-9_]{20,255})"
    rb"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    rb"|AIza[A-Za-z0-9_-]{35}"
    rb"|xox[baprs]-[A-Za-z0-9-]{12,200}"
    rb"|sk-(?:proj-)?[A-Za-z0-9_-]{20,200}"
    rb"|eyJ[A-Za-z0-9_-]{8,200}\.eyJ[A-Za-z0-9_-]{8,200}\.[A-Za-z0-9_-]{12,200}"
    rb"|https?://[^/\s:@]{1,128}:[^/\s@]{8,256}@"
)
_KEY = (
    rb"(?:[A-Za-z0-9_]{0,40}[_-])?"
    rb"(?:api[_-]?key|access[_-]?token|auth[_-]?token|token|password|passwd|secret|client[_-]?secret|private[_-]?key)"
)
_QUOTED_ASSIGNMENT = re.compile(
    rb"""(?im)(?<![A-Za-z0-9_])""" + _KEY
    + rb"""["']?[ \t]{0,32}[:=][ \t]{0,32}(["'])([^"'\r\n]{8,256})\1"""
)
_PLAIN_ASSIGNMENT = re.compile(
    rb"(?im)^[ \t]*(?:export[ \t]+)?" + _KEY
    + rb"[ \t]{0,32}[:=][ \t]{0,32}([A-Za-z0-9_./+!@%~$-]{8,256})[ \t]*(?:#|$)"
)
_PLACEHOLDER = re.compile(
    rb"(?i)^(?:\$\{?|\{\{|<|os\.(?:getenv|environ)|process\.env|env[.\[]|getenv\(|"
    rb"example(?:[_-]|$)|sample(?:[_-]|$)|dummy(?:[_-]|$)|placeholder(?:[_-]|$)|"
    rb"your[_-]|replace[_-]|changeme$|change[_-]me$|not[_-]a[_-]secret$|"
    rb"undefined$|null$|none$|password$|self\.|manager\.|settings\.|config\.|args\.|"
    rb"x{8,}$|\*{8,}$)"
)
_OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_LONG_NAME = re.compile(rb"[A-Za-z0-9_-]{24,}")
_ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template", ".env.dist"}
_SENSITIVE_NAMES = {
    ".envrc", ".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc",
    "credentials", "credentials.json", "secrets", "secrets.json", "secrets.yaml", "secrets.yml",
    ".aws", ".ssh", ".docker",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "service-account.json",
}
_SENSITIVE_SUFFIXES = {".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".secret"}
_ARTIFACT_DIRS = {
    "build", "dist", "node_modules", "__pycache__", "venv", ".venv", "$py.cache",
    "target", ".next", ".cache", ".pytest_cache", ".mypy_cache", "coverage", "out",
}
_AUTO_DIRS = {"venv", ".venv", "__pycache__", "$py.cache"}
_AUTO_SUFFIXES = {".pyc", ".pyo", ".pyd"}
_ARTIFACT_SUFFIXES = _AUTO_SUFFIXES | {
    ".log", ".exe", ".dll", ".so", ".dylib", ".class", ".o", ".obj", ".jar",
}
_OPAQUE_SUFFIXES = {".zip", ".gz", ".bz2", ".xz", ".7z", ".rar", ".tar", ".sqlite", ".sqlite3", ".db"}


class ScanFailure(Exception):
    """A check could not be completed. Raw exception details stay private."""


class ScanTimeout(ScanFailure):
    """The cumulative scan budget expired; never treat it as a clean scan."""


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._seen: set[tuple[bool, str]] = set()
        self._omitted = {True: 0, False: 0}
        self.remaining = MAX_SCAN_BYTES
        self.deadline = time.monotonic() + SCAN_TIMEOUT

    def time_left(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ScanTimeout
        return remaining

    def add(self, critical: bool, message: str) -> None:
        key = (critical, message)
        if key in self._seen:
            return
        self._seen.add(key)
        target = self.errors if critical else self.warnings
        if len(target) < MAX_FINDINGS:
            target.append(message)
        else:
            self._omitted[critical] += 1

    def consume(self, size: int) -> None:
        self.time_left()
        self.remaining -= size
        if self.remaining < 0:
            raise ScanFailure

    def result(self) -> tuple[list[str], list[str]]:
        return (
            self.errors + ([f"Дополнительные ошибки: {self._omitted[True]}."] if self._omitted[True] else []),
            self.warnings + ([f"Дополнительные предупреждения: {self._omitted[False]}."] if self._omitted[False] else []),
        )


def _secret_matches(data: bytes):
    # ASCII credentials in UTF-16/32 text are also visible after removing NULs.
    # This is deliberately heuristic; opaque compressed contents are not decoded.
    candidates = (data, data.replace(b"\0", b"")) if b"\0" in data else (data,)
    for candidate in candidates:
        if any(marker in candidate for marker in _SIGNATURE_MARKERS):
            for match in _SIGNATURES.finditer(candidate):
                yield "сигнатура токена, учётных данных или закрытого ключа", match.group()
        lower = candidate.lower()
        if any(marker in lower for marker in _ASSIGNMENT_MARKERS):
            for match in _QUOTED_ASSIGNMENT.finditer(candidate):
                value = match.group(2).strip()
                if value and not _PLACEHOLDER.match(value):
                    yield "подозрительное присваивание секрета", value
            for match in _PLAIN_ASSIGNMENT.finditer(candidate):
                if not _PLACEHOLDER.match(match.group(1)):
                    yield "подозрительное присваивание секрета", match.group(1)


def _secret_kind(data: bytes) -> str | None:
    return next((kind for kind, _ in _secret_matches(data)), None)


def _stream_secret(stream: BinaryIO, report: Report, path: bytes = b"") -> tuple[str | None, bool]:
    tail = b""
    found = None
    hide_path = False
    while True:
        report.time_left()
        chunk = stream.read(CHUNK)
        report.time_left()
        if not chunk:
            return found, hide_path
        report.consume(len(chunk))
        if found is None or (path and not hide_path):
            for kind, value in _secret_matches(tail + chunk):
                report.time_left()
                found = found or kind
                if path and value in path:
                    hide_path = True
                if not path or hide_path:
                    break
        tail = (tail + chunk)[-OVERLAP:]


def _redacted_label(relative: Path) -> str:
    return "файл #" + hashlib.sha256(os.fsencode(relative.as_posix())).hexdigest()[:12]


def _safe_label(relative: Path) -> str:
    raw = os.fsencode(relative.as_posix())
    if (len(raw) > 160 or any(b < 32 or b == 127 for b in raw)
            or any(unicodedata.category(c).startswith("C") for c in relative.as_posix())
            or _secret_kind(raw) or _LONG_NAME.search(raw)):
        return _redacted_label(relative)
    return relative.as_posix()


def _sensitive(parts: Iterable[str]) -> bool:
    names = [name.casefold() for name in parts]
    name = names[-1]
    return (
        any(n == ".env" or (n.startswith(".env.") and n not in _ENV_EXAMPLES) for n in names)
        or name in _SENSITIVE_NAMES
        or Path(name).suffix in _SENSITIVE_SUFFIXES
        or name.startswith(("credentials.", "service-account-", "secrets."))
        or any(n in {"secrets", ".aws", ".ssh", ".docker"} for n in names[:-1])
        or names[-2:] == [".docker", "config.json"]
        or names[-2:] == [".aws", "credentials"]
    )


def _size_finding(report: Report, size: int, label: str) -> bool:
    if size > MAX_FILE_BYTES:
        report.add(True, f"{label}: файл превышает 100 МиБ. Исключите его из публикации или используйте Git LFS.")
        return False
    if size >= WARN_FILE_BYTES:
        report.add(False, f"{label}: крупный файл (от 50 МиБ). Рекомендуется исключить его или использовать Git LFS.")
    return True


def _git(root: Path, args: list[str], *, data: bytes | None = None,
         allowed: tuple[int, ...] = (0,), limit: int = MAX_LIST_BYTES,
         report: Report, isolated_config: bool = False) -> subprocess.CompletedProcess:
    report.time_left()
    executable = shutil.which("git")
    if executable is None or not Path(executable).is_absolute():
        raise ScanFailure
    # Do not inherit credentials, alternate repositories, or command-injection config.
    safe_keys = {
        "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMROOT", "WINDIR",
        "TEMP", "TMP", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS",
        "APPDATA", "LOCALAPPDATA", "LANG", "LANGUAGE",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in safe_keys or k.upper().startswith("LC_")}
    # Grafts alter commit ancestry even with --no-replace-objects. Scan the
    # actual parent links stored in commit objects, not local history overrides.
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.devnull)
    if isolated_config:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull,
                   GIT_CONFIG_GLOBAL=os.devnull)
    try:
        # Spool to a disposable file rather than allowing a malformed or huge
        # Git result to allocate unbounded RAM. Read only after checking size.
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                [str(Path(executable).resolve()), "--no-replace-objects", "-c", "core.fsmonitor=false",
                 "-c", "core.untrackedCache=false", *args],
                cwd=root, input=data, stdout=output, stderr=subprocess.DEVNULL,
                env=env, timeout=min(GIT_TIMEOUT, report.time_left()),
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            if result.returncode not in allowed or output.tell() > limit:
                raise ScanFailure
            report.time_left()
            output.seek(0)
            return subprocess.CompletedProcess(result.args, result.returncode, output.read(), b"")
    except subprocess.TimeoutExpired:
        report.time_left()
        raise ScanFailure from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ScanFailure from None


def _relative(raw: bytes) -> Path:
    if not raw:
        raise ScanFailure
    path = Path(os.fsdecode(raw))
    if path.anchor or not path.parts or ".." in path.parts or any(p.casefold() == ".git" for p in path.parts):
        raise ScanFailure
    return path


def _path_list(output: bytes) -> set[Path]:
    if output and not output.endswith(b"\0"):
        raise ScanFailure
    return {_relative(raw) for raw in output.split(b"\0") if raw}


def _candidates(source: Path, is_repo: bool, report: Report, *, isolated_config=False) -> tuple[set[Path], set[Path]]:
    if is_repo:
        tracked = _path_list(_git(source, ["ls-files", "-z", "--cached"], report=report, isolated_config=isolated_config).stdout)
        untracked = _path_list(_git(source, ["ls-files", "-z", "--others", "--exclude-standard"], report=report, isolated_config=isolated_config).stdout)
        return tracked, untracked
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(source):
        raise ScanFailure
    # A disposable index is used solely for Git's real ignore semantics.
    # No git init, index or lock file is created in the user's directory.
    with tempfile.TemporaryDirectory(prefix="portfolioforge-scan-", dir=temp_root) as directory:
        repo = Path(directory)
        _git(repo, ["init", "--bare", "--template="], report=report, isolated_config=isolated_config)
        prefix = [f"--git-dir={repo}", f"--work-tree={source}"]
        output = _git(source, [*prefix, "ls-files", "-z", "--others", "--exclude-standard"], report=report, isolated_config=isolated_config).stdout
        return set(), _path_list(output)


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_reparse_tag", 0))


@contextmanager
def open_project_entry(source: Path, relative: Path):
    """Open regular data without following file or directory links (dirfd on POSIX)."""
    if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(source, dir_flags)
        try:
            for name in relative.parts[:-1]:
                next_fd = os.open(name, dir_flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            name = relative.name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                yield info, io.BytesIO(os.fsencode(os.readlink(name, dir_fd=fd))), True
            elif stat.S_ISREG(info.st_mode) and not _reparse(info):
                file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(file_fd, "rb") as stream:
                    actual = os.fstat(stream.fileno())
                    if not stat.S_ISREG(actual.st_mode) or (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                        raise ScanFailure
                    yield actual, stream, False
            else:
                raise ScanFailure
        finally:
            os.close(fd)
        return
    # Windows: reject reparse points and links in every parent, and compare the
    # opened handle's identity to the checked file. The snapshot gate rechecks data.
    current = source
    for name in relative.parts[:-1]:
        current = current / name
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or _reparse(info):
            raise ScanFailure
    path = source / relative
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        yield info, io.BytesIO(os.fsencode(os.readlink(path))), True
    elif stat.S_ISREG(info.st_mode) and not _reparse(info):
        with path.open("rb") as stream:
            actual = os.fstat(stream.fileno())
            if not stat.S_ISREG(actual.st_mode) or (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                raise ScanFailure
            yield actual, stream, False
    else:
        raise ScanFailure


def _scan_entry(source: Path, relative: Path, tracked: bool, is_repo: bool, report: Report) -> None:
    report.time_left()
    names = [part.casefold() for part in relative.parts]
    label = _safe_label(relative)
    if ".env" in names and not tracked:
        report.add(False, f"{label}: .env исключается приложением; добавьте правило в .gitignore.")
        return
    if not is_repo:
        for i, name in enumerate(names[:-1]):
            if name in _AUTO_DIRS:
                report.add(False, f"{_safe_label(Path(*relative.parts[:i+1]))}: служебный каталог исключается приложением; добавьте правило в .gitignore.")
                return
        if Path(names[-1]).suffix in _AUTO_SUFFIXES or names[-1] in {".ds_store", "thumbs.db"}:
            report.add(False, f"{label}: служебный файл исключается приложением; добавьте правило в .gitignore.")
            return
    try:
        with open_project_entry(source, relative) as (info, stream, link):
            if _sensitive(relative.parts):
                report.add(True, f"{label}: потенциально конфиденциальный файл. Удалите из публикации; для отслеживаемого файла одного .gitignore недостаточно.")
                return
            if _secret_kind(os.fsencode(relative.as_posix())):
                report.add(True, f"{label}: возможный секрет в имени файла. Переименуйте файл и проверьте историю Git.")
                return
            if info.st_size > MAX_FILE_BYTES:
                _size_finding(report, info.st_size, label)
                return
            kind, hide_path = _stream_secret(stream, report, os.fsencode(relative.as_posix()))
            if hide_path:
                label = _redacted_label(relative)
            _size_finding(report, info.st_size, label)
            if any(name in _ARTIFACT_DIRS for name in names[:-1]) or Path(names[-1]).suffix in _ARTIFACT_SUFFIXES:
                report.add(False, f"{label}: артефакт сборки или служебный файл. Рекомендуется исключить через .gitignore.")
            if Path(names[-1]).suffix in _OPAQUE_SUFFIXES:
                report.add(False, f"{label}: архив или база данных; внутреннее содержимое не распаковывается. Проверьте вручную.")
            if link:
                report.add(False, f"{label}: символическая ссылка; проверяется только её текст, целевой файл не читается.")
            if kind:
                report.add(True, f"{label}: {kind}. Удалите секрет, используйте переменную окружения и при необходимости замените ключ.")
    except FileNotFoundError:
        if not tracked:
            report.add(True, "Файл изменился во время проверки. Повторите проверку проекта.")
        # A tracked deletion is still checked in HEAD history below.
    except ScanTimeout:
        raise
    except (OSError, ValueError, ScanFailure):
        report.add(True, f"{_redacted_label(relative)}: файл нельзя безопасно проверить. Проверьте права, тип файла и размер проекта.")


def _scan_metadata(values: Iterable[object], report: Report) -> None:
    for value in values:
        report.time_left()
        if not isinstance(value, str):
            continue
        data = value.encode("utf-8", errors="surrogatepass")
        if len(data) > MAX_METADATA_BYTES:
            report.add(True, "Метаданные или README слишком велики для проверки. Уменьшите объём.")
            continue
        if _stream_secret(io.BytesIO(data), report)[0]:
            report.add(True, "Метаданные или README содержат возможный секрет. Удалите значение перед публикацией.")


def _tree_names(data: bytes, hash_size: int, report: Report, oid: bytes) -> None:
    pos = 0
    while pos < len(data):
        report.time_left()
        end = data.find(b"\0", pos)
        if end < 0 or end + 1 + hash_size > len(data):
            raise ScanFailure
        mode, sep, name = data[pos:end].partition(b" ")
        if not sep or not name or not mode.isdigit():
            raise ScanFailure
        if _sensitive([os.fsdecode(name)]) or _secret_kind(name):
            report.add(True, f"История Git (дерево {oid[:12].decode('ascii')}): потенциально конфиденциальное имя. Проверьте историю; одного .gitignore недостаточно.")
        pos = end + 1 + hash_size


def _batch_objects(root: Path, items: list[tuple[bytes, bytes, int]], report: Report, *, isolated_config=False) -> None:
    if not items:
        return
    payload = b"".join(oid + b"\n" for oid, _, _ in items)
    bound = sum(size + 128 for _, _, size in items)
    raw = _git(root, ["cat-file", "--batch"], data=payload, limit=bound, report=report,
               isolated_config=isolated_config).stdout
    pos = 0
    for oid, kind, size in items:
        report.time_left()
        end = raw.find(b"\n", pos)
        if end < 0 or raw[pos:end] != b" ".join((oid, kind, str(size).encode("ascii"))):
            raise ScanFailure
        start = end + 1
        stop = start + size
        if stop >= len(raw) or raw[stop:stop+1] != b"\n":
            raise ScanFailure
        content = raw[start:stop]
        if kind == b"tree":
            report.consume(size)
            _tree_names(content, len(oid) // 2, report, oid)
        elif _stream_secret(io.BytesIO(content), report)[0]:
            report.add(True, f"История Git (объект {oid[:12].decode('ascii')}): возможный секрет. Удалите его из публикуемой истории и замените ключ при необходимости.")
        pos = stop + 1
    if pos != len(raw):
        raise ScanFailure


def _revision(root: Path, revision: str, report: Report, *, isolated_config=False) -> None:
    if revision != "HEAD" and not _OID.fullmatch(revision.encode("ascii")):
        raise ScanFailure
    shallow = _git(root, ["rev-parse", "--is-shallow-repository"], report=report,
                   isolated_config=isolated_config).stdout.strip()
    if shallow != b"false":
        raise ScanFailure
    args = ["rev-list", "--objects", "--no-object-names", revision]
    ids = list(dict.fromkeys(_git(root, args, report=report, isolated_config=isolated_config).stdout.splitlines()))
    if len(ids) > MAX_OBJECTS or any(not _OID.fullmatch(oid) for oid in ids):
        raise ScanFailure
    if not ids:
        return
    output = _git(root, ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
                  data=b"\n".join(ids) + b"\n", report=report,
                  isolated_config=isolated_config).stdout.splitlines()
    if len(output) != len(ids):
        raise ScanFailure
    batch: list[tuple[bytes, bytes, int]] = []
    batch_size = 0
    for oid, line in zip(ids, output):
        report.time_left()
        fields = line.split()
        if len(fields) != 3 or fields[0] != oid or fields[1] not in {b"blob", b"tree", b"commit", b"tag"} or not fields[2].isdigit():
            raise ScanFailure
        kind, size = fields[1], int(fields[2])
        if kind == b"blob" and not _size_finding(report, size, f"История Git (объект {oid[:12].decode('ascii')})"):
            continue
        if batch and batch_size + size > MAX_BATCH_BYTES:
            _batch_objects(root, batch, report, isolated_config=isolated_config)
            batch, batch_size = [], 0
        if size + batch_size > report.remaining:
            raise ScanFailure
        batch.append((oid, kind, size))
        batch_size += size
    _batch_objects(root, batch, report, isolated_config=isolated_config)


def scan_project(source: Path | None, metadata: Iterable[object] = (), *, isolated_config=False) -> tuple[list[str], list[str]]:
    """Check selected working files, local reachable history, and publication text."""
    report = Report()
    try:
        _scan_metadata(metadata, report)
        if source is not None:
            if Path(tempfile.gettempdir()).resolve().is_relative_to(source):
                raise ScanFailure
            is_repo = os.path.lexists(source / ".git")
            tracked, untracked = _candidates(source, is_repo, report, isolated_config=isolated_config)
            paths = tracked | untracked
            if len(paths) > MAX_FILES:
                raise ScanFailure
            for relative in sorted(paths, key=lambda p: os.fsencode(p.as_posix())):
                _scan_entry(source, relative, relative in tracked, is_repo, report)
                if report.remaining < 0:
                    raise ScanFailure
            if is_repo:
                head = _git(source, ["rev-parse", "--verify", "--quiet", "HEAD"], allowed=(0, 1), report=report, isolated_config=isolated_config)
                if head.returncode == 0:
                    _revision(source, "HEAD", report, isolated_config=isolated_config)
        report.time_left()
    except ScanTimeout:
        report.add(True, "Превышено время проверки проекта (45 секунд). Исключите ненужные файлы или проверьте доступ к диску. Публикация заблокирована.")
    except (OSError, ValueError, ScanFailure, UnicodeError):
        report.add(True, "Не удалось полностью проверить содержимое проекта или историю Git. Проверьте доступ, правила Git и объём (лимит 20 000 файлов, 50 000 объектов и 512 МиБ).")
    return report.result()


def scan_revision(root: Path, revision: str, *, isolated_config=False) -> tuple[list[str], list[str]]:
    """Fail closed on the actual committed snapshot, including objects in history."""
    report = Report()
    try:
        _revision(root, revision, report, isolated_config=isolated_config)
        report.time_left()
    except ScanTimeout:
        report.add(True, "Превышено время проверки итогового снимка Git. Публикация заблокирована.")
    except (OSError, ValueError, ScanFailure, UnicodeError):
        report.add(True, "Не удалось полностью проверить итоговый снимок Git. Публикация заблокирована.")
    return report.result()
