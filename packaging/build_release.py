"""Build separate native installer wrappers using only an explicit payload allowlist."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
VERSION = "v0.9.0-beta"
RUNTIME = ("pywebview==6.2.1", "fastapi==0.111.0", "uvicorn==0.29.0",
           "PyGithub==2.1.1", "python-dotenv==1.0.1")
FILES = (
    "app.py", "github_manager.py", "project_scan.py", "readme_generator.py", "changelog_generator.py",
    "local_output.py", "project_templates.py", "update_checker.py", "merge_engine.py", "account_store.py",
    "README.md", "CHANGELOG.md", "templates/index.html", "static/icon.png",
    "static/script.js", "static/style.css", "static/i18n.js", "static/vendor/README.md",
    "static/vendor/dompurify-3.5.0.LICENSE", "static/vendor/dompurify-3.5.0.LICENSE-MPL",
    "static/vendor/dompurify-3.5.0.purify.min.js", "static/vendor/marked-15.0.12.LICENSE.md",
    "static/vendor/marked-15.0.12.marked.umd.js",
)
# Public source export is independent of the checkout's Git history and index.
# Do not glob local agent configuration, caches, data, or prior builds.
SOURCE_FILES = FILES + (
    ".gitignore", ".dockerignore", ".env.example", "requirements.txt",
    "git_sync.py", "icon.png", "portfolio-forge.spec", "run.sh", "run.bat",
    "Dockerfile.test", "tests/README.docker.md", "tests/build-test-image.sh",
    "tests/conftest.py", "tests/test_app.py", "tests/test_github_manager.py",
    "tests/test_project_scan.py", "tests/test_readme_generator.py", "tests/test_readme_preview.py",
    "tests/test_changelog_generator.py", "tests/test_project_templates.py", "tests/test_update_checker.py", "tests/test_merge_engine.py",
    "packaging/bootstrap.go", "packaging/build_release.py", "packaging/install.py",
    "packaging/test_installer.py",
)
LINUX_LAUNCHER = """#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export PORTFOLIOFORGE_INSTALLED=1
export PYWEBVIEW_GUI=gtk
exec "$here/.venv/bin/python" "$here/app.py" --port 0 "$@"
"""
WINDOWS_LAUNCHER = """@echo off
setlocal DisableDelayedExpansion
set "PORTFOLIOFORGE_INSTALLED=1"
set "PYWEBVIEW_GUI=edgechromium"
"%~dp0.venv\\Scripts\\python.exe" "%~dp0app.py" --port 0 %*
exit /b %errorlevel%
"""


def read_allowed(name: str) -> bytes:
    relative = Path(name)
    if any((ROOT / path).is_symlink() for path in (relative, *relative.parents)):
        raise RuntimeError(f"Symlink not allowed in installer input: {name}")
    path = ROOT / relative
    if not path.is_file():
        raise RuntimeError(f"Missing regular file: {name}")
    return path.read_bytes()


def create_payload(path: Path) -> None:
    requirements = set(read_allowed("requirements.txt").decode().splitlines())
    if not set(RUNTIME) <= requirements:
        raise RuntimeError("Runtime requirements changed; update installer pins.")
    files = {name: read_allowed(name) for name in FILES}
    files["requirements-runtime.txt"] = ("\n".join(RUNTIME) + "\n").encode()
    files["portfolioforge"] = LINUX_LAUNCHER.encode()
    files["PortfolioForge.cmd"] = WINDOWS_LAUNCHER.replace("\n", "\r\n").encode()
    manifest = {"version": VERSION, "files": {
        name: hashlib.sha256(content).hexdigest() for name, content in files.items()
    }}
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("__main__.py", read_allowed("packaging/install.py"))
        archive.writestr("manifest.json", json.dumps(manifest, sort_keys=True))
        for name, content in files.items():
            archive.writestr("payload/" + name, content)


def create_source_archive(path: Path) -> None:
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in SOURCE_FILES:
            archive.writestr("PortfolioForge/" + name, read_allowed(name))


def build(output: Path) -> None:
    # Never overwrite previously assembled candidates.
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix="pf-release-build-") as tmp:
        stage = Path(tmp)
        create_payload(stage / "payload.pyz")
        (stage / "bootstrap.go").write_bytes(read_allowed("packaging/bootstrap.go"))
        env = {**os.environ, "GO111MODULE": "off", "GOTOOLCHAIN": "local",
               "GOPROXY": "off", "CGO_ENABLED": "0", "GOARCH": "amd64"}
        env.pop("GOFLAGS", None)
        binaries = []
        for platform, suffix in (("linux", "linux-x86_64.run"), ("windows", "windows-x64-setup.exe")):
            name = f"PortfolioForge-{VERSION}-{suffix}"
            binary = stage / name
            subprocess.run(["go", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w",
                            "-o", str(binary), "bootstrap.go"],
                           cwd=stage, env={**env, "GOOS": platform}, check=True)
            binaries.append(binary)
        source = stage / f"PortfolioForge-{VERSION}-source.zip"
        create_source_archive(source)
        binaries.append(source)
        output.mkdir(mode=0o700)
        for binary in binaries:
            shutil.copyfile(binary, output / binary.name)
            if binary.suffix == ".run":
                (output / binary.name).chmod(0o755)
        sums = "\n".join(f"{hashlib.sha256(b.read_bytes()).hexdigest()}  {b.name}" for b in binaries)
        (output / "SHA256SUMS.txt").write_text(sums + "\n", encoding="ascii")
        for name in ("README.md", "CHANGELOG.md"):
            (output / name).write_bytes(read_allowed(name))
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "release-candidates" / VERSION)
    build(parser.parse_args().output.resolve())
