"""Exclusive, verified local output. No replacement of existing directory entries."""
from __future__ import annotations

from contextlib import contextmanager
import os
import hashlib
from pathlib import Path
import secrets
import shutil
import stat
import sys
import tempfile
import zipfile


class OutputError(ValueError):
    pass


def _plain(info):
    return stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _identity(info):
    return info.st_dev, info.st_ino


class OutputDirectory:
    def __init__(self, path, fd, identity, windows=None):
        self.path, self.fd, self.identity, self.windows = path, fd, identity, windows

    def _check(self):
        # Also refuse a renamed/replaced displayed directory. POSIX writes
        # remain relative to the held directory descriptor even during a race.
        for parent in (self.path, *self.path.parents):
            if not _plain(parent.lstat()):
                raise OutputError("Каталог назначения содержит ссылку или точку соединения.")
        if _identity(self.path.lstat()) != self.identity:
            raise OutputError("Каталог назначения изменился. Выберите его заново.")

    def _name(self, name):
        if not isinstance(name, str) or not name or name in {".", ".."} or any(
                c in name for c in "/\\:\0") or Path(name).name != name:
            raise OutputError("Недопустимое имя файла.")
        return name if self.fd is not None else self.path / name

    def exists(self, name):
        self._check()
        try:
            os.stat(self._name(name), dir_fd=self.fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def write(self, name, writer):
        """Publish the same open inode/handle that was written; never replace."""
        self._check()
        target = self._name(name)
        if self.exists(name):
            raise FileExistsError(name)
        if self.windows is not None:
            self.windows.write(name, writer, self._check)
            return
        if self.fd is None or not hasattr(os, "O_TMPFILE") or not Path("/proc/self/fd").is_dir():
            raise OutputError("Файловая система не поддерживает безопасную запись.")
        # O_TMPFILE has no mutable name that another process can replace.
        # linkat via /proc/self/fd pins the exact inode; the destination is
        # relative to the already-open directory and must not exist.
        descriptor = os.open(".", os.O_WRONLY | os.O_TMPFILE, 0o600, dir_fd=self.fd)
        with os.fdopen(descriptor, "wb") as stream:
                writer(stream)
                stream.flush()
                os.fsync(stream.fileno())
                self._check()
                os.link("/proc/self/fd/" + str(stream.fileno()), target,
                        dst_dir_fd=self.fd, follow_symlinks=True)


class _WindowsDirectory:
    """Pin directory components and rename a non-shared file by its handle."""
    def __init__(self, path):
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.types, self.path = ctypes, wintypes, path
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.create = self.kernel.CreateFileW
        self.create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.create.restype = wintypes.HANDLE
        self.close_handle = self.kernel.CloseHandle
        self.close_handle.argtypes = [wintypes.HANDLE]
        self.close_handle.restype = wintypes.BOOL
        self.set_info = self.kernel.SetFileInformationByHandle
        self.set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        self.set_info.restype = wintypes.BOOL
        self.get_info = self.kernel.GetFileInformationByHandleEx
        self.get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        self.get_info.restype = wintypes.BOOL
        self.handles = []
        if not path.drive or path.drive.startswith("\\"):
            raise OutputError("Выберите локальный диск Windows.")
        try:
            for current in (*reversed(path.parents), path):
                # FILE_READ_ATTRIBUTES, FILE_SHARE_READ only, OPEN_EXISTING,
                # BACKUP_SEMANTICS | OPEN_REPARSE_POINT. No delete-sharing.
                access = 0x80 | (0x2 if current == path else 0)
                handle = self._open(current, access, 1, 3, 0x02200000)
                self.handles.append(handle)
                attributes = (wintypes.DWORD * 2)()
                if not self.get_info(handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if attributes[0] & 0x400 or not attributes[0] & 0x10:
                    raise OutputError("Каталог назначения содержит точку соединения.")
        except BaseException:
            self.close()
            raise

    def _open(self, path, access, share, creation, flags):
        handle = self.create(str(path), access, share, None, creation, flags, None)
        if handle == self.ctypes.c_void_p(-1).value:
            raise self.ctypes.WinError(self.ctypes.get_last_error())
        return handle

    def close(self):
        for handle in reversed(self.handles):
            self.close_handle(handle)
        self.handles.clear()

    def rename_handle(self, handle, name):
        c, w = self.ctypes, self.types
        class RenameInfo(c.Structure):
            _fields_ = [("Flags", w.DWORD), ("RootDirectory", w.HANDLE),
                        ("FileNameLength", w.DWORD), ("FileName", w.WCHAR * 1)]
        raw = name.encode("utf-16-le")
        buffer = c.create_string_buffer(c.sizeof(RenameInfo) + len(raw) + 2)
        info = RenameInfo.from_buffer(buffer)
        info.Flags, info.RootDirectory, info.FileNameLength = 0, self.handles[-1], len(raw)
        c.memmove(c.addressof(buffer) + RenameInfo.FileName.offset, raw, len(raw))
        if not self.set_info(handle, 3, buffer, len(buffer)):
            raise c.WinError(c.get_last_error())

    def write(self, name, writer, check):
        import msvcrt
        c, w = self.ctypes, self.types
        stage = self.path / (".portfolioforge-" + secrets.token_hex(16) + ".tmp")
        # GENERIC_WRITE | DELETE, no share, CREATE_NEW, OPEN_REPARSE_POINT.
        handle = self._open(stage, 0x40010000, 0, 1, 0x00200000)
        try:
            descriptor = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except BaseException:
            self.close_handle(handle)
            raise
        renamed = False
        with os.fdopen(descriptor, "wb") as stream:
            try:
                writer(stream)
                stream.flush()
                os.fsync(stream.fileno())
                check()
                # FILE_RENAME_INFO, ReplaceIfExists=FALSE, relative to the
                # held directory handle. See Microsoft Win32 documentation.
                self.rename_handle(handle, name)
                renamed = True
            finally:
                if not renamed:
                    # Delete only the held temporary file, never a pathname.
                    disposition = c.c_ubyte(1)
                    self.set_info(handle, 4, c.byref(disposition), c.sizeof(disposition))


@contextmanager
def output_directory(folder):
    path = Path(folder)
    if not path.is_absolute() or ".." in path.parts:
        raise OutputError("Выберите абсолютный путь к папке.")
    fd = None
    windows = None
    try:
        if os.open in os.supports_dir_fd and os.link in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            fd = os.open(path.anchor, flags)
            for name in path.parts[1:]:
                child = os.open(name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            identity = _identity(os.fstat(fd))
        elif sys.platform == "win32":
            windows = _WindowsDirectory(path)
            identity = _identity(path.lstat())
        else:
            raise OutputError("Безопасная запись на этой платформе не поддерживается.")
        directory = OutputDirectory(path, fd, identity, windows)
        directory._check()
        yield directory
    finally:
        if fd is not None:
            os.close(fd)
        if windows is not None:
            windows.close()


def _copy_private_tree(source, destination, *, fd=None, windows=None):
    """Only copy the application's generated regular files/directories."""
    for entry in source.iterdir():
        info = entry.lstat()
        if _plain(info):
            if fd is not None:
                os.mkdir(entry.name, 0o700, dir_fd=fd)
                child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    _copy_private_tree(entry, destination / entry.name, fd=child)
                finally:
                    os.close(child)
            else:
                target = destination / entry.name
                target.mkdir()
                handle = windows._open(target, 0x80, 1, 3, 0x02200000)
                try:
                    attributes = (windows.types.DWORD * 2)()
                    if (not windows.get_info(handle, 9, windows.ctypes.byref(attributes), windows.ctypes.sizeof(attributes))
                            or attributes[0] & 0x400 or not attributes[0] & 0x10):
                        raise OutputError("Временный каталог изменился.")
                    _copy_private_tree(entry, target, windows=windows)
                finally:
                    windows.close_handle(handle)
        elif stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", 0):
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            target = entry.name if fd is not None else destination / entry.name
            descriptor = os.open(target, flags, 0o700 if info.st_mode & stat.S_IXUSR else 0o600, dir_fd=fd)
            with os.fdopen(descriptor, "wb") as stream, entry.open("rb") as original:
                shutil.copyfileobj(original, stream)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            raise OutputError("Неподдерживаемый тип файла в подготовленном проекте.")


def _private_posix(info):
    return _plain(info) and info.st_uid == os.geteuid() and not info.st_mode & 0o022


def _verify_private_tree(source, fd):
    """Compare every staged entry including Git metadata via held descriptors."""
    if set(os.listdir(fd)) != {entry.name for entry in source.iterdir()}:
        raise OutputError("Содержимое временного каталога изменилось.")
    for entry in source.iterdir():
        expected = entry.lstat()
        actual = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
        if _plain(expected) and _private_posix(actual):
            child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                if _identity(os.fstat(child)) != _identity(actual):
                    raise OutputError("Временный каталог изменился.")
                _verify_private_tree(entry, child)
            finally:
                os.close(child)
        elif stat.S_ISREG(expected.st_mode) and stat.S_ISREG(actual.st_mode):
            if (actual.st_uid != os.geteuid() or actual.st_mode & 0o022 or actual.st_nlink != 1
                    or actual.st_size != expected.st_size
                    or bool(actual.st_mode & stat.S_IXUSR) != bool(expected.st_mode & stat.S_IXUSR)):
                raise OutputError("Файл результата изменился.")
            child = os.open(entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(child, "rb") as staged, entry.open("rb") as original:
                if (_identity(os.fstat(staged.fileno())) != _identity(actual)
                        or hashlib.file_digest(staged, "sha256").digest() !=
                        hashlib.file_digest(original, "sha256").digest()):
                    raise OutputError("Файл результата изменился.")
        else:
            raise OutputError("Содержимое временного каталога изменилось.")


def publish_directory(directory, name, source):
    """Promote a private staged tree without replacing an existing entry.

    Linux uses renameat2(RENAME_NOREPLACE), Windows uses the pinned
    directory handle. A failed operation never removes the final destination.
    """
    directory._check()
    directory._name(name)
    if directory.exists(name):
        raise FileExistsError(name)
    stage_name = ".portfolioforge-merge-" + secrets.token_hex(16)
    stage_path = directory.path / stage_name
    if directory.fd is not None:
        # A named directory cannot be promoted securely from a namespace
        # writable by another local principal. POSIX ACL effective group
        # rights are included in the group mode mask.
        if not _private_posix(os.fstat(directory.fd)):
            raise OutputError("Выберите принадлежащую вам папку без записи для группы и других пользователей.")
        import ctypes
        lib = ctypes.CDLL(None, use_errno=True)
        rename = getattr(lib, "renameat2", None)
        if rename is None:
            raise OutputError("Файловая система не поддерживает безопасное создание проекта.")
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        os.mkdir(stage_name, 0o700, dir_fd=directory.fd)
        stage_fd = os.open(stage_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory.fd)
        identity = _identity(os.fstat(stage_fd))
        promoted = False
        owned_stage = _private_posix(os.fstat(stage_fd))
        try:
            if not owned_stage or os.listdir(stage_fd):
                raise OutputError("Временный каталог изменился.")
            _copy_private_tree(source, stage_path, fd=stage_fd)
            _verify_private_tree(source, stage_fd)
            directory._check()
            if (not _private_posix(os.fstat(directory.fd))
                    or _identity(os.stat(stage_name, dir_fd=directory.fd, follow_symlinks=False)) != identity):
                raise OutputError("Временный каталог изменился.")
            if rename(directory.fd, os.fsencode(stage_name), directory.fd, os.fsencode(name), 1):
                raise OSError(ctypes.get_errno(), "Directory promotion failed")
            promoted = True
            if _identity(os.stat(name, dir_fd=directory.fd, follow_symlinks=False)) != identity:
                raise OutputError("Итоговый каталог не удалось подтвердить.")
            directory._check()
        finally:
            os.close(stage_fd)
            if owned_stage and not promoted and shutil.rmtree.avoids_symlink_attacks:
                try:
                    if _identity(os.stat(stage_name, dir_fd=directory.fd, follow_symlinks=False)) == identity:
                        shutil.rmtree(stage_name, dir_fd=directory.fd)
                except OSError:
                    pass
    else:
        raise OutputError("Безопасное создание каталога недоступно.")


def merged_output_name(name):
    return name + ".zip" if sys.platform == "win32" else name


def publish_merged_project(directory, name, source):
    """Linux folder, Windows complete Git-project ZIP via pinned file output."""
    target = merged_output_name(name)
    if sys.platform != "win32":
        publish_directory(directory, target, source)
        return target
    # An archive avoids a mutable staging directory on Windows. The source
    # is the application's already verified private export, not user paths.
    with tempfile.TemporaryFile() as staging:
        with zipfile.ZipFile(staging, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry in sorted(source.rglob("*")):
                info = entry.lstat()
                if not (_plain(info) or stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", 0)):
                    raise OutputError("Неподдерживаемый тип файла в подготовленном проекте.")
                archive.write(entry, entry.relative_to(source).as_posix())
        staging.seek(0)
        with zipfile.ZipFile(staging) as archive:
            expected = {p.relative_to(source).as_posix() + ("/" if p.is_dir() else "") for p in source.rglob("*")}
            if set(archive.namelist()) != expected or len(archive.namelist()) != len(expected) or archive.testzip() is not None:
                raise OutputError("Архив результата не прошёл проверку.")
            for entry in archive.infolist():
                if not entry.is_dir():
                    with archive.open(entry) as actual, (source / entry.filename).open("rb") as original:
                        if hashlib.file_digest(actual, "sha256").digest() != hashlib.file_digest(original, "sha256").digest():
                            raise OutputError("Архив результата изменился.")
        staging.seek(0)
        directory.write(target, lambda stream: shutil.copyfileobj(staging, stream))
    return target
