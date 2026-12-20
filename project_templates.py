"""Deterministic starter files, generated without external services."""
from __future__ import annotations

import re
import unicodedata
from project_scan import scan_project, _secret_kind, _KEY, _PLACEHOLDER

NAMES = ("README.md", ".gitignore", "LICENSE", "CONTRIBUTING.md", "CHANGELOG.md")
_INLINE_ASSIGNMENT = re.compile(rb"(?i)(?<![A-Za-z0-9_])" + _KEY +
                               rb"[ \t]{0,32}[:=][ \t]{0,32}([A-Za-z0-9_./+!@%~$-]{8,256})")
STACKS = {
    "universal": ("Универсальный", ""),
    "python": ("Python", "__pycache__/\n*.py[cod]\n.venv/\nvenv/\n.pytest_cache/\n.mypy_cache/\n"),
    "javascript": ("JavaScript / TypeScript", "node_modules/\n.next/\n.vite/\ncoverage/\n"),
    "rust": ("Rust", "target/\n"),
}
MIT = """MIT License

Copyright (c) {year} {holder}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
ZERO_BSD = """Copyright (C) {year} {holder}

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
"""


class TemplateError(ValueError):
    pass


def generate_templates(data):
    required = {"folder", "stack", "name", "version", "license", "holder", "year", "files"}
    if not isinstance(data, dict) or set(data) != required:
        raise TemplateError("Некорректные поля шаблона.")
    for key in required - {"files"}:
        value = data[key]
        if not isinstance(value, str) or len(value) > (4096 if key == "folder" else 200) or any(
                unicodedata.category(c).startswith("C") for c in value):
            raise TemplateError("Некорректные поля шаблона.")
        raw = value.encode("utf-8")
        if key != "folder" and (_secret_kind(raw) or any(
                not _PLACEHOLDER.match(match.group(1)) for match in _INLINE_ASSIGNMENT.finditer(raw))):
            raise TemplateError("Шаблон содержит потенциально небезопасные данные.")
    files = data["files"]
    if not isinstance(files, list) or not files or len(files) > len(NAMES) or any(
            not isinstance(name, str) or name not in NAMES for name in files) or len(set(files)) != len(files):
        raise TemplateError("Выберите файлы из списка.")
    if data["stack"] not in STACKS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", data["name"]):
        raise TemplateError("Укажите название проекта и стек.")
    version = data["version"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", version) or ".." in version:
        raise TemplateError("Укажите корректную версию.")
    if data["license"] not in {"", "MIT", "0BSD"}:
        raise TemplateError("Неизвестная лицензия.")
    if "LICENSE" in files and (not data["license"] or not data["holder"].strip() or
                               not re.fullmatch(r"[0-9]{4}", data["year"])):
        raise TemplateError("Для LICENSE явно выберите лицензию, правообладателя и год.")
    stack, ignores = STACKS[data["stack"]]
    license_text = ("MIT" if data["license"] == "MIT" else "0BSD") if "LICENSE" in files else "Уточните лицензию проекта."
    generated = {
        "README.md": f"# {data['name']}\n\n## Описание\n\nОпишите назначение проекта.\n\n## Стек\n\n{stack}\n\n## Установка и запуск\n\nДобавьте проверенные команды установки и запуска.\n\n## Лицензия\n\n{license_text}\n",
        ".gitignore": "# Local configuration and build output\n.env\n.env.*\n!.env.example\n*.log\n.DS_Store\nThumbs.db\n.idea/\n.vscode/\nbuild/\ndist/\n" + ignores,
        "CONTRIBUTING.md": "# Участие в проекте\n\nОпишите задачу в Issue, согласуйте изменения, создайте отдельную ветку, проверьте тесты и откройте Pull Request. Не добавляйте секреты и персональные данные.\n",
        "CHANGELOG.md": f"---\n\n## {version} — Release Notes / Заметки к выпуску\n\n---\n\n### 🇷🇺 Русский\n\n#### ✨ Новое\n\n—\n\n#### 🐛 Исправления багов\n\n—\n\n#### 🔒 Безопасность\n\n—\n\n---\n\n### 🇬🇧 English\n\n#### ✨ New Features\n\n—\n\n#### 🐛 Bug Fixes\n\n—\n\n#### 🔒 Security\n\n—\n\n---\n",
    }
    if "LICENSE" in files:
        generated["LICENSE"] = (MIT if data["license"] == "MIT" else ZERO_BSD).format(
            year=data["year"], holder=data["holder"].strip())
    result = {name: generated[name] for name in NAMES if name in files}
    errors, _ = scan_project(None, result.values())
    if errors:
        raise TemplateError("Шаблон содержит потенциально небезопасные данные.")
    return result
