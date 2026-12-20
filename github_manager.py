"""Менеджер работы с GitHub API через PyGithub.

Инкапсулирует весь сценарий публикации проекта:
  * проверка и валидация GITHUB_TOKEN;
  * создание публичного репозитория;
  * локальная инициализация Git, коммит и пуш;
  * апдейт существующего репозитория.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

from dotenv import load_dotenv, set_key
from github import (
    BadCredentialsException,
    Github,
    GithubException,
    RateLimitExceededException,
)
from project_scan import (ScanFailure, Report, MAX_FILES, _git as scan_git,
                          _safe_label, _secret_kind, open_project_entry, scan_project, scan_revision)
import merge_engine

logger = logging.getLogger("portfolioforge.github")


class GitPushError(RuntimeError):
    """Безопасное сообщение об ошибке отправки для интерфейса."""


class GitMergeBlocked(GitPushError):
    def __init__(self, message, conflicts=None):
        super().__init__(message)
        self.conflicts = conflicts or []


class PublicationCancelled(Exception):
    """Cooperative cancellation before any remote mutation."""


class ReleaseConflictError(RuntimeError):
    """A tag or release already exists; no implicit replacement."""


class RepositorySettingsError(RuntimeError):
    """Safe, user-visible repository settings error."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class GitPushConflictError(GitPushError):
    """Исключение при конфликте пуша — на удалённом репозитории есть изменения,
    которых нет локально. Требует решения пользователем: слить или перезаписать."""
    def __init__(self, message: str, expected_remote_oid: str | None = None):
        super().__init__(message)
        self.expected_remote_oid = expected_remote_oid


def is_git_oid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value) is not None


# Таймаут на любую git-команду (сек). 5 минут достаточно для инициализации,
# коммита и большинства пушей; длительный пуш по медленному каналу прервётся.
GIT_TIMEOUT_SECONDS = 300


def _safe_github_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Выполняет вызов GitHub API, безопасно обрабатывая не-ASCII символы.

    GitHub API ожидает latin-1 совместимые строки; при передаче кириллицы
    PyGithub может упасть с UnicodeEncodeError. В этом случае повторяем вызов
    с очищенным описанием.
    """
    try:
        return fn(*args, **kwargs)
    except UnicodeEncodeError:
        # Убираем не-ASCII символы из аргументов и пробуем ещё раз
        cleaned_kwargs: dict[str, Any] = {}
        for key, value in kwargs.items():
            if isinstance(value, str):
                cleaned_kwargs[key] = value.encode("ascii", errors="ignore").decode("ascii")
            else:
                cleaned_kwargs[key] = value
        cleaned_args = [
            a.encode("ascii", errors="ignore").decode("ascii") if isinstance(a, str) else a
            for a in args
        ]
        return fn(*cleaned_args, **cleaned_kwargs)



class GitHubManager:
    """Создаёт репозиторий на GitHub и отправляет в него проект из локальной папки."""

    managed_account = False

    def __init__(self, env_path: str | Path = ".env", *, token: str | None = None) -> None:
        """Загружает токен из .env и инициализирует клиент PyGithub.

        Args:
            env_path: Путь к файлу .env относительно рабочей директории приложения.
        """
        self.env_path = Path(env_path).resolve()
        if token is None:
            load_dotenv(self.env_path)
        self.token: str | None = os.getenv("GITHUB_TOKEN") if token is None else token
        # Older launchers copied this literal prompt from .env.example on first run.
        if token is None and self.token == 'ghp_ваш_токен_здесь':
            self.token = None
        self.github: Github | None = Github(self.token) if self.token else None
        self.managed_account = False
        self.last_repo_url: str | None = None
        self.last_repo_full_name: str | None = None

    # ------------------------------------------------------------------ #
    # Публичные методы
    # ------------------------------------------------------------------ #

    def validate_token(self, token: Optional[str] = None) -> Tuple[bool, str]:
        """Проверяет работоспособность GitHub-токена.

        Args:
            token: Токен для проверки. Если не передан — используется из .env.

        Returns:
            (успех, сообщение). При успехе message содержит логин пользователя.
        """
        token = token or self.token
        if not token:
            return False, "Токен не указан."

        github = Github(token)
        try:
            user = github.get_user()
            user.login  # forces реальный запрос к API — валидирует токен
            return True, f"Токен валиден. Пользователь: {user.login}"
        except BadCredentialsException:
            return False, "Неверный токен. Проверьте, что он скопирован верно и не просрочен."
        except RateLimitExceededException as exc:
            return False, "Лимит запросов GitHub API исчерпан."
        except GithubException as exc:
            return False, "Не удалось проверить токен GitHub."
        finally:
            try:
                github.close()
            except Exception:
                pass

    def save_token(self, token: str) -> None:
        """Сохраняет токен в файл .env (создаёт файл, если нет)."""
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        set_key(str(self.env_path), "GITHUB_TOKEN", token, quote_mode="never")
        # Обновляем текущее состояние экземпляра
        self.token = token
        previous = self.github
        self.github = Github(token)
        if previous is not None:
            try:
                previous.close()
            except Exception:
                pass
        # Явное сохранение в интерфейсе заменяет токен текущего процесса:
        # load_dotenv по умолчанию не обновляет уже заданную переменную.
        os.environ["GITHUB_TOKEN"] = token

    def preflight(
        self, repo_name: str, folder_path: str, branch: str = "main", *,
        description: str = "", tech_stack: str = "", demo_link: str = "",
        readme_content: str | None = None, update_if_exists: bool = False,
        force_push: bool = False, expected_remote_oid: str | None = None,
        isolated_config: bool = False,
    ) -> dict[str, Any]:
        """Локальная проверка без подготовки снимка, записи или запросов GitHub."""
        errors: list[str] = []
        warnings: list[str] = []
        invalid_force = bool(force_push) and (
            force_push is not True or update_if_exists is not True
            or not is_git_oid(expected_remote_oid)
        )
        if invalid_force:
            errors.append("Принудительная отправка требует подтверждения и SHA удалённой ветки.")
        if not isinstance(repo_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repo_name) or repo_name in {".", ".."}:
            errors.append("Укажите корректное имя репозитория (1–100 латинских букв, цифр, точек, дефисов или подчёркиваний).")
        branch_valid = isinstance(branch, str) and bool(re.fullmatch(r"[A-Za-z0-9_./-]+", branch)) and not branch.startswith("-")
        if not branch_valid:
            errors.append("Некорректное имя ветки.")
        if readme_content is not None and not isinstance(readme_content, str):
            errors.append("Содержимое README должно быть строкой.")
        if not isinstance(self.token, str) or not self.token.strip():
            errors.append("GITHUB_TOKEN не найден. Укажите токен в настройках.")

        folder = None
        if not isinstance(folder_path, str) or not folder_path.strip():
            errors.append("Выберите папку с проектом.")
        else:
            try:
                candidate = Path(folder_path).resolve(strict=True)
                if not candidate.is_dir():
                    errors.append("Выбранный путь не является папкой.")
                elif not os.access(candidate, os.R_OK | os.X_OK):
                    errors.append("Нет доступа к папке проекта. Проверьте права чтения.")
                else:
                    with os.scandir(candidate) as entries:
                        if next(entries, None) is None:
                            warnings.append("Папка проекта пуста.")
                    folder = candidate
            except FileNotFoundError:
                errors.append("Папка проекта не найдена. Выберите существующую папку.")
            except (OSError, ValueError, RuntimeError):
                errors.append("Не удалось открыть папку проекта. Проверьте путь и права доступа.")

        if shutil.which("git") is None:
            errors.append("Git не найден. Установите Git и добавьте его в PATH.")
        elif branch_valid and not invalid_force:
            try:
                root = folder if folder is not None else Path(__file__).resolve().parent
                args = ["check-ref-format", "--branch", branch]
                result = (scan_git(root, args, allowed=(0, 1, 128), report=Report(), isolated_config=True)
                          if isolated_config else self._run_git(root, args, lambda _message: None, check=False, timeout=5))
                if result.returncode != 0:
                    errors.append("Git отклонил имя ветки. Проверьте формат имени ветки.")
            except (OSError, subprocess.SubprocessError, UnicodeError, ScanFailure):
                errors.append("Не удалось выполнить проверку Git. Проверьте установку Git.")

        if not description:
            warnings.append("Не указано описание проекта.")
        if not tech_stack:
            warnings.append("Не указан стек технологий.")
        if not demo_link:
            warnings.append("Не указана ссылка на демо.")
        scan_errors, scan_warnings = scan_project(
            folder if shutil.which("git") is not None else None,
            (repo_name, branch, description, tech_stack, demo_link, readme_content),
            **({"isolated_config": True} if isolated_config else {}),
        )
        errors.extend(scan_errors)
        warnings.extend(scan_warnings)
        return {"ok": not errors, "errors": errors, "warnings": warnings}

    def create_and_push_repo(
        self,
        repo_name: str,
        description: str,
        folder_path: str,
        *,
        update_if_exists: bool = False,
        private: bool = False,
        branch: str = "main",
        progress_callback: Callable[[int, str], None] | None = None,
        cancel_event: Event | None = None,
        force_push: bool = False,
        expected_remote_oid: str | None = None,
        readme_content: str | None = None,
        before_remote_mutation: Callable[[], None] | None = None,
        review: dict | None = None,
        auto_merge: dict | None = None,
        repository: str | None = None,
    ) -> List[str]:
        """Создаёт репозиторий на GitHub и пушит в него код из папки.

        Если репозиторий с таким именем уже существует:
        * при ``update_if_exists=True`` — используется существующий репозиторий
          и код пушится в него (апдейт);
        * при ``update_if_exists=False`` — возвращается ошибка.

        Args:
            repo_name: Название репозитория.
            description: Описание репозитория.
            folder_path: Путь к папке с проектом.
            update_if_exists: Разрешить апдейт существующего репозитория.
            private: Приватный репозиторий (True) или публичный (False).
            progress_callback: Функция обратного вызова для прогресса (процент, сообщение).
            cancel_event: Событие отмены — если установлено, публикация прерывается.

        Returns:
            Список строк-лога с пошаговым описанием действий и ошибок.
        """
        logs: List[str] = []
        self.last_repo_url = self.last_repo_full_name = None
        self.publication_cancelled = False
        remote_started = False

        def log(message: str) -> None:
            logger.info(message)
            logs.append(message)

        def progress(percent: int, message: str) -> None:
            log(message)
            if progress_callback:
                progress_callback(percent, message)

        def is_cancelled() -> bool:
            return not remote_started and cancel_event is not None and cancel_event.is_set()

        def check_cancelled() -> None:
            if is_cancelled():
                log("Публикация отменена пользователем.")
                raise PublicationCancelled()

        def begin_remote() -> None:
            nonlocal remote_started
            if remote_started:
                return
            check_cancelled()
            if before_remote_mutation is not None:
                before_remote_mutation()
            remote_started = True

        try:
            if auto_merge is not None and (review is None or force_push or not update_if_exists):
                raise GitPushError("Автоматическое слияние требует подтверждённого просмотра существующей ветки.")
            if auto_merge is not None:
                merge_engine.source_root(folder_path, Report())
            check_cancelled()
            preflight = self.preflight(
                repo_name, folder_path, branch, description=description,
                readme_content=readme_content, update_if_exists=update_if_exists,
                force_push=force_push, expected_remote_oid=expected_remote_oid,
                **({"isolated_config": True} if auto_merge is not None else {}),
            )
            if not preflight["ok"]:
                raise ValueError(" ".join(preflight["errors"]))

            if not self.github:
                raise RuntimeError("Клиент PyGithub не инициализирован")

            folder = Path(folder_path).resolve()
            if not folder.is_dir():
                raise FileNotFoundError(f"Папка не найдена: {folder}")

            progress(10, "Проверка токена GitHub...")
            try:
                user = self.github.get_user()
                user.login  # валидация через реальный запрос к API
            except BadCredentialsException:
                raise ValueError(
                    "Неверный GITHUB_TOKEN. Проверьте, что токен скопирован верно и не просрочен."
                )
            except RateLimitExceededException as exc:
                raise RuntimeError(f"Лимит запросов GitHub API исчерпан: {exc}")
            progress(10, f"Токен валиден. Пользователь: {user.login}")
            check_cancelled()

            # Explicit existing target must never fall back to a same-named
            # repository owned by the active user. Organization pushes require
            # the already reviewed, exact-lease transport.
            if repository is not None:
                if (not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", repository)
                        or repository.split("/")[1].casefold() != repo_name.casefold()):
                    raise GitPushError("Целевой репозиторий не совпадает с запросом.")
                if repository.split("/")[0].casefold() != user.login.casefold() and review is None:
                    raise GitPushError("Для репозитория другого владельца подтвердите просмотр изменений.")
            lookup = (lambda: self._exact_repository(repository)) if repository is not None else (lambda: _safe_github_call(user.get_repo, repo_name))
            repo = None
            try:
                repo = lookup()
                log(f"Репозиторий '{repo.full_name}' уже найден.")
            except GithubException as exc:
                if exc.status != 404:
                    raise
                repo = None

            existing_repo = repo is not None
            if repository is not None and not existing_repo:
                raise GitPushError("Репозиторий больше не существует. Начните публикацию заново.")
            expected_identity = self._review_target(user, repo_name, repo, repository) if repository is not None else None
            if not existing_repo and force_push:
                raise ValueError("Репозиторий больше не существует. Начните публикацию заново.")
            if existing_repo and update_if_exists is not True:
                raise ValueError(
                    f"Репозиторий '{repo_name}' уже существует. "
                    "Разрешите обновление существующего репозитория."
                )
            check_cancelled()

            progress(50, "Подготовка отдельной копии проекта...")
            snapshot_info = {} if review is not None else None
            workspace = (merge_engine.publication_workspace(folder, readme_content, snapshot_info)
                         if auto_merge is not None else self._publication_workspace(
                             folder, readme_content, log, check_cancelled, snapshot_info=snapshot_info))
            with workspace as work:
                check_cancelled()
                safe_description = description.encode("ascii", errors="ignore").decode("ascii")
                reviewed_oid = None
                reviewed_target = None
                if review is not None:
                    if force_push:
                        raise GitPushError("Для выбранных файлов принудительная отправка недоступна.")
                    identity, repo_id, url = self._review_target(user, repo_name, repo, repository)
                    plan = self._review_plan(work, folder, snapshot_info, identity, repo_id, url, branch, check_cancelled,
                                             **({"auto_merge": auto_merge} if auto_merge is not None else {}))
                    if plan["stamp"] != review["stamp"]:
                        raise GitPushError("Проект или целевая ветка изменились. Повторите просмотр изменений.")
                    reviewed_oid = self._review_selection(work, plan, review["selected"], review.get("confirm_history") is True)
                    reviewed_target = plan["target"]
                    self._require_safe_revision(work, reviewed_oid, **({"isolated_config": True} if auto_merge is not None else {}))
                    check_cancelled()
                if not existing_repo:
                    begin_remote()
                    repo = _safe_github_call(
                        user.create_repo, name=repo_name, description=safe_description,
                        private=private, auto_init=False,
                    )
                    log(f"Репозиторий создан: {repo.html_url}")
                else:
                    log(f"Использую существующий репозиторий: {repo.html_url}")
                check_cancelled()
                progress(90, f"Отправка кода на GitHub (ветка {branch})...")
                if reviewed_oid is not None:
                    confirmed_repo = self._exact_repository(repository) if repository else user.get_repo(repo_name)
                    current_identity, current_id, reviewed_url = self._review_target(user, repo_name, confirmed_repo, repository)
                    if current_identity != identity or current_id != (repo_id if existing_repo else repo.id):
                        raise GitPushError("Репозиторий изменился. Повторите просмотр.")
                    self._push_reviewed(work, reviewed_url, branch, reviewed_oid, reviewed_target, check_cancelled, begin_remote)
                else:
                    push_url = repo.clone_url
                    if expected_identity is not None or self.managed_account:
                        confirmed_repo = self._exact_repository(repository) if repository else user.get_repo(repo_name)
                        confirmed_identity = self._review_target(user, repo_name, confirmed_repo, repository)
                        initial_identity = expected_identity or self._review_target(user, repo_name, repo, repository)
                        if confirmed_identity != initial_identity:
                            raise GitPushError("Репозиторий изменился. Повторите просмотр.")
                        push_url = confirmed_identity[2]
                    self._push_snapshot(
                        work, push_url, branch, existing_repo,
                        expected_remote_oid if force_push else None,
                        hashlib.sha256(os.fsencode(os.path.normcase(str(folder)))).hexdigest(),
                        log, check_cancelled, begin_remote,
                    )
                # The integrated revision can introduce a secret even when the
                # initial snapshot is clean. Do not edit the remote repository
                # until its final content gate and push have succeeded.
                if existing_repo and description:
                    try:
                        if review is None and expected_identity is None and not self.managed_account:
                            _safe_github_call(repo.edit, description=safe_description)
                        else:
                            confirmed = self._exact_repository(repository) if repository else user.get_repo(repo_name)
                            confirmed_identity, confirmed_id, _ = self._review_target(user, repo_name, confirmed, repository)
                            prior_identity, prior_id = (identity, repo_id) if review is not None else (expected_identity or self._review_target(user, repo_name, repo, repository))[:2]
                            if confirmed_identity != prior_identity or confirmed_id != prior_id:
                                raise GitPushError("Репозиторий изменился.")
                            self._write_repository_settings(prior_identity, "PATCH", {"description": safe_description})
                    except (GithubException, RepositorySettingsError, GitPushError, OSError):
                        log("Не удалось обновить описание репозитория.")

            progress(100, f"Готово! Проект опубликован: {repo.html_url}")
            log(f"Готово! Проект опубликован: {repo.html_url}")
            self.last_repo_url = repo.html_url
            self.last_repo_full_name = repo.full_name
            return logs

        except PublicationCancelled:
            self.publication_cancelled = True
            log("Публикация отменена пользователем.")
            return logs

        except merge_engine.MergeError as exc:
            raise GitPushError(str(exc)) from None

        except (OSError, subprocess.SubprocessError, UnicodeError):
            # Raw filesystem/Git diagnostics may include names or filter output
            # from a tree that changed after preflight.
            error = GitPushError("Не удалось безопасно подготовить или отправить проект. Проверьте доступ и состояние Git.")
            log(f"ОШИБКА: {error}")
            raise error from None
        except Exception as exc:
            # Remote exceptions can contain request headers or server diagnostics.
            log(f"ОШИБКА: {exc}" if isinstance(exc, GitPushError) else "Ошибка публикации.")
            raise

    @contextmanager
    def _publication_workspace(self, source, readme_content, log, check_cancelled, *, snapshot_info=None):
        """В исходном дереве выполняются только операции чтения."""
        head = None
        paths = None
        quiet = lambda _message: None
        if os.path.lexists(source / ".git"):
            if self._run_git(source, ["ls-files", "--unmerged"], quiet).stdout:
                raise GitPushError("Разрешите локальные конфликты Git перед публикацией.")
            result = self._run_git(source, ["rev-parse", "--verify", "--quiet", "HEAD"], quiet, check=False)
            if result.returncode == 0:
                head = result.stdout.strip()
                if not is_git_oid(head):
                    raise GitPushError("Не удалось определить текущий коммит проекта.")
            elif result.returncode != 1:
                result.check_returncode()
            tracked = self._run_git(source, ["ls-files", "-t", "-z", "--cached"], quiet)
            if any(entry.startswith("S ") for entry in tracked.stdout.split("\0")):
                raise GitPushError("Публикация неполного рабочего дерева Git не поддерживается.")
            paths = self._run_git(source, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], quiet)
            paths = paths.stdout.split("\0")
        if snapshot_info is not None:
            snapshot_info["head"] = head
        check_cancelled()

        temp_root = Path(tempfile.gettempdir()).resolve()
        if temp_root.is_relative_to(source):
            raise GitPushError("Выберите системный временный каталог вне папки проекта.")
        temp = tempfile.TemporaryDirectory(prefix="portfolioforge-", dir=temp_root)
        try:
            work = Path(temp.name)
            init_args = ["init", "--template="]
            if head:
                init_args.append("--object-format=sha256" if len(head) == 64 else "--object-format=sha1")
            self._run_git(work, init_args, quiet)
            self._run_git(work, ["config", "--local", "core.worktree", str(work)], quiet)
            self._run_git(work, ["config", "--local", "core.hooksPath", str(work / ".git" / "disabled-hooks")], quiet)
            if head:
                self._run_git(work, ["fetch", "--no-tags", "--no-recurse-submodules", "--", str(source), head], quiet)
                self._run_git(work, ["update-ref", "HEAD", head], quiet)
                self._run_git(work, ["read-tree", head], quiet)

            if paths is None:
                for root, dirs, files in os.walk(source, followlinks=False):
                    root = Path(root)
                    if root != source and ".git" in dirs + files:
                        raise GitPushError("Публикация вложенных репозиториев не поддерживается.")
                    for name in dirs[:]:
                        path = root / name
                        if name.lower() in {".env", "venv", ".venv", "__pycache__", "$py.cache"}:
                            dirs.remove(name)
                        elif path.is_symlink():
                            dirs.remove(name)
                            files.append(name)
                        elif getattr(path.lstat(), "st_reparse_tag", 0):
                            raise GitPushError("Публикация точек соединения каталогов не поддерживается.")
                    for name in files:
                        if name in {".DS_Store", "Thumbs.db"} or name.endswith((".pyc", ".pyo", ".pyd")):
                            continue
                        check_cancelled()
                        self._copy_snapshot_file(source, work, (root / name).relative_to(source))
            else:
                for name in dict.fromkeys(filter(None, paths)):
                    check_cancelled()
                    self._copy_snapshot_file(source, work, Path(name))

            if readme_content is not None:
                readme = work / "README.md"
                if readme.is_symlink():
                    readme.unlink()
                readme.write_text(readme_content, encoding="utf-8")
            # Staging may report untrusted filenames/filter output. Keep the
            # raw output private until the content gate has accepted the snapshot.
            try:
                self._run_git(work, ["add", "-A"], quiet)
                # Файл с токеном нельзя включать даже если он уже был в индексе.
                self._run_git(work, ["rm", "-f", "--cached", "--ignore-unmatch", ":(glob,icase)**/.env"], quiet)
            except (OSError, subprocess.SubprocessError, UnicodeError):
                raise GitPushError("Не удалось подготовить безопасный снимок проекта.") from None
            check_cancelled()
            staged_changes = False
            if head:
                diff = self._run_git(work, ["diff", "--cached", "--quiet", "--exit-code", "HEAD"], quiet, check=False)
                if diff.returncode == 1:
                    staged_changes = True
                else:
                    diff.check_returncode()
            if not head or staged_changes:
                try:
                    self._run_git(work, [
                        *self._snapshot_identity(),
                        "commit", "--no-gpg-sign", "--allow-empty", "-m", "PortfolioForge snapshot",
                    ], quiet).check_returncode()
                except (OSError, subprocess.SubprocessError, UnicodeError):
                    raise GitPushError("Не удалось создать безопасный снимок проекта.") from None
            # Verify committed data, not just the earlier mutable working tree.
            # This also checks generated README, filters and inherited history.
            self._require_safe_revision(work, "HEAD")
            check_cancelled()
            yield work
        finally:
            try:
                temp.cleanup()
            except OSError:
                log(f"Ошибка очистки временной копии {temp.name}.")
                raise GitPushError("Не удалось удалить временную копию проекта. Путь указан в журнале.") from None

    @staticmethod
    def _copy_snapshot_file(source: Path, work: Path, relative: Path) -> None:
        if relative.anchor or ".." in relative.parts:
            raise GitPushError("Git вернул недопустимый путь исходного файла.")
        if any(part.lower() in {".env", ".git"} for part in relative.parts):
            return
        # Reuse the scanner's checked file handle: reopening by pathname after
        # lstat allows an ancestor to be swapped for a link to private data.
        opened = False
        try:
            with open_project_entry(source, relative) as (info, stream, link):
                opened = True
                # The workspace is private, but previously copied symlinks
                # must never become parents of later copied files.
                parent = work
                for name in relative.parts[:-1]:
                    parent = parent / name
                    try:
                        parent.mkdir()
                    except FileExistsError:
                        existing = parent.lstat()
                        if not stat.S_ISDIR(existing.st_mode) or getattr(existing, "st_reparse_tag", 0):
                            raise ScanFailure
                target = work / relative
                if link:
                    os.symlink(os.fsdecode(stream.read()), target, target_is_directory=bool(
                        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0)
                    ))
                else:
                    with target.open("xb") as output:
                        shutil.copyfileobj(stream, output)
                    os.chmod(target, stat.S_IMODE(info.st_mode) & 0o777)
        except FileNotFoundError:
            if not opened:
                return  # локальное удаление отслеживаемого файла
            raise GitPushError("Не удалось безопасно скопировать файл проекта. Проверьте ссылки и права доступа.") from None
        except (OSError, ScanFailure, ValueError):
            raise GitPushError("Не удалось безопасно скопировать файл проекта. Проверьте ссылки и права доступа.") from None

    @staticmethod
    def _require_safe_revision(work: Path, revision: str, *, isolated_config=False) -> None:
        errors, _warnings = scan_revision(work, revision, **({"isolated_config": True} if isolated_config else {}))
        if errors:
            raise GitPushError("Проверка содержимого снимка не пройдена. " + " ".join(errors))

    def _push_snapshot(self, work, url, branch, existing_repo, expected_oid, source_key, log, check_cancelled, before_remote_mutation=None):
        quiet = lambda _message: None
        ref = f"refs/heads/{branch}"
        push_args = ["push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no"]
        marker = f"PortfolioForge checkpoint {source_key}"
        target = self._remote_tip(work, url, ref, quiet, **({"reviewed": True} if self.managed_account else {})) if existing_repo and not expected_oid else None
        if expected_oid:
            push_args.append(f"--force-with-lease={ref}:{expected_oid}")
        check_cancelled()
        snapshot = self._git_oid(work, ["rev-parse", "--verify", "HEAD^{commit}"], quiet)
        if target:
            publish_oid = self._integrate_snapshot(work, target, snapshot, marker, quiet, check_cancelled)
        else:
            publish_oid = self._commit_tree(work, f"{snapshot}^{{tree}}", [snapshot], marker, quiet)
        # A remote branch can disappear after fetch; an ordinary push may then
        # recreate it. Check all reachable ancestors, including fetched ones.
        self._require_safe_revision(work, publish_oid, **({"isolated_config": True} if self.managed_account else {}))
        check_cancelled()
        if before_remote_mutation is not None:
            before_remote_mutation()
        try:
            # Remote Git errors may echo content or paths. Return a fixed
            # diagnostic with the exit code rather than raw server output.
            transport = self._run_review_git if self.managed_account else self._run_git
            transport(work, [*push_args, "--", url, f"{publish_oid}:{ref}"], lambda _message: None).check_returncode()
        except subprocess.TimeoutExpired as exc:
            raise GitPushError(
                "Git не подтвердил отправку: истекло время ожидания. Проверьте удалённую ветку перед повтором."
            ) from exc
        except subprocess.CalledProcessError as exc:
            raise GitPushError(
                f"Не удалось отправить код на GitHub (код Git: {exc.returncode}). "
                "Проверьте удалённую ветку перед повтором."
            ) from exc

    def _remote_tip(self, work, url, ref, log, *, reviewed=False):
        run = self._run_review_git if reviewed else self._run_git
        result = run(work, ["ls-remote", "--exit-code", "--refs", "--", url, ref], log, check=False)
        if result.returncode == 2:
            return None  # ls-remote --exit-code: отсутствует именно запрошенный ref
        result.check_returncode()
        oid, sep, remote_ref = result.stdout.rstrip("\n").partition("\t")
        if not sep or remote_ref != ref or not is_git_oid(oid):
            raise GitPushError("Git не вернул SHA целевой ветки.")
        fetched_ref = "refs/portfolioforge/target"
        run(work, [
            "fetch", "--no-tags", "--no-recurse-submodules", "--", url, f"{ref}:{fetched_ref}",
        ], log).check_returncode()
        fetched_oid = (merge_engine.oid(work, ["rev-parse", "--verify", f"{fetched_ref}^{{commit}}"], Report())
                       if reviewed else self._git_oid(work, ["rev-parse", "--verify", f"{fetched_ref}^{{commit}}"], log))
        if fetched_oid != oid:
            raise GitPushError("Удалённая ветка изменилась при загрузке. Проверьте её перед повтором.")
        return fetched_oid

    def _git_oid(self, work, args, log):
        result = self._run_git(work, args, log)
        result.check_returncode()
        oid = result.stdout.strip()
        if not is_git_oid(oid):
            raise GitPushError("Git не вернул ожидаемый идентификатор объекта.")
        return oid

    def _commit_tree(self, work, tree, parents, message, log):
        args = ["commit-tree", "--no-gpg-sign", tree]
        for parent in parents:
            args.extend(["-p", parent])
        try:
            return self._git_oid(work, [*self._snapshot_identity(), *args, "-m", message], log)
        except subprocess.CalledProcessError as exc:
            raise GitPushError(f"Не удалось создать коммит публикации (код Git: {exc.returncode}).") from exc

    @staticmethod
    def _snapshot_identity():
        return ["-c", "user.name=PortfolioForge", "-c", "user.email=portfolioforge@localhost"]

    def _integration_base(self, work, target, snapshot, marker, log):
        # Последний родитель контрольного коммита — исходный снимок, а не
        # объединённое дерево. Поэтому следующая публикация не удалит чужие файлы.
        marker_result = self._run_git(work, [
            "log", "--first-parent", "--format=%H", "-n", "1", f"--grep=^{marker}$", target,
        ], log)
        marker_result.check_returncode()
        checkpoint = marker_result.stdout.strip()
        if checkpoint:
            if not is_git_oid(checkpoint):
                raise GitPushError("Некорректная контрольная точка публикации.")
            result = self._run_git(work, ["rev-list", "--parents", "-n", "1", checkpoint], log)
            result.check_returncode()
            parents = result.stdout.split()
            if len(parents) not in (2, 3) or parents[0] != checkpoint or not all(map(is_git_oid, parents)):
                raise GitPushError("Некорректные родители контрольной точки публикации.")
            base = parents[-1]
        else:
            result = self._run_git(work, ["merge-base", target, snapshot], log, check=False)
            if result.returncode == 1:
                raise GitPushConflictError(
                    "У исходной и удалённой веток нет общей истории. Объедините изменения вручную.", target,
                )
            result.check_returncode()
            base = result.stdout.strip()
            if not is_git_oid(base):
                raise GitPushError("Git не вернул общий коммит исходной и удалённой веток.")

        return base, checkpoint

    def _integrate_snapshot(self, work, target, snapshot, marker, log, check_cancelled, *, base_info=None):
        base, checkpoint = base_info if base_info is not None else self._integration_base(work, target, snapshot, marker, log)
        snapshot_tree = self._git_oid(work, ["rev-parse", "--verify", f"{snapshot}^{{tree}}"], log)
        base_tree = self._git_oid(work, ["rev-parse", "--verify", f"{base}^{{tree}}"], log)
        if snapshot_tree == base_tree and checkpoint:
            return target
        if snapshot == target:
            return target
        replay = self._commit_tree(work, snapshot_tree, [base], "PortfolioForge local changes", log)
        check_cancelled()
        quiet = lambda _message: None
        self._run_git(work, ["checkout", "--detach", replay], quiet).check_returncode()
        result = self._run_git(work, [
            *self._snapshot_identity(), "-c", "rerere.enabled=false",
            "rebase", "--merge", "--no-autostash", "--no-gpg-sign",
            "--no-rebase-merges", "--no-update-refs", "--no-fork-point", "--reapply-cherry-picks",
            "--onto", target, base,
        ], quiet, check=False)
        if result.returncode:
            conflicts = self._run_git(work, ["ls-files", "--unmerged", "-z"], quiet)
            conflicts.check_returncode()
            if conflicts.stdout:
                raise GitPushConflictError(
                    "Конфликт rebase во временной копии. Исходный проект не изменён.", target,
                )
            raise GitPushError(f"Не удалось выполнить rebase (код Git: {result.returncode}).")
        check_cancelled()
        return self._commit_tree(work, "HEAD^{tree}", [target, snapshot], marker, log)

    @staticmethod
    def _review_target(user, repo_name, repo, repository=None):
        if not isinstance(user.login, str):
            raise GitPushError("Не удалось подтвердить владельца репозитория.")
        identity = (repository if repository is not None else f"{user.login}/{repo_name}").casefold()
        if (identity.split("/")[-1] != repo_name.casefold() or not re.fullmatch(r"[a-z0-9-]{1,39}/[a-z0-9_.-]{1,100}", identity)
                or repo_name in {".", ".."}):
            raise GitPushError("Не удалось подтвердить владельца и имя репозитория.")
        if repo is None:
            return identity, None, None
        url = f"https://github.com/{identity}.git"
        if (not isinstance(repo.full_name, str) or repo.full_name.casefold() != identity
                or type(repo.id) is not int or repo.id <= 0
                or not isinstance(repo.clone_url, str) or repo.clone_url.casefold() != url):
            raise GitPushError("Целевой репозиторий не совпадает с запросом.")
        return identity, repo.id, url

    @staticmethod
    def _review_tree(work, revision, report, *, isolated_config=False):
        if revision is None:
            return {}
        raw = scan_git(work, ["ls-tree", "-r", "-z", "-l", "--full-tree", revision], report=report, isolated_config=isolated_config).stdout
        entries = {}
        for line in raw.split(b"\0"):
            if not line:
                continue
            metadata, sep, path = line.partition(b"\t")
            fields = metadata.split()
            if (not sep or not path or path in entries or len(fields) != 4
                    or fields[0] not in {b"100644", b"100755", b"120000"}
                    or fields[1] != b"blob" or not is_git_oid(fields[2].decode("ascii"))
                    or not fields[3].isdigit()):
                raise ScanFailure
            entries[path] = (fields[0], fields[2], int(fields[3]))
        if len(entries) > MAX_FILES:
            raise ScanFailure
        return entries

    @staticmethod
    def _review_changed(before, after):
        return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}

    @staticmethod
    def _review_file_id(path):
        return hashlib.sha256(path).hexdigest()

    def _review_plan(self, work, source, info, identity, repo_id, url, branch, check_cancelled, *, auto_merge=None):
        quiet = lambda _message: None
        target = self._remote_tip(work, url, f"refs/heads/{branch}", quiet, reviewed=True) if url else None
        check_cancelled()
        isolated = auto_merge is not None
        read_oid = (lambda args: merge_engine.oid(work, args, Report())) if isolated else (lambda args: self._git_oid(work, args, quiet))
        snapshot = read_oid(["rev-parse", "--verify", "HEAD^{commit}"])
        marker = "PortfolioForge checkpoint " + hashlib.sha256(os.fsencode(os.path.normcase(str(source)))).hexdigest()
        base = None
        candidate = snapshot
        conflicts = []
        if auto_merge is not None:
            if not target:
                raise GitPushError("Автоматическое слияние требует существующей целевой ветки GitHub.")
            merge_engine.require_safe(work, target)
            report = Report()
            base = merge_engine.publication_base(work, target, info["head"], marker, auto_merge["allow_unrelated"], report)
            merged = merge_engine.merge_plan(work, base, snapshot, target, auto_merge["policy"], report)
            conflicts = merged["conflicts"]
            if merged["tree"] is None:
                raise GitMergeBlocked("Остались неразрешимые конфликты. Измените стратегию или исходные проекты.", conflicts)
            candidate = target if snapshot == target else merge_engine.commit_tree(
                work, merged["tree"], [target, snapshot], marker, report)
            merge_engine.require_safe(work, candidate)
        elif target:
            base_info = self._integration_base(work, target, snapshot, marker, quiet)
            base = base_info[0]
            candidate = self._integrate_snapshot(work, target, snapshot, marker, quiet, check_cancelled, base_info=base_info)
        # Check all reachable data before revealing any filenames or diff text.
        self._require_safe_revision(work, candidate, **({"isolated_config": True} if isolated else {}))
        check_cancelled()
        report = Report()
        snapshot_tree = read_oid(["rev-parse", "--verify", f"{snapshot}^{{tree}}"])
        candidate_tree = read_oid(["rev-parse", "--verify", f"{candidate}^{{tree}}"])
        if target:
            target_tree = read_oid(["rev-parse", "--verify", f"{target}^{{tree}}"])
        else:
            target_tree = scan_git(work, ["mktree"], data=b"", report=report).stdout.strip().decode("ascii")
            if not is_git_oid(target_tree):
                raise ScanFailure
        before = self._review_tree(work, target_tree, report, isolated_config=isolated)
        after = self._review_tree(work, candidate_tree, report, isolated_config=isolated)
        local = self._review_tree(work, snapshot_tree, report, isolated_config=isolated)
        baseline = self._review_tree(work, base, report, isolated_config=isolated)
        changed = self._review_changed(before, after)
        if len(changed) > MAX_FILES:
            raise ScanFailure
        head = info["head"]
        # Partial publication may not transmit unreviewed local commits.
        history_safe = head is None or bool(target and scan_git(
            work, ["merge-base", "--is-ancestor", head, target], allowed=(0, 1), report=report, isolated_config=isolated
        ).returncode == 0)
        # A merge may transform a path or incorporate a remote-only change.
        # In that case do not claim that a per-file selection is reproducible.
        partial = (history_safe and self._review_changed(baseline, local) == changed
                   and all(local.get(path) == after.get(path) for path in changed))
        history_transfer = not history_safe or bool(target and candidate != target and snapshot_tree != candidate_tree)
        if auto_merge is not None:
            partial = False
            history_transfer = True
        stamp = hashlib.sha256(json.dumps({
            "identity": identity, "repository_id": repo_id, "branch": branch,
            "target": target, "head": head, "base": base,
            "snapshot_tree": snapshot_tree, "candidate_tree": candidate_tree,
            "partial": partial, "history_transfer": history_transfer,
            "auto_merge": auto_merge, "conflicts": conflicts,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        return {"stamp": stamp, "identity": identity, "target": target,
                "target_tree": target_tree, "candidate_tree": candidate_tree,
                "snapshot": snapshot, "candidate": candidate, "marker": marker, "base": base,
                "before": before, "after": after, "local": local, "baseline": baseline,
                "changed": changed, "partial": partial, "history_transfer": history_transfer,
                "conflicts": conflicts, "isolated": isolated}

    def _review_diff(self, work, plan):
        report = Report()
        before, after = plan["before"], plan["after"]
        old, new = plan["target_tree"], plan["candidate_tree"]
        common = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
        raw = scan_git(work, [*common, "--numstat", "-z", old, new, "--"], report=report, isolated_config=plan.get("isolated", False)).stdout
        binary = {}
        for line in raw.split(b"\0"):
            if not line:
                continue
            fields = line.split(b"\t", 2)
            if len(fields) != 3 or fields[2] not in plan["changed"]:
                raise ScanFailure
            binary[fields[2]] = fields[0] == b"-" or fields[1] == b"-"
        entries = []
        remaining = 256 * 1024
        for index, path in enumerate(sorted(plan["changed"])):
            report.time_left()
            left, right = before.get(path), after.get(path)
            label = _safe_label(Path(os.fsdecode(path)))
            is_binary = binary.get(path, False)
            patch = None
            # Bound diff bytes, file count and time. Never return raw Git errors,
            # unsafe path labels, or snippets matching credential signatures.
            if (index < 100 and not is_binary and remaining > 0
                    and max(left[2] if left else 0, right[2] if right else 0) <= 32 * 1024
                    and label == os.fsdecode(path)):
                try:
                    output = scan_git(work, ["--literal-pathspecs", *common, "--unified=3",
                                            old, new, "--", os.fsdecode(path)],
                                      limit=min(64 * 1024, remaining), report=report, isolated_config=plan.get("isolated", False)).stdout
                    if not _secret_kind(output):
                        patch = output.decode("utf-8", errors="strict")
                        remaining -= len(output)
                except (ScanFailure, UnicodeError):
                    report.time_left()
            entries.append({"id": self._review_file_id(path), "path": label,
                            "status": "added" if left is None else "deleted" if right is None else "modified",
                            "old_size": left[2] if left else None, "new_size": right[2] if right else None,
                            "binary": is_binary, "diff": patch})
        return entries

    def preview_publication(self, repo_name, folder_path, branch, *, readme_content, update_if_exists, auto_merge=None, repository=None):
        if not self.github:
            raise GitPushError("Токен GitHub не задан.")
        user = self.github.get_user()
        try:
            repo = self._exact_repository(repository) if repository is not None else user.get_repo(repo_name)
        except GithubException as exc:
            if exc.status != 404:
                raise
            repo = None
        if repository is not None and repo is None:
            raise GitPushError("Репозиторий больше не существует. Начните публикацию заново.")
        if repo is not None and not update_if_exists:
            raise GitPushError("Разрешите обновление существующего репозитория.")
        identity, repo_id, url = self._review_target(user, repo_name, repo, repository)
        source = Path(folder_path).resolve(strict=True)
        quiet = lambda _message: None
        info = {}
        try:
            workspace = (merge_engine.publication_workspace(source, readme_content, info)
                         if auto_merge is not None else self._publication_workspace(
                             source, readme_content, quiet, lambda: None, snapshot_info=info))
            with workspace as work:
                plan = self._review_plan(work, source, info, identity, repo_id, url, branch, lambda: None,
                                         **({"auto_merge": auto_merge} if auto_merge is not None else {}))
                return {"stamp": plan["stamp"], "repository": identity, "target": plan["target"],
                        "partial_allowed": plan["partial"], "history_transfer": plan["history_transfer"],
                        "files": self._review_diff(work, plan),
                        **({"merge_conflicts": plan["conflicts"], "merge_base": plan["base"]} if auto_merge is not None else {})}
        except merge_engine.MergeError as exc:
            raise GitMergeBlocked(str(exc), exc.conflicts) from None
        except (ScanFailure, UnicodeError, OSError, subprocess.SubprocessError):
            raise GitPushError("Не удалось безопасно построить просмотр изменений.") from None

    def _review_selected_tree(self, work, before, after, chosen, report):
        entries = dict(before)
        for path in chosen:
            if path in after:
                entries[path] = after[path]
            else:
                entries.pop(path, None)
        scan_git(work, ["read-tree", "--empty"], report=report)
        payload = b"".join(mode + b" " + oid + b"\t" + path + b"\0"
                           for path, (mode, oid, _size) in sorted(entries.items()))
        if payload:
            scan_git(work, ["update-index", "-z", "--index-info"], data=payload, report=report)
        tree = scan_git(work, ["write-tree"], report=report).stdout.strip().decode("ascii")
        if not is_git_oid(tree) or self._review_tree(work, tree, report) != entries:
            raise GitPushError("Выбранные пути конфликтуют. Выберите совместимые файлы.")
        return tree

    def _review_selection(self, work, plan, selected, confirm_history=False):
        quiet = lambda _message: None
        try:
            ids = {self._review_file_id(path): path for path in plan["changed"]}
            if (not isinstance(selected, list) or len(set(selected)) != len(selected)
                    or any(item not in ids for item in selected)
                    or (not selected and ids)):
                raise GitPushError("Некорректный выбор файлов. Повторите просмотр.")
            if len(selected) == len(ids):
                if plan["history_transfer"] and not confirm_history:
                    raise GitPushError("Подтвердите отправку истории Git, которая не отображается в списке файлов.")
                if plan["target"]:
                    return plan["candidate"]
                return self._commit_tree(work, plan["candidate_tree"], [plan["snapshot"]], plan["marker"], quiet)
            if not plan["partial"]:
                raise GitPushError("Выборочная отправка небезопасна для этой истории или слияния. Выберите все файлы либо подготовьте отдельный проект.")
            chosen = {ids[item] for item in selected}
            report = Report()
            final_tree = self._review_selected_tree(work, plan["before"], plan["after"], chosen, report)
            local_tree = self._review_selected_tree(work, plan["baseline"], plan["local"], chosen, report)
            local = self._commit_tree(work, local_tree, [plan["base"]] if plan["base"] else [],
                                      "PortfolioForge selected snapshot", quiet)
            parents = [plan["target"], local] if plan["target"] else [local]
            return self._commit_tree(work, final_tree, parents, plan["marker"], quiet)
        except (ScanFailure, UnicodeError, OSError, subprocess.SubprocessError):
            raise GitPushError("Не удалось безопасно подготовить выбранные файлы.") from None

    def _push_reviewed(self, work, url, branch, oid, target, check_cancelled, before_remote_mutation):
        ref = f"refs/heads/{branch}"
        if target and scan_git(work, ["merge-base", "--is-ancestor", target, oid],
                               allowed=(0, 1), report=Report(), isolated_config=True).returncode != 0:
            raise GitPushError("Выборочная отправка не является fast-forward. Публикация заблокирована.")
        check_cancelled()
        before_remote_mutation()
        try:
            # The lease is an exact compare-and-swap, not permission to rewrite
            # history: the actual ancestry was checked above, or ref must be absent.
            self._run_review_git(work, ["push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
                                f"--force-with-lease={ref}:{target or ''}", "--", url, f"{oid}:{ref}"],
                          lambda _message: None).check_returncode()
        except (subprocess.SubprocessError, OSError):
            raise GitPushError("Git не подтвердил отправку выбранного снимка. Проверьте ветку и повторите просмотр.") from None

    def _run_review_git(self, folder, args, log, *, check=True, timeout=GIT_TIMEOUT_SECONDS):
        """Only canonical HTTPS, no config URL rewrites, redirects or prompt.

        Credentials are scoped to github.com in a child-only environment;
        neither command arguments nor journal contain the credential.
        """
        try:
            url = args[args.index("--") + 1]
        except (ValueError, IndexError):
            raise GitPushError("Недопустимый адрес проверки.") from None
        if (args[0] not in {"ls-remote", "fetch", "push"}
                or not re.fullmatch(r"https://github\.com/[a-z0-9-]{1,39}/[a-z0-9_.-]{1,100}\.git", url)
                or not self.token):
            raise GitPushError("Недопустимый адрес или отсутствует токен GitHub.")
        safe_keys = {
            "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMROOT", "WINDIR",
            "TEMP", "TMP", "TMPDIR", "LANG", "LANGUAGE",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
        }
        env = {key: value for key, value in os.environ.items()
               if key.upper() in safe_keys or key.upper().startswith("LC_")}
        credential = ":".join(("x-access-token", self.token))
        auth = base64.b64encode(credential.encode("utf-8")).decode("ascii")
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_0="Authorization: Basic " + auth,
                   GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https",
                   GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.devnull)
        cmd = ["git", "-c", "http.followRedirects=false", "-c", "http.sslVerify=true",
               "-c", "credential.helper=", "-c", "protocol.allow=never",
               "-c", "protocol.https.allow=always", *args]
        return subprocess.run(cmd, cwd=str(folder), capture_output=True, text=True, check=check,
                              timeout=timeout, env=env,
                              creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)

    def _profile_api(self, method, path, payload=None, *, missing=False, array=False):
        """Fixed GitHub API host; one request, bounded response, no redirects."""
        if not self.token:
            raise RepositorySettingsError("Подключите GitHub через токен.", 400)
        connection = http.client.HTTPSConnection("api.github.com", timeout=20)
        try:
            connection.request(method, path, body=None if payload is None else
                json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers={
                    "Authorization": "Bearer " + self.token,
                    "Accept": "application/vnd.github+json",
                    "Content-Type": "application/json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "PortfolioForge",
                })
            response = connection.getresponse()
            try:
                if missing and response.status == 404:
                    return None
                if response.status not in ((200, 201) if method == "PUT" else (200,)):
                    if method == "GET" and path == "/user":
                        reasons = {
                            401: "GitHub отклонил токен (401). Проверьте срок действия и не отозван ли токен.",
                            403: "GitHub запретил доступ (403). Проверьте ограничения аккаунта и лимит запросов.",
                            429: "Превышен лимит запросов GitHub (429). Повторите позже.",
                        }
                        if response.status in reasons:
                            raise RepositorySettingsError(reasons[response.status], response.status)
                        if 500 <= response.status < 600:
                            raise RepositorySettingsError("GitHub временно недоступен. Повторите позже.", 502)
                    status = response.status if response.status in (401, 403, 404, 409, 422) else 502
                    raise RepositorySettingsError("GitHub не подтвердил операцию. Обновите данные перед повтором.", status)
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise RepositorySettingsError("Ответ GitHub превышает допустимый размер.", 502)
                result = json.loads(raw)
                if not isinstance(result, list if array else dict):
                    raise ValueError
                return result
            finally:
                response.close()
        except RepositorySettingsError:
            raise
        except OSError:
            if method == "GET" and path == "/user":
                raise RepositorySettingsError("Не удалось подключиться к api.github.com. Проверьте сеть и настройки прокси.", 502) from None
            raise RepositorySettingsError("GitHub не подтвердил операцию. Обновите данные перед повтором.", 502) from None
        except (ValueError, UnicodeError, http.client.HTTPException):
            raise RepositorySettingsError("GitHub не подтвердил операцию. Обновите данные перед повтором.", 502) from None
        finally:
            connection.close()

    def profile_account(self):
        raw = self._profile_api("GET", "/user")
        login, account_id = raw.get("login"), raw.get("id")
        if (not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login)
                or type(account_id) is not int or not 0 < account_id <= 9007199254740991):
            raise RepositorySettingsError("Не удалось подтвердить аккаунт.", 502)
        result = {"login": login, "id": account_id, "url": "https://github.com/" + login}
        for key in ("name", "bio", "company", "location", "blog", "twitter_username", "created_at"):
            value = raw.get(key)
            result[key] = value[:2048] if isinstance(value, str) else None
        for key in ("public_repos", "public_gists", "followers", "following"):
            value = raw.get(key)
            result[key] = value if type(value) is int and 0 <= value <= 9007199254740991 else None
        return result

    def profile_readme(self):
        """Resolve only the authenticated user's own public login/login repository."""
        from urllib.parse import quote
        account = self.profile_account()
        login = account["login"]
        full_name = login + "/" + login
        prefix = "/repos/" + full_name
        repo = self._profile_api("GET", prefix, missing=True)
        if repo is None:
            raise RepositorySettingsError("Профильный репозиторий не найден. Создайте публичный репозиторий " + full_name + " на GitHub.", 404)
        branch, repo_id = repo.get("default_branch"), repo.get("id")
        owner = repo.get("owner")
        if (not isinstance(repo.get("full_name"), str) or repo["full_name"].casefold() != full_name.casefold()
                or not isinstance(owner, dict) or type(owner.get("id")) is not int or owner["id"] != account["id"]
                or repo.get("private") is not False or repo.get("archived") is not False
                or type(repo_id) is not int or not 0 < repo_id <= 9007199254740991
                or not isinstance(branch, str) or not branch or len(branch) > 255
                or any(ord(c) < 32 or ord(c) == 127 for c in branch)):
            raise RepositorySettingsError("Нужен собственный публичный незархивированный профильный репозиторий.", 409)
        ref = self._profile_api("GET", prefix + "/branches/" + quote(branch, safe=""))
        commit = ref.get("commit", {})
        head = commit.get("sha")
        tree = commit.get("commit", {}).get("tree", {}).get("sha")
        if ref.get("name") != branch or not is_git_oid(head) or not is_git_oid(tree):
            raise RepositorySettingsError("Не удалось подтвердить ветку профиля.", 409)
        listing = self._profile_api("GET", prefix + "/git/trees/" + tree)
        if listing.get("sha") != tree or listing.get("truncated") is not False or not isinstance(listing.get("tree"), list):
            raise RepositorySettingsError("Не удалось проверить дерево профиля.", 409)
        entries = [item for item in listing["tree"] if isinstance(item, dict) and
                   isinstance(item.get("path"), str) and item["path"].casefold() == "readme.md"]
        sha, content = None, ""
        if entries:
            if len(entries) != 1 or entries[0]["path"] != "README.md":
                raise RepositorySettingsError("Нужен файл с точным именем README.md.", 409)
            entry = entries[0]
            sha = entry.get("sha")
            if entry.get("type") != "blob" or entry.get("mode") not in ("100644", "100755") or not is_git_oid(sha):
                raise RepositorySettingsError("README.md должен быть обычным файлом, не ссылкой.", 409)
            file = self._profile_api("GET", prefix + "/contents/README.md?ref=" + head)
            if (file.get("sha") != sha or file.get("type") != "file" or file.get("path") != "README.md"
                    or file.get("encoding") != "base64" or type(file.get("size")) is not int
                    or not 0 <= file["size"] <= 262144 or not isinstance(file.get("content"), str)):
                raise RepositorySettingsError("README.md должен быть UTF-8 файлом до 256 КиБ.", 409)
            try:
                raw = base64.b64decode(file["content"].replace("\n", ""), validate=True)
                if len(raw) != file["size"] or len(raw) > 262144:
                    raise ValueError
                # Check that bytes correspond to the confirmed Git blob.
                h = hashlib.sha1 if len(sha) == 40 else hashlib.sha256
                if h(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest() != sha:
                    raise ValueError
                content = raw.decode("utf-8", "strict")
            except (ValueError, UnicodeError):
                raise RepositorySettingsError("Не удалось подтвердить содержимое README.md.", 409) from None
        identity = {"account_id": account["id"], "login": login, "repo_id": repo_id,
                    "branch": branch, "head": head, "sha": sha}
        return identity, content

    def save_profile_readme(self, expected, content):
        current, original = self.profile_readme()
        if current != expected:
            raise RepositorySettingsError("Аккаунт, ветка или README изменились. Загрузите файл заново.", 409)
        if original == content:
            return False
        raw = content.encode("utf-8")
        payload = {"message": "Update profile README", "branch": current["branch"],
                   "content": base64.b64encode(raw).decode("ascii")}
        if current["sha"] is not None:
            payload["sha"] = current["sha"]
        login = current["login"]
        result = self._profile_api("PUT", "/repos/" + login + "/" + login + "/contents/README.md", payload)
        file = result.get("content")
        if not isinstance(file, dict) or file.get("path") != "README.md" or not is_git_oid(file.get("sha")):
            raise RepositorySettingsError("Сохранение не подтверждено. Обновите README перед повтором.", 502)
        sha = file["sha"]
        digest = hashlib.sha1 if len(sha) == 40 else hashlib.sha256
        if digest(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest() != sha:
            raise RepositorySettingsError("Сохранение не подтверждено. Обновите README перед повтором.", 502)
        return True

    def browse_repositories(self, page=1):
        """One bounded page, fixed GitHub API and no untrusted URLs."""
        listing = self._profile_api("GET", f"/user/repos?per_page=50&page={page}&sort=updated", array=True)
        if len(listing) > 50:
            raise RepositorySettingsError("Ответ списка репозиториев слишком большой.", 502)
        result = []
        for repo in listing:
            if not isinstance(repo, dict):
                continue
            name = repo.get("full_name")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", name) or name.split("/")[1] in (".", ".."):
                continue
            description = repo.get("description")
            result.append({"name": name.split("/")[1], "full_name": name,
                           "url": "https://github.com/" + name,
                           "description": description[:350] if isinstance(description, str) else "",
                           "private": repo.get("private") is True})
        return {"repos": result, "more": len(listing) == 50}

    def browse_repository(self, full_name, branch="", path="", view="files"):
        """Read a branch snapshot through GitHub REST. Text only; never fetch URLs from responses."""
        from urllib.parse import quote
        prefix = "/repos/" + full_name
        repo = self._profile_api("GET", prefix)
        name = repo.get("full_name")
        repo_id = repo.get("id")
        default = repo.get("default_branch")
        if (not isinstance(name, str) or name.casefold() != full_name.casefold()
                or type(repo_id) is not int or repo_id <= 0
                or not isinstance(default, str) or not default or len(default) > 255):
            raise RepositorySettingsError("Не удалось подтвердить репозиторий.", 409)
        # Read current branch by exact name, not a mutable contents URL.
        selected = branch or default
        branches = self._profile_api("GET", prefix + "/branches?per_page=50", array=True)
        if len(branches) > 50:
            raise RepositorySettingsError("Список веток слишком большой.", 502)
        names = [item["name"] for item in branches if isinstance(item, dict) and
                 isinstance(item.get("name"), str) and 0 < len(item["name"]) <= 255]
        ref = self._profile_api("GET", prefix + "/branches/" + quote(selected, safe=""), missing=True)
        result = {"repo": {"id": repo_id, "full_name": name, "name": name.split("/")[1],
                           "description": repo["description"][:350] if isinstance(repo.get("description"), str) else "",
                           "private": repo.get("private") is True,
                           "visibility": repo.get("visibility") if repo.get("visibility") in ("private", "public", "internal") else None,
                           "language": repo["language"][:100] if isinstance(repo.get("language"), str) else None,
                           "homepage": repo["homepage"][:2048] if isinstance(repo.get("homepage"), str) else ""},
                  "branch": selected, "branches": list(dict.fromkeys([default, selected, *names])),
                  "branches_limited": len(branches) == 50, "view": view, "path": path, "head": None,
                  "items": [], "text": None, "limited": False}
        if view == "releases":
            releases = self._profile_api("GET", prefix + "/releases?per_page=50", array=True)
            result["limited"] = len(releases) >= 50
            for item in releases[:50]:
                if isinstance(item, dict) and isinstance(item.get("tag_name"), str):
                    result["items"].append({"tag": item["tag_name"][:255],
                        "title": item["name"][:350] if isinstance(item.get("name"), str) else "",
                        "published": item["published_at"][:40] if isinstance(item.get("published_at"), str) else None,
                        "draft": item.get("draft") is True, "prerelease": item.get("prerelease") is True})
            # Empty repositories can still be browsed for their releases.
            if ref is None:
                return result
        if ref is None:
            if branch or branches:
                raise RepositorySettingsError("Ветка не найдена.", 404)
            return result
        commit = ref.get("commit")
        detail = commit.get("commit") if isinstance(commit, dict) else None
        tree = detail.get("tree") if isinstance(detail, dict) else None
        head = commit.get("sha") if isinstance(commit, dict) else None
        tree_sha = tree.get("sha") if isinstance(tree, dict) else None
        if ref.get("name") != selected or not is_git_oid(head) or not is_git_oid(tree_sha):
            raise RepositorySettingsError("Не удалось подтвердить снимок ветки.", 409)
        result["head"] = head
        if view == "releases":
            return result
        if view == "commits":
            commits = self._profile_api("GET", prefix + "/commits?per_page=50&sha=" + head, array=True)
            result["limited"] = len(commits) >= 50
            for item in commits[:50]:
                detail = item.get("commit") if isinstance(item, dict) else None
                if not isinstance(detail, dict) or not is_git_oid(item.get("sha")):
                    continue
                message = detail.get("message")
                author = detail.get("author")
                result["items"].append({"sha": item["sha"], "title": message[:350] if isinstance(message, str) else "",
                    "author": author["name"][:100] if isinstance(author, dict) and isinstance(author.get("name"), str) else None})
            return result

        def entries(oid):
            listing = self._profile_api("GET", prefix + "/git/trees/" + oid)
            if listing.get("sha") != oid or listing.get("truncated") is not False or not isinstance(listing.get("tree"), list):
                raise RepositorySettingsError("Дерево репозитория не удалось подтвердить.", 409)
            if len(listing["tree"]) > 1000:
                raise RepositorySettingsError("Каталог содержит слишком много элементов.", 409)
            found = []
            seen = set()
            for item in listing["tree"]:
                if not isinstance(item, dict):
                    raise RepositorySettingsError("Некорректное дерево Git.", 409)
                filename = item.get("path")
                if (not isinstance(filename, str) or not filename or len(filename) > 255 or
                        filename in (".", "..") or "/" in filename or "\\" in filename or
                        any(ord(ch) < 32 or ord(ch) == 127 for ch in filename) or filename in seen or
                        not is_git_oid(item.get("sha"))):
                    raise RepositorySettingsError("Некорректное дерево Git.", 409)
                seen.add(filename)
                mode = item.get("mode")
                kind = ("dir" if item.get("type") == "tree" and mode == "040000" else
                        "file" if item.get("type") == "blob" and mode in ("100644", "100755") else "unsupported")
                size = item.get("size")
                found.append({"name": filename, "kind": kind, "sha": item["sha"],
                              "size": size if type(size) is int and size >= 0 else None})
            return found

        items = entries(tree_sha)
        parts = path.split("/") if path else []
        for index, part in enumerate(parts):
            entry = next((item for item in items if item["name"] == part), None)
            if entry is None:
                raise RepositorySettingsError("Путь не найден в выбранной ветке.", 404)
            if entry["kind"] == "dir":
                items = entries(entry["sha"])
                continue
            if index != len(parts)-1 or entry["kind"] != "file":
                raise RepositorySettingsError("Ссылки, подмодули и специальные файлы не открываются.", 409)
            if entry["size"] is None or entry["size"] > 262144:
                raise RepositorySettingsError("Предпросмотр доступен для файлов до 256 КиБ.", 409)
            blob = self._profile_api("GET", prefix + "/git/blobs/" + entry["sha"])
            try:
                if (blob.get("sha") != entry["sha"] or blob.get("encoding") != "base64" or
                        type(blob.get("size")) is not int or blob["size"] != entry["size"] or not isinstance(blob.get("content"), str)):
                    raise ValueError
                raw = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
                digest = hashlib.sha1 if len(entry["sha"]) == 40 else hashlib.sha256
                if len(raw) != entry["size"] or digest(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != entry["sha"] or b"\0" in raw:
                    raise ValueError
                result["text"] = raw.decode("utf-8", "strict")
            except (ValueError, UnicodeError):
                raise RepositorySettingsError("Предпросмотр доступен только для подтверждённого UTF-8 файла.", 409) from None
            return result
        result["items"] = sorted(items, key=lambda x: (x["kind"] != "dir", x["name"].casefold()))
        return result

    def _exact_repository(self, full_name: str):
        repo = self.github.get_repo(full_name)
        if not isinstance(repo.full_name, str) or repo.full_name.casefold() != full_name.casefold():
            raise RepositorySettingsError("Имя репозитория изменилось. Обновите библиотеку.")
        return repo

    @staticmethod
    def _repository_settings(repo):
        return {
            "description": repo.description or "",
            "homepage": repo.homepage or "",
            "topics": sorted(repo.get_topics()),
            "default_branch": repo.default_branch or "",
        }

    def repository_overview(self, full_name: str) -> dict:
        repo = self._exact_repository(full_name)
        settings = self._repository_settings(repo)
        warnings = []
        issues = None
        commit = None
        release = None
        try:
            # The repository open_issues_count includes pull requests.
            issues = self.github.search_issues(
                f"repo:{repo.full_name} is:issue is:open").totalCount
        except GithubException:
            warnings.append("Не удалось получить количество открытых Issues.")
        try:
            if settings["default_branch"]:
                latest = repo.get_commits(sha=settings["default_branch"])[0]
                commit = {"sha": latest.sha, "title": latest.commit.message.splitlines()[0][:240]
                          if latest.commit.message else "",
                          "date": latest.commit.committer.date.isoformat()
                          if latest.commit.committer and latest.commit.committer.date else None}
        except IndexError:
            pass
        except GithubException as exc:
            if exc.status != 409:
                warnings.append("Не удалось получить последний коммит.")
        try:
            latest = repo.get_releases()[0]
            release = {"tag": latest.tag_name, "title": latest.title or latest.tag_name,
                       "prerelease": latest.prerelease, "draft": latest.draft}
        except IndexError:
            pass
        except GithubException:
            warnings.append("Не удалось получить последний релиз.")
        permissions = repo.permissions
        return {"id": repo.id, "full_name": repo.full_name, "settings": settings,
                "visibility": repo.visibility or ("private" if repo.private else "public"),
                "language": repo.language, "stars": repo.stargazers_count,
                "forks": repo.forks_count, "open_issues": issues, "size_kib": repo.size,
                "commit": commit, "release": release, "warnings": warnings,
                "can_edit": bool(permissions and permissions.admin is True and not repo.archived)}

    def update_repository_settings(self, full_name: str, repository_id: int,
                                   expected: dict, desired: dict, confirm_default_branch: bool) -> dict:
        repo = self._exact_repository(full_name)
        if repo.id != repository_id:
            raise RepositorySettingsError("Репозиторий был заменён. Обновите обзор.")
        if not repo.permissions or repo.permissions.admin is not True or repo.archived:
            raise RepositorySettingsError("Нет прав на изменение настроек репозитория.", 403)
        current = self._repository_settings(repo)
        if current != expected:
            raise RepositorySettingsError("Настройки изменились. Обновите обзор перед сохранением.")
        changes = {key: value for key, value in desired.items() if current[key] != value}
        if "default_branch" in changes:
            if not confirm_default_branch:
                raise RepositorySettingsError("Подтвердите изменение основной ветки.", 400)
            try:
                branch = repo.get_branch(changes["default_branch"])
            except GithubException as exc:
                if exc.status == 404:
                    raise RepositorySettingsError("Выбранная ветка не существует.", 400) from None
                raise
            if branch.name != changes["default_branch"]:
                raise RepositorySettingsError("Не удалось подтвердить выбранную ветку.", 400)
        if not changes:
            return current
        topics = changes.pop("topics", None)
        # Do not retry mutations. Topics and repository metadata are separate
        # GitHub operations; if either fails, the user must refresh and reconcile.
        if changes:
            self._write_repository_settings(full_name, "PATCH", changes)
            if topics is not None:
                # Check the result of the first write and the unchanged topics
                # before making a second, independently committed mutation.
                intermediate = self._exact_repository(full_name)
                if (intermediate.id != repository_id or
                        self._repository_settings(intermediate) != {**current, **changes}):
                    raise RepositorySettingsError("Часть изменений могла сохраниться. Обновите обзор перед повтором.", 502)
        if topics is not None:
            self._write_repository_settings(full_name, "PUT", {"names": topics})
        confirmed = self._exact_repository(full_name)
        if confirmed.id != repository_id or self._repository_settings(confirmed) != desired:
            raise RepositorySettingsError("Сохранение не подтверждено. Обновите обзор и проверьте настройки.", 502)
        return desired

    def _write_repository_settings(self, full_name: str, method: str, payload: dict):
        """One bounded HTTPS mutation, no SDK-injected name, redirects or retries."""
        if (not re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", full_name)
                or full_name.split("/")[1] in {".", ".."} or not self.token):
            raise RepositorySettingsError("Некорректная цель или токен.", 400)
        if method == "PATCH" and payload and set(payload) <= {"description", "homepage", "default_branch"}:
            path = "/repos/" + full_name
        elif method == "PUT" and set(payload) == {"names"}:
            path = "/repos/" + full_name + "/topics"
        else:
            raise RepositorySettingsError("Недопустимое изменение настроек.", 400)
        connection = http.client.HTTPSConnection("api.github.com", timeout=20)
        try:
            connection.request(method, path, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "PortfolioForge",
            })
            response = connection.getresponse()
            try:
                if response.status != 200:
                    status = response.status if response.status in (403, 404, 422) else 502
                    raise RepositorySettingsError("Изменение не подтверждено; часть настроек могла сохраниться. Обновите обзор перед повтором.", status)
            finally:
                response.close()
        finally:
            connection.close()

    def delete_repo(self, full_name: str) -> Tuple[bool, str]:
        """Удаляет репозиторий с GitHub.

        Args:
            full_name: Полное имя репозитория в формате owner/repo.

        Returns:
            (успех, сообщение).
        """
        if not self.github:
            return False, "Клиент PyGithub не инициализирован"

        try:
            repo = _safe_github_call(self.github.get_repo, full_name)
            resolved = repo.full_name
            if not isinstance(resolved, str) or resolved.casefold() != full_name.casefold():
                return False, "Имя репозитория изменилось. Обновите библиотеку и подтвердите удаление заново."
            repo.delete()
            logger.info(f"Репозиторий '{full_name}' удалён с GitHub.")
            return True, f"Репозиторий '{full_name}' удалён с GitHub."
        except GithubException as exc:
            return False, "GitHub не подтвердил удаление репозитория."

    def create_release(
        self,
        tag: str,
        description: str,
        release_url: str | None = None,
        *,
        use_existing_tag: bool = False,
    ) -> Tuple[bool, str]:
        """Создаёт тег и релиз на GitHub.

        Args:
            tag: Имя тега (например, v0.1.0).
            description: Описание релиза.
            release_url: URL репозитория (для логирования).

        Returns:
            (успех, сообщение).
        """
        if not self.github:
            return False, "Клиент PyGithub не инициализирован"
        if not self.last_repo_full_name:
            return False, "Репозиторий не опубликован в этой сессии"

        try:
            repo = _safe_github_call(self.github.get_repo, self.last_repo_full_name)

            try:
                repo.get_release(tag)
            except GithubException as exc:
                if exc.status != 404:
                    raise
            else:
                raise ReleaseConflictError("Релиз с таким тегом уже существует. Откройте «Релизы», чтобы изменить его.")

            missing_tag = False
            try:
                ref = repo.get_git_ref(f"tags/{tag}")
            except GithubException as exc:
                if exc.status != 404:
                    raise
                if use_existing_tag:
                    raise ReleaseConflictError("Существующий тег не найден. Проверьте список тегов.")
                ref = repo.get_git_ref(f"heads/{repo.default_branch}")
                missing_tag = True
            else:
                if not use_existing_tag:
                    raise ReleaseConflictError("Тег уже существует. Для релиза на этом теге явно разрешите его использование или укажите новую версию.")
            if not is_git_oid(ref.object.sha):
                return False, "Не удалось подтвердить целевой Git-объект."
            if missing_tag:
                # Create only a missing tag. If another client wins this race,
                # GitHub rejects the ref creation; never silently reuse it.
                repo.create_git_ref(f"refs/tags/{tag}", ref.object.sha)
            # Do not retry a possibly successful mutation after an exception.
            repo.create_git_release(
                tag, f"Release {tag}", description or f"Выпуск {tag}",
                target_commitish=ref.object.sha,
                prerelease=bool(re.search(r"(?:^|[-.])(alpha|beta|rc)(?:[.\d-]|$)", tag, re.I)),
            )
            logger.info("Релиз создан.")
            return True, "Релиз создан."
        except ReleaseConflictError:
            raise
        except GithubException as exc:
            if exc.status in (409, 422):
                raise ReleaseConflictError("GitHub отклонил создание релиза. Проверьте существующий тег и релиз; повторная отправка не выполнена.") from None
            return False, "GitHub не подтвердил создание релиза. Тег мог быть создан; проверьте список тегов и релизов перед повтором."

    def list_publication_branches(self, name: str, *, repository=None) -> list[str]:
        """List branches of the same authenticated owner's repository as publish."""
        user = self.github.get_user()
        try:
            repo = self._exact_repository(repository) if repository is not None else user.get_repo(name)
        except GithubException as exc:
            if exc.status == 404:
                return []
            raise
        # Bound pagination. Manual entry remains available for other branches.
        from itertools import islice
        return [branch.name for branch in islice(repo.get_branches(), 500)]

    def _resolve_full_name(self, name: str) -> str:
        """Разрешает короткое имя репозитория в owner/repo.

        Если в имени уже есть слэш, возвращает как есть. Иначе получает логин
        аутентифицированного пользователя и формирует login/name.
        """
        if "/" in name:
            return name
        if not self.github:
            return name
        try:
            user = self.github.get_user()
            user.login  # forces API call
            return f"{user.login}/{name}"
        except GithubException:
            return name

    def get_tags(self, full_name: str) -> Tuple[bool, list[dict[str, str]] | str]:
        """Получает список тегов репозитория.

        Args:
            full_name: Полное имя репозитория (owner/repo) или короткое имя.

        Returns:
            (успех, список тегов или сообщение об ошибке).
        """
        if not self.github:
            return False, "Клиент PyGithub не инициализирован"

        full_name = self._resolve_full_name(full_name)
        try:
            repo = _safe_github_call(self.github.get_repo, full_name)
            tags = []
            for tag in repo.get_tags():
                tags.append({
                    "name": tag.name,
                    "sha": tag.commit.sha if tag.commit else "",
                })
            logger.info(f"Получено {len(tags)} тегов для {full_name}.")
            return True, tags
        except GithubException as exc:
            return False, "Не удалось получить теги GitHub. Проверьте репозиторий и доступ."

    def get_release(self, full_name: str, tag: str) -> Tuple[bool, dict[str, str] | str]:
        """Получает информацию о релизе по тегу.

        Args:
            full_name: Полное имя репозитория (owner/repo) или короткое имя.
            tag: Имя тега релиза.

        Returns:
            (успех, данные релиза или сообщение об ошибке).
        """
        if not self.github:
            return False, "Клиент PyGithub не инициализирован"

        full_name = self._resolve_full_name(full_name)
        try:
            repo = _safe_github_call(self.github.get_repo, full_name)
            release = _safe_github_call(repo.get_release, tag)
            return True, {
                "tag_name": release.tag_name,
                "name": release.title or release.tag_name,
                "body": release.body or "",
                "html_url": release.html_url,
                "published_at": str(release.published_at) if release.published_at else "",
                "assets": [
                    {"id": a.id, "name": a.name, "url": a.browser_download_url, "size": a.size}
                    for a in release.get_assets()
                ],
            }
        except GithubException as exc:
            if exc.status == 404:
                return False, "Релиз не найден. Если тег существует, можно создать релиз на нём."
            return False, "Не удалось получить релиз GitHub."

    def update_release_body(
        self,
        full_name: str,
        tag: str,
        body: str,
    ) -> Tuple[bool, str]:
        """Обновляет описание (ChangeLog) существующего релиза.

        Args:
            full_name: Полное имя репозитория (owner/repo) или короткое имя.
            tag: Имя тега релиза.
            body: Новый текст описания в формате Markdown.

        Returns:
            (успех, сообщение).
        """
        if not self.github:
            return False, "Клиент PyGithub не инициализирован"

        full_name = self._resolve_full_name(full_name)
        try:
            repo = _safe_github_call(self.github.get_repo, full_name)
            release = _safe_github_call(repo.get_release, tag)
            if not isinstance(repo.full_name, str) or repo.full_name.casefold() != full_name.casefold():
                return False, "Имя репозитория изменилось. Обновите список релизов."
            if release.tag_name != tag:
                return False, "Тег релиза изменился. Обновите список."
            # PyGithub 2.1.1 exposes update_release, not edit. Pass the
            # existing metadata explicitly: defaults would clear beta/draft.
            updated = release.update_release(
                name=release.title or "", message=body,
                draft=release.draft, prerelease=release.prerelease,
                tag_name=tag,
            )
            if updated.tag_name != tag or (updated.body or "") != body:
                return False, "Сохранение ChangeLog не подтверждено. Проверьте релиз."
            logger.info(f"Описание релиза '{tag}' обновлено в {full_name}.")
            return True, f"ChangeLog релиза '{tag}' обновлён."
        except GithubException as exc:
            if exc.status in (401, 403):
                return False, "GitHub отказал в доступе. Проверьте токен и права на изменение релиза."
            if exc.status == 404:
                return False, "Релиз не найден или недоступен. Обновите список."
            if exc.status == 422:
                return False, "GitHub отклонил изменение описания релиза."
            return False, "GitHub не подтвердил сохранение ChangeLog. Проверьте релиз."

    def upload_release_asset(
        self,
        full_name: str,
        tag: str,
        file_path: str,
        asset_name: str | None = None,
    ) -> Tuple[bool, str]:
        """Загружает файл (asset) на существующий релиз.

        Args:
            full_name: Полное имя репозитория (owner/repo) или короткое имя.
            tag: Имя тега релиза.
            file_path: Локальный путь к файлу.
            asset_name: Имя для отображения на GitHub (по умолчанию имя файла).

        Returns:
            (успех, сообщение).
        """
        if not self.github:
            return False, "Клиент PyGithub не инициализирован"

        full_name = self._resolve_full_name(full_name)
        path = Path(file_path)
        if not path.is_file():
            return False, f"Файл не найден: {path}"

        try:
            repo = _safe_github_call(self.github.get_repo, full_name)
            if not isinstance(repo.full_name, str) or repo.full_name.casefold() != full_name.casefold():
                return False, "Имя репозитория изменилось. Обновите список релизов."
            release = _safe_github_call(repo.get_release, tag)
            if release.tag_name != tag:
                return False, "Тег релиза изменился. Обновите список."
            name = asset_name or path.name
            import mimetypes
            content_type, _ = mimetypes.guess_type(name)
            content_type = content_type or "application/octet-stream"
            release.upload_asset(
                str(path),
                content_type=content_type,
                name=name,
            )
            logger.info(f"Файл '{name}' загружен на релиз '{tag}' в {full_name}.")
            return True, f"Файл '{name}' загружен на релиз '{tag}'."
        except GithubException as exc:
            return False, "GitHub не подтвердил загрузку файла."

    def delete_release_asset(self, full_name: str, tag: str, asset_id: int, name: str) -> Tuple[bool, str]:
        if not self.github:
            return False, "Клиент GitHub не инициализирован."
        try:
            repo = self.github.get_repo(full_name)
            if not isinstance(repo.full_name, str) or repo.full_name.casefold() != full_name.casefold():
                return False, "Имя репозитория изменилось. Обновите список релизов."
            release = repo.get_release(tag)
            if release.tag_name != tag:
                return False, "Тег релиза изменился. Обновите список."
            for asset in release.get_assets():
                if asset.id == asset_id:
                    if asset.name != name:
                        return False, "Имя файла изменилось. Подтвердите удаление заново."
                    if asset.delete_asset() is not True:
                        return False, "Удаление не подтверждено. Обновите список файлов."
                    return True, "Файл удалён."
            return False, "Файл не найден в выбранном релизе. Обновите список."
        except GithubException:
            return False, "Удаление не подтверждено. Обновите список файлов."

    def _run_git(
        self,
        folder: Path,
        args: List[str],
        log,
        *,
        check: bool = True,
        timeout: float = GIT_TIMEOUT_SECONDS,
    ) -> subprocess.CompletedProcess:
        """Выполняет git-команду в папке проекта и логирует её вывод.

        При превышении таймаута команда прерывается и логируется как ошибка,
        чтобы приложение не висело бесконечно (например, на git push без сети).
        На Windows скрывает всплывающее консольное окно git.
        """
        cmd = ["git"] + args
        log(f"$ {' '.join(cmd)}")
        # Эти переменные могут направить запись из временной копии в исходный Git.
        local_env = {
            "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_NAMESPACE", "GIT_SHALLOW_FILE", "GIT_QUARANTINE_PATH", "GIT_PREFIX",
            "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
        }
        env = {key: value for key, value in os.environ.items() if key.upper() not in local_env | {"GITHUB_TOKEN", "GH_TOKEN"}}
        if self.managed_account:
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.devnull)
        nul_output = args[0] == "ls-files" and "-z" in args
        # На Windows скрываем консольное окно git, иначе оно мигает при каждой команде.
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            result = subprocess.run(
                cmd,
                cwd=str(folder),
                capture_output=True,
                text=not nul_output,
                check=check,
                timeout=timeout,
                creationflags=creationflags,
                env=env,
            )
            if nul_output:
                result.stdout = os.fsdecode(result.stdout)
                result.stderr = os.fsdecode(result.stderr)
                return result
            if result.stdout.strip():
                log(result.stdout.strip())
            if result.stderr.strip():
                log(result.stderr.strip())
            return result
        except subprocess.TimeoutExpired as exc:
            log(f"Таймаут git-команды ({timeout}с): {' '.join(cmd)}")
            if exc.stdout:
                log(exc.stdout.strip())
            if exc.stderr:
                log(exc.stderr.strip())
            raise
        except subprocess.CalledProcessError as exc:
            if exc.stdout:
                log(exc.stdout.strip())
            if exc.stderr:
                log(exc.stderr.strip())
            raise
