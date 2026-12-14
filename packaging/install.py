"""Embedded installer entry point. Installs only the bundled, verified files."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import zipfile

VERSION = "v0.6.1-beta"
MARKER = ".portfolioforge-install.json"
MARKER_CONTENT = {"product": "PortfolioForge", "version": VERSION}


def product_root() -> Path:
    if sys.platform == "win32":
        default = Path.home() / "AppData" / "Local"
        base = Path(os.environ.get("LOCALAPPDATA") or default)
        name = "PortfolioForge"
    elif sys.platform == "linux":
        default = Path.home() / ".local" / "share"
        base = Path(os.environ.get("XDG_DATA_HOME") or default)
        name = "portfolioforge"
    else:
        raise RuntimeError("Only Linux and Windows are supported.")
    if not base.is_absolute():
        base = default
    return base.resolve() / name


def plain_directory(path: Path, *, create=False) -> None:
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise RuntimeError("Installation path is not a plain directory.")


def installation_path(*, create_parents=False) -> Path:
    root = product_root()
    if create_parents:
        root.parent.mkdir(parents=True, exist_ok=True)
    plain_directory(root, create=create_parents)
    plain_directory(root / "app", create=create_parents)
    return root / "app" / VERSION


def verified_payload(archive: zipfile.ZipFile) -> dict[str, bytes]:
    manifest = json.loads(archive.read("manifest.json"))
    if manifest.get("version") != VERSION or not isinstance(manifest.get("files"), dict):
        raise RuntimeError("Invalid installer manifest.")
    names = archive.namelist()
    expected = {"__main__.py", "manifest.json", *("payload/" + n for n in manifest["files"])}
    if len(names) != len(set(names)) or set(names) != expected:
        raise RuntimeError("Unexpected files in the installer.")
    result = {}
    seen = set()
    for name, digest in manifest["files"].items():
        parts = name.split("/")
        if not parts or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in {".", ".."} for part in parts):
            raise RuntimeError("Unsafe installer filename.")
        if name.casefold() in seen or PurePosixPath(name).is_absolute():
            raise RuntimeError("Duplicate installer filename.")
        seen.add(name.casefold())
        entry = archive.getinfo("payload/" + name)
        if stat.S_ISLNK(entry.external_attr >> 16) or entry.is_dir():
            raise RuntimeError("Installer contains a link or directory entry.")
        content = archive.read(entry)
        if hashlib.sha256(content).hexdigest() != digest:
            raise RuntimeError("Installer integrity check failed.")
        result[name] = content
    return result


def check_prerequisites() -> None:
    if sys.version_info < (3, 11):
        raise RuntimeError("Python 3.11+ is required.")
    git = shutil.which("git")
    if not git:
        raise RuntimeError("Install Git 2.38+ and add it to PATH.")
    version = subprocess.check_output([git, "--version"], text=True)
    match = re.search(r"git version (\d+)\.(\d+)", version)
    if not match or tuple(map(int, match.groups())) < (2, 38):
        raise RuntimeError("Git 2.38+ is required.")
    if sys.platform == "linux":
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            try:
                gi.require_version("WebKit2", "4.1")
            except ValueError:
                gi.require_version("WebKit2", "4.0")
            from gi.repository import Gtk, WebKit2  # noqa: F401
        except (ImportError, ValueError):
            raise RuntimeError("Install system PyGObject, GTK3 and WebKitGTK; use the distro Python.") from None


def dependency_environment() -> dict[str, str]:
    # -I only isolates Python imports, not pip's configuration. Do not let
    # inherited placement settings redirect dependency writes out of the venv.
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("PIP_")}
    # Avoid injecting another Python environment into the new venv.
    for key in list(env):
        if key.upper() in {"PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "VIRTUAL_ENV",
                           "GITHUB_TOKEN", "GH_TOKEN"}:
            env.pop(key)
    env["PIP_CONFIG_FILE"] = os.devnull
    return env


def install_dependencies(target: Path, wheelhouse: Path | None = None) -> None:
    env = dependency_environment()
    args = [sys.executable, "-I", "-m", "venv"]
    if sys.platform == "linux":
        args.append("--system-site-packages")
    subprocess.run([*args, str(target / ".venv")], check=True, env=env)
    python = target / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    offline = ["--no-index", "--find-links", str(wheelhouse)] if wheelhouse else []
    subprocess.run([str(python), "-I", "-m", "pip", "--require-virtualenv", "install",
                    "--disable-pip-version-check", "--no-input", *offline,
                    "-r", str(target / "requirements-runtime.txt")], check=True, env=env)
    subprocess.run([str(python), "-I", "-c",
                    "import fastapi, uvicorn, github, dotenv, webview; print('Python dependencies OK')"],
                   check=True, env=env)


def install(archive_path: Path, wheelhouse: Path | None = None) -> Path:
    check_prerequisites()
    with zipfile.ZipFile(archive_path) as archive:
        files = verified_payload(archive)
    target = installation_path(create_parents=True)
    # Exclusive creation: never overwrite an old install or unrelated data.
    target.mkdir(mode=0o700)
    identity = target.lstat()
    try:
        for name, content in files.items():
            path = target.joinpath(*name.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(content)
        if sys.platform == "linux":
            (target / "portfolioforge").chmod(0o700)
        install_dependencies(target, wheelhouse)
        with (target / MARKER).open("x", encoding="utf-8") as stream:
            json.dump(MARKER_CONTENT, stream)
    except BaseException:
        # Only clean the newly created directory if its identity is unchanged.
        try:
            plain_directory(target)
            now = target.lstat()
            if (identity.st_dev, identity.st_ino) == (now.st_dev, now.st_ino):
                shutil.rmtree(target)
        except OSError:
            pass
        raise
    return target / ("PortfolioForge.cmd" if sys.platform == "win32" else "portfolioforge")


def uninstall() -> None:
    target = installation_path()
    plain_directory(target)
    marker = target / MARKER
    info = marker.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise RuntimeError("Invalid installation marker. Nothing removed.")
    if json.loads(marker.read_text(encoding="utf-8")) != MARKER_CONTENT:
        raise RuntimeError("Unknown installation. Nothing removed.")
    shutil.rmtree(target)
    print("Removed", target)
    print("User data retained in", product_root() / "data")


def main() -> int:
    parser = argparse.ArgumentParser(description="PortfolioForge source-based installer")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--uninstall", action="store_true")
    operation.add_argument("--wheelhouse", type=Path, help="Explicit trusted offline wheel directory")
    args = parser.parse_args()
    try:
        if args.uninstall:
            uninstall()
        else:
            wheelhouse = args.wheelhouse.resolve(strict=True) if args.wheelhouse else None
            if wheelhouse is not None and not wheelhouse.is_dir():
                raise RuntimeError("Wheelhouse must be a directory.")
            launcher = install(Path(sys.argv[0]).resolve(), wheelhouse)
            print("Installation completed. Launch:", launcher)
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        print("Installation operation failed:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
