"""Bounded, read-only local Git history to an editable release-notes draft."""
from __future__ import annotations

import os
import re
import stat
import tempfile
import unicodedata
from pathlib import Path

from project_scan import Report, ScanFailure, _git as scan_git, _secret_kind, _KEY, _PLACEHOLDER, scan_project

MAX_COMMITS = 500
MAX_REFS = 1000
MAX_METADATA_ENTRIES = 100000
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_INLINE_ASSIGNMENT = re.compile(
    rb"(?i)(?<![A-Za-z0-9_])" + _KEY +
    rb"[ \t]{0,32}[:=][ \t]{0,32}([A-Za-z0-9_./+!@%~$-]{8,256})"
)


class ChangelogError(ValueError):
    """Only fixed, user-facing diagnostics."""


def _git(root, args, **kwargs):
    return scan_git(root, args, isolated_config=True, **kwargs)


def _check_git_metadata(git_dir: Path, report: Report) -> None:
    """Reject indirection before asking Git to read a selected repository."""
    pending = [git_dir]
    count = 0
    while pending:
        report.time_left()
        path = pending.pop()
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ChangelogError("Связанные файлы и каталоги внутри .git не поддерживаются.")
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as entries:
                for entry in entries:
                    count += 1
                    if count > MAX_METADATA_ENTRIES:
                        raise ChangelogError("Слишком много объектов и служебных файлов Git.")
                    report.time_left()
                    pending.append(Path(entry.path))
        elif not stat.S_ISREG(info.st_mode):
            raise ChangelogError("Неподдерживаемый тип служебного файла Git.")


def _root(folder: str, report: Report) -> Path:
    root = Path(folder).resolve(strict=True)
    git_dir = root / ".git"
    if not root.is_dir() or not git_dir.is_dir() or git_dir.is_symlink():
        raise ChangelogError("Выберите корневую папку локального Git-репозитория.")
    _check_git_metadata(git_dir, report)
    if any(os.path.lexists(git_dir / name) for name in
           ("commondir", "objects/info/alternates", "objects/info/http-alternates", "config.worktree")):
        raise ChangelogError("Связанное хранилище объектов Git не поддерживается.")
    # Inspect the explicit config from outside the selected repository, before
    # Git repository discovery can load its include directives.
    with tempfile.TemporaryDirectory(prefix="pf-changelog-config-") as directory:
        config = ["config", "--file", str(git_dir / "config"), "--no-includes",
                  "--name-only", "--get-regexp"]
        includes = _git(Path(directory), [*config,
                        r"^(include\.path|includeif\..*\.path|extensions\.worktreeconfig|core\.worktree)$"],
                        allowed=(0, 1), report=report)
        if includes.returncode == 0:
            raise ChangelogError("Внешние включения Git-конфигурации не поддерживаются.")
        partial = _git(Path(directory), [*config,
                       r"^(extensions\.partialclone|remote\..*\.promisor)$"],
                       allowed=(0, 1), report=report)
    if partial.returncode == 0:
        raise ChangelogError("Неполная история Git. Выберите репозиторий с полной историей.")
    if _git(root, ["rev-parse", "--is-shallow-repository"], report=report).stdout.strip() != b"false":
        raise ChangelogError("Неполная история Git. Выберите репозиторий с полной историей.")
    actual = _git(root, ["rev-parse", "--show-toplevel"], report=report).stdout.rstrip(b"\r\n")
    if Path(os.fsdecode(actual)).resolve(strict=True) != root:
        raise ChangelogError("Выберите корневую папку локального Git-репозитория.")
    return root


def _text(raw: bytes) -> str:
    if _secret_kind(raw) or any(not _PLACEHOLDER.match(match.group(1))
                                for match in _INLINE_ASSIGNMENT.finditer(raw)):
        raise ChangelogError("История содержит возможный секрет. Черновик не создан.")
    value = raw.decode("utf-8", "strict")
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise ChangelogError("История содержит неподдерживаемые управляющие символы.")
    return value


def _refs(root: Path, report: Report) -> list[dict]:
    raw = _git(root, ["for-each-ref", "--count=1001",
                      "--format=%(refname)%00%(objectname)",
                      "refs/tags", "refs/heads"], report=report, limit=1024 * 1024).stdout
    lines = raw.splitlines()
    if len(lines) > MAX_REFS:
        raise ChangelogError("Слишком много локальных веток и тегов (лимит 1000).")
    result = []
    for line in lines:
        ref, sep, oid = line.partition(b"\0")
        if not sep or not OID.fullmatch(oid.decode("ascii")):
            raise ScanFailure
        name = _text(ref)
        if not name.startswith(("refs/heads/", "refs/tags/")):
            raise ScanFailure
        result.append({"ref": name, "name": name.split("/", 2)[2],
                       "kind": "tag" if name.startswith("refs/tags/") else "branch"})
    return result


def list_changelog_refs(folder: str) -> dict:
    try:
        report = Report()
        root = _root(folder, report)
        refs = _refs(root, report)
        head = _git(root, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
                    allowed=(0, 1), report=report)
        return {"refs": refs, "has_head": head.returncode == 0}
    except (OSError, ValueError, UnicodeError, ScanFailure) as exc:
        if isinstance(exc, ChangelogError):
            raise
        raise ChangelogError("Не удалось безопасно прочитать локальные теги и ветки.") from None


def _resolve(root: Path, value: str, refs: list[dict], report: Report) -> str:
    if value != "HEAD" and not OID.fullmatch(value) and value not in {r["ref"] for r in refs}:
        raise ChangelogError("Выберите локальный тег, ветку, HEAD или полный SHA коммита.")
    oid = _git(root, ["rev-parse", "--verify", "--end-of-options", value + "^{commit}"],
               allowed=(0, 128), report=report).stdout.strip().decode("ascii")
    if not OID.fullmatch(oid):
        raise ChangelogError("Ревизия не найдена или не является коммитом.")
    return oid


def _category(subject: str) -> str:
    match = re.match(r"^(feat|fix|security|sec)(?:\([^()\r\n]{1,80}\))?!?:\s*",
                     subject, flags=re.IGNORECASE)
    return {"feat": "new", "fix": "fix", "security": "security", "sec": "security"}.get(
        match.group(1).lower() if match else "", "other")


def _escape_markdown(value: str) -> str:
    # Treat commit subjects as literal text, not Markdown, HTML or link syntax.
    return re.sub(r"([\\`*_{}\[\]()#+.!|<>~&-])", r"\\\1", value)


def generate_changelog(folder: str, base: str, target: str, version: str) -> dict:
    if (not isinstance(version, str) or not VERSION.fullmatch(version) or ".." in version
            or version.endswith((".", ".lock")) or _secret_kind(version.encode("utf-8"))):
        raise ChangelogError("Укажите корректный тег выпуска.")
    try:
        report = Report()
        root = _root(folder, report)
        refs = _refs(root, report)
        end = _resolve(root, target, refs, report)
        start = _resolve(root, base, refs, report) if base else None
        if start and _git(root, ["merge-base", "--is-ancestor", start, end],
                          allowed=(0, 1), report=report).returncode != 0:
            raise ChangelogError("Начальная ревизия не является предком целевой. Выберите другой диапазон.")
        revision = f"{start}..{end}" if start else end
        raw = _git(root, ["log", "--no-notes", "--no-show-signature", "--encoding=UTF-8",
                          "--max-count=501", "-z", "--format=%H%x00%s", revision, "--"],
                   limit=2 * 1024 * 1024, report=report).stdout
        if raw and not raw.endswith(b"\0"):
            raise ScanFailure
        fields = raw[:-1].split(b"\0") if raw else []
        if len(fields) % 2:
            raise ScanFailure
        if len(fields) // 2 > MAX_COMMITS:
            raise ChangelogError("Диапазон содержит больше 500 коммитов. Выберите более близкий тег.")
        entries = []
        for i in range(0, len(fields), 2):
            sha = fields[i].decode("ascii")
            if not OID.fullmatch(sha):
                raise ScanFailure
            subject = _text(fields[i + 1])
            if len(subject) > 500:
                raise ChangelogError("Слишком длинное название коммита. Выберите меньший диапазон или подготовьте заметки вручную.")
            entries.append({"sha": sha, "subject": subject, "category": _category(subject)})
        headings = {
            "new": ("✨ Новое", "✨ New Features"),
            "fix": ("🐛 Исправления багов", "🐛 Bug Fixes"),
            "security": ("🔒 Безопасность", "🔒 Security"),
            "other": ("Прочее", "Other Changes"),
        }
        lines = ["---", "", f"## {version} — Release Notes / Заметки к выпуску", "", "---", ""]
        for index, language in enumerate(("🇷🇺 Русский", "🇬🇧 English")):
            lines.extend([f"### {language}", ""])
            for category, titles in headings.items():
                lines.extend([f"#### {titles[index]}", ""])
                group = [entry for entry in entries if entry["category"] == category]
                for entry in group:
                    subject = _escape_markdown(entry["subject"]) or ("Без названия" if index == 0 else "No subject")
                    lines.append(f"• {subject} (`{entry['sha'][:12]}`)")
                if not group:
                    lines.append("—")
                lines.append("")
            lines.extend(["---", ""])
        body = "\n".join(lines)
        if len(body.encode("utf-8")) > 2 * 1024 * 1024:
            raise ChangelogError("Черновик слишком большой. Сократите диапазон.")
        errors, _ = scan_project(None, (body,))
        if errors:
            raise ChangelogError("Черновик не прошёл проверку содержимого.")
        return {"body": body, "version": version, "base": start, "target": end,
                "count": len(entries), "commits": entries}
    except (OSError, ValueError, UnicodeError, ScanFailure) as exc:
        if isinstance(exc, ChangelogError):
            raise
        raise ChangelogError("Не удалось безопасно прочитать выбранный диапазон Git.") from None
