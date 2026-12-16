"""Conservative automatic three-way merging of immutable Git trees.

All writes are to a private scratch repository. No checkout, filters, hooks,
external merge drivers or user-supplied command arguments are used.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import unicodedata

from changelog_generator import ChangelogError, _root, _refs, _resolve, _text
from project_scan import (Report, ScanFailure, _git as scan_git, _secret_kind,
                          _sensitive, _AUTO_DIRS, _AUTO_SUFFIXES, open_project_entry,
                          scan_revision)

POLICIES = {"stop", "local", "remote"}
MAX_MERGE_FILES = 4000
MAX_MERGE_BYTES = 256 * 1024 * 1024
MAX_BLOB = 100 * 1024 * 1024
MAX_TEXT = 1024 * 1024
MAX_PACK = 256 * 1024 * 1024
OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}


class MergeError(ValueError):
    """Fixed diagnostics; never propagate Git stderr or unchecked paths."""

    def __init__(self, message, conflicts=None):
        super().__init__(message)
        self.conflicts = conflicts or []


def git(root, args, *, report, **kwargs):
    return scan_git(root, args, report=report, isolated_config=True, **kwargs)


def oid(root, args, report, **kwargs):
    result = git(root, args, report=report, **kwargs).stdout.strip()
    if not OID.fullmatch(result):
        raise ScanFailure
    return result.decode("ascii")


def portable_path(raw):
    if not isinstance(raw, bytes) or len(raw) > 1024 or _secret_kind(raw):
        raise MergeError("Небезопасный путь в объединяемом проекте.")
    value = _text(raw)
    parts = value.split("/")
    if any(not part or part in {".", ".."} or part.casefold() == ".git" or
           part.endswith((" ", ".")) or unicodedata.normalize("NFKC", part.split(".")[0]).rstrip(" ").casefold() in _RESERVED or
           any(c in part for c in '\\:<>|?*"') or len(part.encode("utf-8")) > 240
           for part in parts) or _sensitive(parts):
        raise MergeError("Неподдерживаемый или конфиденциальный путь в проекте.")
    return value


def validate_tree(entries):
    if len(entries) > MAX_MERGE_FILES or sum(item[2] for item in entries.values()) > MAX_MERGE_BYTES:
        raise MergeError("Слияние превышает лимит 4000 файлов или 256 МиБ.")
    paths = {}
    directories = {}
    for raw, (mode, blob, size) in entries.items():
        name = portable_path(raw)
        if mode not in {b"100644", b"100755"} or not OID.fullmatch(blob) or not 0 <= size <= MAX_BLOB:
            raise MergeError("Ссылки, подмодули и неподдерживаемые файлы нельзя автоматически объединить.")
        parts = name.split("/")
        key = unicodedata.normalize("NFC", name).casefold()
        if key in paths or key in directories:
            raise MergeError("Несовместимые имена или конфликт файла и каталога.")
        paths[key] = name
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            normalized = unicodedata.normalize("NFC", parent).casefold()
            if normalized in paths or (normalized in directories and directories[normalized] != parent):
                raise MergeError("Несовместимые имена или конфликт файла и каталога.")
            directories[normalized] = parent


def tree_entries(work, revision, report):
    if revision is None:
        return {}
    raw = git(work, ["ls-tree", "-r", "-z", "-l", "--full-tree", revision],
              report=report, limit=8 * 1024 * 1024).stdout
    if raw and not raw.endswith(b"\0"):
        raise ScanFailure
    entries = {}
    for line in raw.split(b"\0"):
        if not line:
            continue
        metadata, sep, path = line.partition(b"\t")
        fields = metadata.split()
        if not sep or path in entries or len(fields) != 4 or fields[1] != b"blob" or not fields[3].isdigit():
            raise MergeError("Неподдерживаемое дерево Git (например, подмодуль).")
        entries[path] = (fields[0], fields[2], int(fields[3]))
    validate_tree(entries)
    return entries


def write_tree(work, entries, report):
    validate_tree(entries)
    git(work, ["read-tree", "--empty"], report=report)
    data = b"".join(mode + b" " + blob + b"\t" + path + b"\0"
                    for path, (mode, blob, _) in sorted(entries.items()))
    if data:
        git(work, ["update-index", "-z", "--index-info"], data=data, report=report)
    tree = oid(work, ["write-tree"], report)
    if tree_entries(work, tree, report) != entries:
        raise MergeError("Не удалось подтвердить объединённое дерево.")
    return tree


def read_blob(work, entry, report):
    _, blob, size = entry
    data = git(work, ["cat-file", "blob", blob.decode("ascii")], limit=size,
               report=report).stdout
    if len(data) != size:
        raise ScanFailure
    return data


def store_blob(work, data, mode, report):
    if len(data) > MAX_BLOB:
        raise MergeError("Файл превышает лимит слияния.")
    blob = oid(work, ["hash-object", "-w", "--stdin"], report, data=data)
    return (mode, blob.encode("ascii"), len(data))


def _text_merge(work, base, left, right, mode, policy, report):
    if max(base[2], left[2], right[2]) > MAX_TEXT:
        return None, False
    blobs = [read_blob(work, entry, report) for entry in (left, base, right)]
    for data in blobs:
        if b"\0" in data:
            return None, False
        try:
            data.decode("utf-8", "strict")
        except UnicodeError:
            return None, False
    # merge-file takes three ordinary files, not paths from the project. Its
    # built-in xdiff merge never consults .gitattributes/custom merge drivers.
    with tempfile.TemporaryDirectory(prefix="pf-merge-text-") as directory:
        folder = Path(directory)
        for name, data in zip(("left", "base", "right"), blobs):
            (folder / name).write_bytes(data)
        args = ["merge-file", "-p", "-L", "A", "-L", "BASE", "-L", "B"]
        paths = [str(folder / name) for name in ("left", "base", "right")]
        first = git(folder, [*args, *paths], report=report,
                    allowed=tuple(range(128)), limit=4 * MAX_TEXT)
        if first.returncode == 0:
            return store_blob(work, first.stdout, mode, report), False
        if policy == "stop":
            return None, True
        chosen = git(folder, [*args, "--ours" if policy == "local" else "--theirs", *paths],
                     report=report, limit=4 * MAX_TEXT)
        return store_blob(work, chosen.stdout, mode, report), True


def merge_entries(work, base, left, right, policy, report):
    """Return exact tree and conflict decisions; blocked plans have no tree."""
    if policy not in POLICIES:
        raise MergeError("Неизвестная стратегия слияния.")
    for entries in (base, left, right):
        validate_tree(entries)
    added_left = set(left) - set(base)
    added_right = set(right) - set(base)
    result, conflicts = {}, []
    blocked = False
    for path in sorted(set(base) | set(left) | set(right)):
        report.time_left()
        original, a, b = base.get(path), left.get(path), right.get(path)
        # A remove+add may be a rename with changed contents. Do not lose or
        # duplicate edits at the old name by pretending it is a simple delete.
        rename_ambiguity = original is not None and (
            (a is None and b != original and (b is not None or added_right) and added_left) or
            (b is None and a != original and (a is not None or added_left) and added_right))
        if rename_ambiguity:
            conflicts.append({"path": portable_path(path), "kind": "rename-ambiguous", "resolution": "blocked"})
            blocked = True
            continue
        if a == b:
            chosen = a
        elif a == original:
            chosen = b
        elif b == original:
            chosen = a
        else:
            kind = "add/add" if original is None else "modify/delete" if a is None or b is None else "binary-or-large"
            merged = None
            overlap = False
            if original and a and b:
                # Resolve independent mode and content edits separately.
                mode = a[0] if a[0] == b[0] or b[0] == original[0] else b[0]
                if a[1] == b[1] or b[1] == original[1]:
                    chosen = (mode, a[1], a[2])
                    result[path] = chosen
                    continue
                if a[1] == original[1]:
                    chosen = (mode, b[1], b[2])
                    result[path] = chosen
                    continue
                merged, overlap = _text_merge(work, original, a, b, mode, policy, report)
                if merged is not None and not overlap:
                    result[path] = merged
                    continue
                if overlap:
                    kind = "text"
            resolution = "blocked" if policy == "stop" else policy
            conflicts.append({"path": portable_path(path), "kind": kind, "resolution": resolution})
            if policy == "stop":
                blocked = True
                continue
            chosen = merged if merged is not None else (a if policy == "local" else b)
        if chosen is not None:
            result[path] = chosen
    if blocked:
        return None, conflicts
    # Case-only and file/directory collisions are not silently discarded.
    validate_tree(result)
    return result, conflicts


def commit_tree(work, tree, parents, message, report):
    args = ["-c", "user.name=PortfolioForge", "-c", "user.email=portfolioforge@localhost",
            "commit-tree", "--no-gpg-sign", tree]
    for parent in dict.fromkeys(parents):
        if parent:
            args.extend(["-p", parent])
    return oid(work, [*args, "-m", message], report)


def require_safe(work, revision):
    errors, _ = scan_revision(work, revision, isolated_config=True)
    if errors:
        raise MergeError("Проверка содержимого или истории одного из проектов не пройдена.")


def source_root(folder, report):
    root = Path(folder)
    if not root.is_absolute() or ".." in root.parts:
        raise MergeError("Выберите абсолютный путь к проекту.")
    root = root.resolve(strict=True)
    if not root.is_dir() or Path(tempfile.gettempdir()).resolve().is_relative_to(root):
        raise MergeError("Недопустимая папка проекта.")
    is_repo = os.path.lexists(root / ".git")
    if is_repo:
        try:
            root = _root(str(root), report)
        except ChangelogError:
            raise MergeError("Небезопасный или неподдерживаемый Git-репозиторий.") from None
    return root, is_repo


def object_format(root, is_repo, report):
    if not is_repo:
        return None
    value = git(root, ["rev-parse", "--show-object-format"], report=report).stdout.strip()
    if value not in {b"sha1", b"sha256"}:
        raise MergeError("Неподдерживаемый формат объектов Git.")
    return value.decode("ascii")


def init_repo(work, fmt, report):
    git(work, ["init", "--template=", "-b", "main", "--object-format=" + fmt], report=report)
    git(work, ["config", "--local", "core.hooksPath", ".git/disabled-hooks"], report=report)
    git(work, ["config", "--local", "core.autocrlf", "false"], report=report)
    for key in ("core.protectNTFS", "core.protectHFS"):
        git(work, ["config", "--local", key, "true"], report=report)


def import_commit(source, work, commit, report):
    if not OID.fullmatch(commit.encode("ascii")):
        raise ScanFailure
    # Read a pack of reachable objects without local upload-pack, network,
    # alternates or copying unrelated refs/reflogs/configuration.
    pack = git(source, ["pack-objects", "--stdout", "--revs"], data=(commit + "\n").encode("ascii"),
               report=report, limit=MAX_PACK).stdout
    git(work, ["index-pack", "--stdin", "--strict"], data=pack, report=report, limit=1024)
    if oid(work, ["rev-parse", "--verify", commit + "^{commit}"], report) != commit:
        raise ScanFailure


def _working_entries(source, is_repo, work, report):
    if is_repo:
        if git(source, ["ls-files", "-z", "--unmerged"], report=report).stdout:
            raise MergeError("Локальный индекс содержит незавершённое слияние.")
        tracked = git(source, ["ls-files", "-t", "-z", "--cached"], report=report).stdout.split(b"\0")
        if any(path.startswith(b"S ") for path in tracked):
            raise MergeError("Неполное рабочее дерево Git не поддерживается.")
        tracked = {path[2:] for path in tracked if path}
        untracked = set(git(source, ["ls-files", "-z", "--others", "--exclude-standard"],
                            report=report).stdout.split(b"\0")) - {b""}
    else:
        tracked = set()
        # A previous source may have populated the merge index. Use a separate
        # empty ignore-only repository, never that index to enumerate B.
        with tempfile.TemporaryDirectory(prefix="pf-merge-ignore-") as directory:
            ignore = Path(directory)
            git(ignore, ["init", "--bare", "--template="], report=report)
            untracked = set(git(source, ["--git-dir=" + str(ignore), "--work-tree=" + str(source),
                                        "ls-files", "-z", "--others", "--exclude-standard"],
                                report=report).stdout.split(b"\0")) - {b""}
    if len(tracked | untracked) > MAX_MERGE_FILES:
        raise MergeError("Слишком много файлов для автоматического слияния.")
    result = {}
    total = 0
    for raw in sorted(tracked | untracked):
        report.time_left()
        # Explicit ignore rules match Git. For non-Git directories retain
        # the application's exclusions for caches and local credentials.
        parts = raw.decode("utf-8", "strict").split("/")
        lower = [part.casefold() for part in parts]
        if raw not in tracked and ".env" in lower:
            continue
        if not is_repo and (any(part in _AUTO_DIRS for part in lower[:-1]) or
                            Path(lower[-1]).suffix in _AUTO_SUFFIXES or
                            lower[-1] in {".ds_store", "thumbs.db"}):
            continue
        name = portable_path(raw)
        relative = Path(*PurePosixPath(name).parts)
        try:
            with open_project_entry(source, relative) as (info, stream, link):
                if link or not stat.S_ISREG(info.st_mode):
                    raise MergeError("Символические ссылки в слиянии не поддерживаются.")
                if info.st_size > MAX_BLOB or total + info.st_size > MAX_MERGE_BYTES:
                    raise MergeError("Слишком большой объём слияния.")
                data = stream.read(min(MAX_BLOB, MAX_MERGE_BYTES - total) + 1)
                if len(data) > MAX_BLOB or total + len(data) > MAX_MERGE_BYTES:
                    raise MergeError("Слишком большой объём слияния.")
                total += len(data)
                result[raw] = store_blob(work, data, b"100755" if info.st_mode & stat.S_IXUSR else b"100644", report)
        except FileNotFoundError:
            if raw not in tracked:
                raise MergeError("Файл изменился во время чтения. Повторите просмотр.") from None
    validate_tree(result)
    return result


def source_snapshot(source, is_repo, revision, work, report, *, readme_content=None):
    head = None
    if is_repo:
        if revision == "WORKTREE":
            value = git(source, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
                        allowed=(0, 1), report=report).stdout.strip()
            if value:
                if not OID.fullmatch(value):
                    raise ScanFailure
                head = value.decode("ascii")
        else:
            head = _resolve(source, revision, _refs(source, report), report)
        if head:
            import_commit(source, work, head, report)
            require_safe(work, head)
    elif revision != "WORKTREE":
        raise MergeError("Для папки без Git выберите рабочие файлы.")
    if revision != "WORKTREE":
        return {"head": head, "commit": head, "tree": oid(work, ["rev-parse", head + "^{tree}"], report)}
    entries = _working_entries(source, is_repo, work, report)
    if readme_content is not None:
        entries[b"README.md"] = store_blob(work, readme_content.encode("utf-8"), b"100644", report)
    tree = write_tree(work, entries, report)
    if head and tree == oid(work, ["rev-parse", head + "^{tree}"], report):
        commit = head
    else:
        commit = commit_tree(work, tree, [head], "PortfolioForge merge source snapshot", report)
    require_safe(work, commit)
    return {"head": head, "commit": commit, "tree": tree}


def common_base(work, left, right, allow_unrelated, report):
    values = []
    if left and right:
        raw = git(work, ["merge-base", "--all", left, right], allowed=(0, 1), report=report).stdout
        values = raw.splitlines()
    if len(values) > 1:
        raise MergeError("Несколько общих баз Git. Автоматическое слияние неоднозначно.")
    if values:
        if not OID.fullmatch(values[0]):
            raise ScanFailure
        return values[0].decode("ascii")
    if not allow_unrelated:
        raise MergeError("Нет общей истории. Явно разрешите объединение независимых проектов.")
    return None


def publication_base(work, target, snapshot, marker, allow_unrelated, report):
    # Commit messages are public, unauthenticated input. A remote marker
    # cannot authorize a different baseline or unrelated-history merge.
    # A previous synthetic snapshot is not trusted as a common ancestor.
    return common_base(work, snapshot, target, allow_unrelated, report)


def merge_plan(work, base, left, right, policy, report):
    base_entries = tree_entries(work, base, report)
    left_entries = tree_entries(work, left, report)
    right_entries = tree_entries(work, right, report)
    entries, conflicts = merge_entries(work, base_entries, left_entries, right_entries, policy, report)
    if entries is None:
        return {"tree": None, "entries": None, "conflicts": conflicts, "changes": []}
    tree = write_tree(work, entries, report)
    changes = []
    for path in sorted(set(right_entries) | set(entries)):
        before, after = right_entries.get(path), entries.get(path)
        if before != after:
            changes.append({"path": portable_path(path), "status":
                            "added" if before is None else "deleted" if after is None else "modified"})
    return {"tree": tree, "entries": entries, "conflicts": conflicts, "changes": changes}


@contextmanager
def local_merge_plan(data):
    """Prepare a fresh immutable plan; caller may export only the confirmed plan."""
    try:
        report = Report()
        a, a_git = source_root(data["left"], report)
        b, b_git = source_root(data["right"], report)
        if a == b and data["left_revision"] == data["right_revision"]:
            raise MergeError("Выберите два разных проекта или две разные ревизии.")
        if a != b and (a.is_relative_to(b) or b.is_relative_to(a)):
            raise MergeError("Вложенные исходные проекты не поддерживаются.")
        formats = {value for value in (object_format(a, a_git, report), object_format(b, b_git, report)) if value}
        if len(formats) > 1:
            raise MergeError("Форматы объектов Git исходных проектов различаются.")
        with tempfile.TemporaryDirectory(prefix="pf-local-merge-") as directory:
            work = Path(directory) / "merge"
            work.mkdir()
            init_repo(work, next(iter(formats), "sha1"), report)
            left = source_snapshot(a, a_git, data["left_revision"], work, report)
            right = source_snapshot(b, b_git, data["right_revision"], work, report)
            base = common_base(work, left["head"], right["head"], data["allow_unrelated"], report)
            plan = merge_plan(work, base, left["tree"], right["tree"], data["policy"], report)
            stamp = hashlib.sha256(json.dumps([data, left["head"], left["tree"], right["head"],
                 right["tree"], base, plan["tree"], plan["conflicts"]], sort_keys=True,
                 ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
            commit = None
            if plan["tree"]:
                if left["commit"] == right["commit"]:
                    commit = left["commit"]
                elif plan["tree"] == left["tree"] and git(
                        work, ["merge-base", "--is-ancestor", right["commit"], left["commit"]],
                        allowed=(0, 1), report=report).returncode == 0:
                    commit = left["commit"]
                elif plan["tree"] == right["tree"] and git(
                        work, ["merge-base", "--is-ancestor", left["commit"], right["commit"]],
                        allowed=(0, 1), report=report).returncode == 0:
                    commit = right["commit"]
                else:
                    commit = commit_tree(work, plan["tree"], [right["commit"], left["commit"]],
                                         "PortfolioForge automatic merge", report)
                require_safe(work, commit)
            yield work, plan, {"stamp": stamp, "base": base, "left_head": left["head"],
                               "right_head": right["head"], "tree": plan["tree"],
                               "conflicts": plan["conflicts"], "changes": plan["changes"],
                               "file_count": len(plan["entries"]) if plan["entries"] is not None else None,
                               "blocked": plan["tree"] is None}, commit, (a, b)
    except MergeError:
        raise
    except (OSError, ValueError, UnicodeError, ScanFailure, ChangelogError):
        raise MergeError("Не удалось безопасно подготовить автоматическое слияние.") from None


@contextmanager
def publication_workspace(source, readme_content, info):
    """Same safe raw snapshot for preview and reviewed automatic publication."""
    report = Report()
    root, is_repo = source_root(str(source), report)
    with tempfile.TemporaryDirectory(prefix="pf-auto-publish-") as directory:
        work = Path(directory)
        init_repo(work, object_format(root, is_repo, report) or "sha1", report)
        snapshot = source_snapshot(root, is_repo, "WORKTREE", work, report, readme_content=readme_content)
        git(work, ["update-ref", "HEAD", snapshot["commit"]], report=report)
        info["head"] = snapshot["head"]
        yield work


def export_repository(work, plan, commit, destination):
    """Make an isolated, exact merged project with only reachable Git objects."""
    report = Report()
    if not commit or plan["entries"] is None:
        raise MergeError("Неразрешённые конфликты. Проект не создан.")
    fmt = object_format(work, True, report)
    init_repo(destination, fmt, report)
    import_commit(work, destination, commit, report)
    git(destination, ["update-ref", "refs/heads/main", commit], report=report)
    git(destination, ["read-tree", commit], report=report)
    for path, entry in sorted(plan["entries"].items()):
        report.time_left()
        name = portable_path(path)
        target = destination.joinpath(*PurePosixPath(name).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(read_blob(work, entry, report))
        target.chmod(0o700 if entry[0] == b"100755" else 0o600)
    if tree_entries(destination, commit, report) != plan["entries"]:
        raise MergeError("Объединённое дерево не подтверждено.")
    require_safe(destination, commit)
