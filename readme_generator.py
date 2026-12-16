"""Генератор красивого README.md с бейджами Shields.io и инструкцией по установке.

Сформированный файл сохраняется в выбранную пользователем папку проекта.
"""

from __future__ import annotations

from pathlib import Path
import re
from project_scan import open_project_entry, ScanFailure

MAX_README_BYTES = 2 * 1024 * 1024


def generate_readme_content(
    project_name: str,
    description: str,
    tech_stack: str,
    demo_link: str,
    private: bool = False,
) -> str:
    """Генерирует содержимое README.md на основе введённых данных.

    Args:
        project_name: Название проекта — становится заголовком README.
        description: Краткое описание проекта.
        tech_stack: Стек технологий (строка, разделение запятыми).
        demo_link: Ссылка на демо (может быть пустой).
        private: Приватный репозиторий или нет (для бейджа).

    Returns:
        Содержимое README.md в виде строки.
    """
    visibility = "Приватный" if private else "Публичный"
    technologies = [t.strip() for t in tech_stack.replace(";", ",").split(",") if t.strip()]

    # Бейджи Shields.io
    badges = (
        "![Python](https://img.shields.io/badge/Python-3.11%2B-blue?logo=python)\n"
        "![FastAPI](https://img.shields.io/badge/FastAPI-0.111.0-009688?logo=fastapi)\n"
        "![pywebview](https://img.shields.io/badge/pywebview-Desktop-2C2C2C?logo=python)\n"
    )
    visibility_badge = (
        "![Private](https://img.shields.io/badge/Visibility-Private-red)"
        if private
        else "![Public](https://img.shields.io/badge/Visibility-Public-green)"
    )
    badges += visibility_badge + "\n"
    for tech in technologies:
        badge_url = f"https://img.shields.io/badge/{tech}-used-green"
        badges += f"![{tech}]({badge_url})\n"

    demo_section = ""
    if demo_link:
        demo_section = f"""## 🚀 Демо

Посмотреть работу проекта можно по ссылке: [{demo_link}]({demo_link})

"""

    quote_line = f"> {description}" if description else ""
    techs_line = ", ".join(technologies) if technologies else "Не указан"

    sections: list[str | None] = [
        f"# {project_name}",
        "",
        badges,
        "",
        quote_line,
        "",
        "## 📖 Описание",
        "",
        description or "Описание не добавлено.",
        "",
        demo_section,
        "## 🛠 Стек технологий",
        "",
        techs_line,
        "",
        "## 🔒 Видимость",
        "",
        visibility,
        "",
        "## 📦 Установка",
        "",
        "```bash",
        "# Клонируйте репозиторий",
        f"git clone https://github.com/USERNAME/{project_name}.git",
        f"cd {project_name}",
        "",
        "# Создайте виртуальное окружение",
        "python -m venv venv",
        "",
        "# Активируйте окружение",
        "# Windows:",
        "venv\\Scripts\\activate",
        "",
        "# macOS / Linux:",
        "source venv/bin/activate",
        "",
        "# Установите зависимости",
        "pip install -r requirements.txt",
        "```",
        "",
        "## 🚀 Быстрый старт",
        "",
        "```bash",
        "# Запуск зависит от типа проекта",
        "python app.py  # или ваш entry point",
        "```",
        "",
        "## 🤝 Вклад",
        "",
        "Pull request'ы приветствуются! Перед большими изменениями, пожалуйста,",
        "откройте issue для обсуждения.",
        "",
        "## 📄 Лицензия",
        "",
        "Этот проект распространяется под лицензией MIT.",
        "",
        "---",
        "*README сгенерирован автоматически с помощью PortfolioForge*",
    ]

    return "\n".join(line for line in sections if line is not None)


def generate_readme(
    project_name: str,
    description: str,
    tech_stack: str,
    demo_link: str,
    output_path: Path,
    private: bool = False,
) -> Path:
    """Создаёт файл README.md на основе введённых пользователем данных.

    Args:
        project_name: Название проекта — становится заголовком README.
        description: Краткое описание проекта.
        tech_stack: Стек технологий (строка, разделение запятыми).
        demo_link: Ссылка на демо (может быть пустой).
        output_path: Папка, в которую сохранить README.md.
        private: Приватный репозиторий или нет.

    Returns:
        Путь к созданному файлу README.md.
    """
    content = generate_readme_content(
        project_name, description, tech_stack, demo_link, private
    )
    readme_path = output_path / "README.md"
    readme_path.write_text(content, encoding="utf-8")
    return readme_path


def load_existing_readme(folder_path: str) -> str | None:
    """Загружает существующий README.md из папки проекта, если он есть.

    Args:
        folder_path: Путь к папке с проектом.

    Returns:
        Содержимое README.md в виде строки, или None, если файла нет.
    """
    try:
        root = Path(folder_path).resolve(strict=True)
        for name in ("README.md", "Readme.md", "readme.md"):
            try:
                with open_project_entry(root, Path(name)) as (info, stream, linked):
                    if linked or info.st_size > MAX_README_BYTES:
                        return None
                    data = stream.read(MAX_README_BYTES + 1)
                    return data.decode("utf-8-sig") if len(data) <= MAX_README_BYTES else None
            except FileNotFoundError:
                continue
    except (OSError, ValueError, UnicodeError, ScanFailure):
        return None
    return None


def extract_readme_metadata(content: str) -> dict[str, str]:
    """Conservative Markdown section extraction; never execute HTML or code."""
    sections = {"intro": [], "description": [], "tech_stack": []}
    section = "intro"
    fence = None
    in_comment = False
    aliases = {
        "описание": "description", "о проекте": "description", "description": "description",
        "about": "description", "overview": "description", "project description": "description",
        "стек технологий": "tech_stack", "технологии": "tech_stack", "стек": "tech_stack",
        "tech stack": "tech_stack", "technology stack": "tech_stack", "technologies": "tech_stack",
        "stack": "tech_stack", "технологический стек": "tech_stack",
    }
    for raw in content.splitlines():
        line = raw.strip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.startswith("<!--"):
            in_comment = "-->" not in line
            continue
        marker = re.match(r"^(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
            continue
        if fence or raw.startswith(("    ", "\t")):
            continue
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*$", line)
        if heading:
            title = re.sub(r"^[^\w]+", "", heading[1]).strip().casefold()
            section = aliases.get(title, "intro" if section == "intro" and line.startswith("# ") else None)
            continue
        if section not in sections or not line or line.startswith(("![", "[![", "<", "|", "---", "***", "___")):
            continue
        line = re.sub(r"^>\s*", "", line)
        if section == "tech_stack":
            line = re.sub(r"^(?:[-*+]\s+|\d+\.\s+)", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line).strip()
        line = line.replace("**", "").replace("`", "").strip()
        if line and line.casefold().rstrip(".") not in {"не указан", "описание не добавлено", "not specified", "n/a"}:
            sections[section].append(line)
    description = "\n".join(sections["description"] or sections["intro"][:1])[:4096]
    stack = ", ".join(sections["tech_stack"])[:2048]
    return {"description": description, "tech_stack": stack}
