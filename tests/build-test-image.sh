#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# Explicit temporary context, independent of Docker ignore-file handling.
python3 - <<'PY'
import shutil
import subprocess
import tempfile
from pathlib import Path

root = Path.cwd()
files = [
    Path(name) for name in (
        "Dockerfile.test", "requirements.txt", "app.py", "github_manager.py",
        "readme_generator.py", "changelog_generator.py", "local_output.py", "project_templates.py", "update_checker.py", "merge_engine.py", "account_store.py", "git_sync.py", "project_scan.py", "static/icon.png",
        "static/script.js", "static/i18n.js", "static/style.css", "templates/index.html",
    )
]
for pattern in ("tests/*.py", "static/vendor/*.js", "static/vendor/*.md",
                "static/vendor/*.LICENSE", "static/vendor/*.LICENSE-MPL"):
    files.extend(sorted(root.glob(pattern)))
if (root / "forge_dispatch.py").is_file() and (root / "tests/test_forge_dispatch.py").is_file():
    files.append(Path("forge_dispatch.py"))
else:
    files = [p for p in files if p != Path("tests/test_forge_dispatch.py") and p != root / "tests/test_forge_dispatch.py"]
files = [p.relative_to(root) if p.is_absolute() else p for p in files]
for path in files:
    if any((root / parent).is_symlink() for parent in (path, *path.parents)):
        raise SystemExit(f"Symlink is not allowed in build context: {path}")
    if not (root / path).is_file():
        raise SystemExit(f"Expected regular file: {path}")
with tempfile.TemporaryDirectory(prefix="portfolioforge-build-") as directory:
    context = Path(directory)
    for path in files:
        target = context / ("Dockerfile" if path == Path("Dockerfile.test") else path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / path, target)
    subprocess.run(["docker", "build", "-t", "portfolioforge-linux-tests:local", str(context)], check=True)
PY
