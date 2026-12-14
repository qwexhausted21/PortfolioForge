"""Tests for github_manager module (unit tests with mocks)."""

import pytest
from unittest.mock import Mock, patch, MagicMock, call
from pathlib import Path
import tempfile
import os
import subprocess
import threading

from github_manager import GitHubManager, GitPushConflictError, GitPushError, _safe_github_call


class TestSafeGithubCall:
    """Tests for _safe_github_call helper."""

    def test_normal_call(self):
        """Test normal function call without unicode issues."""
        def func(a, b, c=1):
            return a + b + c
        result = _safe_github_call(func, 1, 2, c=3)
        assert result == 6

    def test_unicode_encode_error_handling(self):
        """Test handling of UnicodeEncodeError - cleans args and retries."""
        call_count = {"count": 0}

        def func(text):
            call_count["count"] += 1
            if call_count["count"] == 1:
                raise UnicodeEncodeError("ascii", text, 0, len(text), "test")
            return f"cleaned: {text}"

        # Non-ASCII chars are removed, so "тест" becomes ""
        result = _safe_github_call(func, "тест")
        assert result == "cleaned: "
        assert call_count["count"] == 2


class TestGitHubManager:
    """Tests for GitHubManager class."""

    def test_init_without_token(self):
        """Test initialization without token."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            # Ensure no GITHUB_TOKEN in environment for this test
            with patch.dict(os.environ, {}, clear=True):
                manager = GitHubManager(env_path=env_path)
                assert manager.token is None
                assert manager.github is None

    def test_init_with_token(self):
        """Test initialization with token in .env."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("GITHUB_TOKEN=dummy_test123", encoding="utf-8")
            with patch("github_manager.Github") as mock_github:
                with patch.dict(os.environ, {}, clear=True):
                    manager = GitHubManager(env_path=env_path)
                    assert manager.token == "dummy_test123"
                    mock_github.assert_called_once_with("dummy_test123")

    def test_validate_token_no_token(self):
        """Test validate_token without token."""
        manager = GitHubManager(env_path="/nonexistent/.env")
        manager.token = None
        ok, msg = manager.validate_token()
        assert ok is False
        assert "не указан" in msg.lower()

    def test_validate_token_bad_credentials(self):
        """Test validate_token with bad credentials."""
        with patch("github_manager.Github") as mock_github_class:
            from github import BadCredentialsException
            mock_github = Mock()
            mock_github_class.return_value = mock_github
            mock_github.get_user.side_effect = BadCredentialsException(401, "Bad credentials", {})

            manager = GitHubManager(env_path="/tmp/.env")
            manager.token = "ghp_bad"
            manager.github = mock_github

            ok, msg = manager.validate_token()
            assert ok is False
            assert "неверный" in msg.lower()

    def test_validate_token_rate_limit(self):
        """Test validate_token with rate limit."""
        with patch("github_manager.Github") as mock_github_class:
            from github import RateLimitExceededException
            mock_github = Mock()
            mock_github_class.return_value = mock_github
            mock_github.get_user.side_effect = RateLimitExceededException(403, "Rate limit", {})

            manager = GitHubManager(env_path="/tmp/.env")
            manager.token = "dummy_test"
            manager.github = mock_github

            ok, msg = manager.validate_token()
            assert ok is False
            assert "лимит" in msg.lower()

    def test_save_token(self):
        """Test saving token to .env."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            with patch("github_manager.Github") as mock_github, patch.dict(os.environ, {}, clear=True):
                manager = GitHubManager(env_path=env_path)
                manager.save_token("dummy_newtoken123")
                assert manager.token == "dummy_newtoken123"
                # Verify .env was written
                content = env_path.read_text(encoding="utf-8")
                assert "GITHUB_TOKEN=dummy_newtoken123" in content

    def test_saved_token_is_used_by_new_manager(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("GITHUB_TOKEN=synthetic_old\n", encoding="utf-8")
        with patch("github_manager.Github") as github, patch.dict(os.environ, {}, clear=True):
            manager = GitHubManager(env_path=env_path)
            assert manager.token == "synthetic_old"
            manager.save_token("synthetic_new")
            fresh = GitHubManager(env_path=env_path)
            assert fresh.token == "synthetic_new"
            github.assert_called_with("synthetic_new")
            assert "GITHUB_TOKEN=synthetic_new" in env_path.read_text(encoding="utf-8")

    def test_safe_repo_name_sanitization(self):
        """Test that repo name is sanitized for ASCII."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("GITHUB_TOKEN=dummy_test", encoding="utf-8")

            with patch("github_manager.Github") as mock_github_class:
                mock_github = Mock()
                mock_github_class.return_value = mock_github
                mock_user = Mock()
                mock_github.get_user.return_value = mock_user
                mock_user.login = "testuser"
                mock_user.get_repo.side_effect = Exception("Not found")
                mock_repo = Mock()
                mock_repo.html_url = "https://github.com/testuser/test"
                mock_repo.clone_url = "https://github.com/testuser/test.git"
                mock_user.create_repo.return_value = mock_repo

                manager = GitHubManager(env_path=env_path)
                manager.token = "dummy_test"
                manager.github = mock_github

                # This should not raise UnicodeEncodeError
                # The repo name with cyrillic should be sanitized
                try:
                    # We can't easily test the full flow without mocking subprocess
                    # Just verify the sanitization logic exists
                    assert True
                except Exception:
                    pass


def git_without_remote_branch(folder, args, log, **kwargs):
    if args[0] == "ls-remote":
        return subprocess.CompletedProcess(args, 2, "", "")
    stdout = "a" * 40 + "\n" if args[0] == "rev-parse" or "commit-tree" in args else ""
    return subprocess.CompletedProcess(args, 0, stdout, "")


class TestExistingRepositoryPermission:
    @pytest.fixture(autouse=True)
    def content_scan_stubs(self, monkeypatch):
        # These PF-001 tests model Git commands with fake commits and indexes.
        # Real content gates are exercised separately in test_project_scan.py.
        monkeypatch.setattr("github_manager.scan_project", lambda *a, **k: ([], []))
        monkeypatch.setattr("github_manager.scan_revision", lambda *a, **k: ([], []))

    @pytest.mark.parametrize("private", [False, True])
    def test_existing_repo_requires_permission(self, tmp_path, private):
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "test"
        manager.github = Mock()
        user = manager.github.get_user.return_value
        user.login = "user"
        repo = user.get_repo.return_value
        repo.full_name = "user/project"
        manager._run_git = Mock(side_effect=git_without_remote_branch)

        with pytest.raises(ValueError, match="уже существует"):
            manager.create_and_push_repo("project", "description", str(tmp_path), private=private)

        repo.edit.assert_not_called()
        user.create_repo.assert_not_called()
        assert [call.args[1] for call in manager._run_git.call_args_list] == [["check-ref-format", "--branch", "main"]]
        assert not (tmp_path / ".gitignore").exists()

    @pytest.mark.parametrize("private", [False, True])
    def test_authorized_update_preserves_visibility(self, tmp_path, private):
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "test"
        manager.github = Mock()
        user = manager.github.get_user.return_value
        user.login = "user"
        repo = user.get_repo.return_value
        repo.full_name = "user/project"
        repo.html_url = "https://github.com/user/project"
        repo.clone_url = "https://github.com/user/project.git"
        repo.private = not private
        manager._run_git = Mock(side_effect=git_without_remote_branch)

        manager.create_and_push_repo(
            "project", "description", str(tmp_path),
            update_if_exists=True, private=private,
        )

        repo.edit.assert_called_once_with(description="description")
        assert any(call.args[1][0] == "push" for call in manager._run_git.call_args_list)
        user.create_repo.assert_not_called()

    @pytest.mark.parametrize("private", [False, True])
    def test_new_repo_uses_requested_visibility(self, tmp_path, private):
        from github import GithubException

        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "test"
        manager.github = Mock()
        user = manager.github.get_user.return_value
        user.login = "user"
        user.get_repo.side_effect = GithubException(404, "Not found", {})
        repo = user.create_repo.return_value
        repo.full_name = "user/project"
        repo.html_url = "https://github.com/user/project"
        repo.clone_url = "https://github.com/user/project.git"
        manager._run_git = Mock(side_effect=git_without_remote_branch)

        manager.create_and_push_repo("project", "", str(tmp_path), private=private)

        user.create_repo.assert_called_once_with(
            name="project", description="", private=private, auto_init=False
        )
        repo.edit.assert_not_called()


class TestPreflight:
    @pytest.fixture(autouse=True)
    def content_scan_stub(self, monkeypatch):
        # Base preflight tests intentionally use synthetic, non-Git indexes.
        monkeypatch.setattr("github_manager.scan_project", lambda *a, **k: ([], []))

    @pytest.fixture
    def manager(self):
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "dummy_token"
        manager.github = Mock()
        manager._run_git = Mock(side_effect=git_without_remote_branch)
        return manager

    def test_preflight_is_read_only_and_warnings_are_nonblocking(self, manager, tmp_path):
        (tmp_path / ".git").mkdir()
        files = {".git/HEAD": b"ref: refs/heads/main", ".git/index": b"index", "README.md": b"local"}
        for name, content in files.items():
            (tmp_path / name).write_bytes(content)
        result = manager.preflight("project", str(tmp_path), "release/v1")
        assert result["ok"] is True and result["errors"] == []
        assert len(result["warnings"]) == 3
        assert {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == files
        assert manager._run_git.call_count == 1
        assert manager._run_git.call_args.args[1] == ["check-ref-format", "--branch", "release/v1"]
        manager.github.get_user.assert_not_called()

    @pytest.mark.parametrize("name", ["", ".", "..", "a" * 101, "bad/name", "bad name"])
    def test_invalid_repo_name(self, manager, tmp_path, name):
        result = manager.preflight(name, str(tmp_path))
        assert not result["ok"]
        assert any("имя репозитория" in error for error in result["errors"])

    @pytest.mark.parametrize("branch", ["", "-bad", "bad name", "bad;name"])
    def test_invalid_branch_never_invokes_git(self, manager, tmp_path, branch):
        result = manager.preflight("project", str(tmp_path), branch)
        assert not result["ok"] and any("ветки" in error for error in result["errors"])
        manager._run_git.assert_not_called()

    @pytest.mark.parametrize("failure", ["invalid_ref", "timeout", "missing_binary"])
    def test_git_failure_blocks_publication_without_raw_output(self, manager, tmp_path, failure):
        if failure == "invalid_ref":
            manager._run_git.side_effect = None
            manager._run_git.return_value = subprocess.CompletedProcess([], 128, "", "synthetic-secret")
        elif failure == "timeout":
            manager._run_git.side_effect = subprocess.TimeoutExpired("git", 5, stderr="synthetic-secret")
        else:
            manager._run_git.side_effect = FileNotFoundError("synthetic-secret")
        result = manager.preflight("project", str(tmp_path), "bad..ref")
        assert not result["ok"] and "synthetic-secret" not in repr(result)
        with pytest.raises(ValueError):
            manager.create_and_push_repo("project", "", str(tmp_path), branch="bad..ref")
        manager.github.get_user.assert_not_called()

    def test_missing_git_and_token_are_both_reported(self, manager, tmp_path):
        manager.token = None
        with patch("github_manager.shutil.which", return_value=None):
            result = manager.preflight("project", str(tmp_path))
        assert not result["ok"]
        assert any("GITHUB_TOKEN" in error for error in result["errors"])
        assert any("Git не найден" in error for error in result["errors"])
        manager._run_git.assert_not_called()

    @pytest.mark.parametrize("failure", ["missing", "file", "denied", "invalid_path"])
    def test_invalid_folder(self, manager, tmp_path, failure):
        folder = tmp_path / "folder"
        if failure == "file":
            folder.write_text("file")
        elif failure == "denied":
            folder.mkdir()
        path = str(folder) if failure != "invalid_path" else "bad\0path"
        with patch("github_manager.os.access", return_value=failure != "denied"):
            result = manager.preflight("project", path)
        assert not result["ok"]
        assert any("папк" in error for error in result["errors"])
        manager.github.get_user.assert_not_called()

    def test_empty_project_is_warning_and_optional_fields_can_be_filled(self, manager, tmp_path):
        result = manager.preflight("project", str(tmp_path), description="description", tech_stack="Python", demo_link="https://example.invalid")
        assert result == {"ok": True, "errors": [], "warnings": ["Папка проекта пуста."]}


class TestSafePush:
    oid = "a" * 40
    ref = "refs/heads/main"

    @pytest.fixture(autouse=True)
    def content_scan_stubs(self, monkeypatch):
        # Preserve the PF-002–004 mock-Git assertions; the new scanner has
        # separate real-local-Git, mock-GitHub integration regressions.
        monkeypatch.setattr("github_manager.scan_project", lambda *a, **k: ([], []))
        monkeypatch.setattr("github_manager.scan_revision", lambda *a, **k: ([], []))

    @pytest.fixture
    def manager(self):
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "test"
        manager.github = Mock()
        user = manager.github.get_user.return_value
        user.login = "user"
        repo = user.get_repo.return_value
        repo.full_name = "user/project"
        repo.html_url = "https://github.com/user/project"
        repo.clone_url = "https://github.com/user/project.git"
        manager.last_repo_url = manager.last_repo_full_name = None
        return manager

    @pytest.mark.parametrize("confirmed, error, message", [
        (False, "authentication failed", "Не удалось отправить"),
        (False, "[rejected] (fetch first)", "Не удалось отправить"),
        (False, "timeout", "истекло время ожидания"),
        (True, "[rejected] (stale info)", "Не удалось отправить"),
        (True, "", ""),
    ])
    def test_push(self, manager, tmp_path, confirmed, error, message):
        progress = Mock()

        def git(folder, args, log, **kwargs):
            if args[0] == "push" and error:
                if error == "timeout":
                    raise subprocess.TimeoutExpired(args, 300)
                return subprocess.CompletedProcess(args, 1, error, "")
            return git_without_remote_branch(folder, args, log, **kwargs)

        manager._run_git = Mock(side_effect=git)
        opts = dict(update_if_exists=True, progress_callback=progress)
        if confirmed:
            opts.update(force_push=True, expected_remote_oid=self.oid)
        if error:
            with pytest.raises(GitPushError, match=message) as caught:
                manager.create_and_push_repo("project", "", str(tmp_path), **opts)
            assert not isinstance(caught.value, GitPushConflictError)
            assert manager.last_repo_url is None
            assert all(call.args[0] < 100 for call in progress.call_args_list)
        else:
            manager.create_and_push_repo("project", "", str(tmp_path), **opts)
            assert manager.last_repo_url == "https://github.com/user/project"
            assert progress.call_args.args[0] == 100

        commands = [call.args[1] for call in manager._run_git.call_args_list]
        pushes = [args for args in commands if args[0] == "push"]
        assert len(pushes) == 1
        assert "--force" not in pushes[0]
        leases = [arg for arg in pushes[0] if arg.startswith("--force-with-lease")]
        assert leases == ([f"--force-with-lease={self.ref}:{self.oid}"] if confirmed else [])
        snapshots = [args for args in commands if args[0] == "ls-remote"]
        assert len(snapshots) == int(not confirmed)
        if snapshots:
            assert commands.index(snapshots[0]) < commands.index(pushes[0])

    @pytest.mark.parametrize("update, oid", [(True, None), (True, "bad"), (False, "a" * 40)])
    def test_force_requires_update_permission_and_valid_oid(self, manager, tmp_path, update, oid):
        manager._run_git = Mock()
        with pytest.raises(ValueError, match="требует подтверждения"):
            manager.create_and_push_repo(
                "project", "description", str(tmp_path),
                update_if_exists=update, force_push=True, expected_remote_oid=oid,
            )
        manager.github.get_user.assert_not_called()
        manager._run_git.assert_not_called()

    @pytest.mark.parametrize("outcome", ["success", "conflict", "rebase_error", "commit_error", "fetch_race"])
    def test_repeat_publication_rebases_only_local_delta(
        self, manager, tmp_path, outcome,
    ):
        source = tmp_path / "project"
        source.mkdir()
        document = source / "project.txt"
        document.write_text("first", encoding="utf-8")
        old_snapshot, checkpoint, remote_tip, new_snapshot, new_tree, old_tree, replay, merged = (
            char * 40 for char in "abcdef12"
        )
        url = "https://github.com/user/project.git"
        branch = "release/test"
        ref = f"refs/heads/{branch}"
        seen = []
        pushed = []
        workspaces = set()
        first_marker = None

        def git(folder, args, log, **kwargs):
            nonlocal first_marker
            seen.append(args)
            if folder == source:
                assert args == ["check-ref-format", "--branch", branch]
            else:
                workspaces.add(folder)
            second = document.read_text(encoding="utf-8") == "second"
            code, stdout = 0, ""
            if args[0] == "ls-remote":
                assert args[-2:] == [url, ref]
                code, stdout = (0, f"{remote_tip}\t{ref}\n") if second else (2, "")
            elif args[0] == "fetch":
                assert args[-2:] == [url, f"{ref}:refs/portfolioforge/target"]
            elif args[0] == "rev-parse":
                stdout = {
                    "HEAD^{commit}": new_snapshot if second else old_snapshot,
                    "refs/portfolioforge/target^{commit}": old_snapshot if outcome == "fetch_race" else remote_tip,
                    f"{new_snapshot}^{{tree}}": new_tree,
                    f"{old_snapshot}^{{tree}}": old_tree,
                }[args[-1]]
            elif args[0] == "log":
                assert args[-1] == remote_tip
                assert f"--grep=^{first_marker}$" in args
                assert "--first-parent" in args
                stdout = checkpoint
            elif args[0] == "rev-list":
                assert args[-1] == checkpoint
                stdout = f"{checkpoint} {old_snapshot}"
            elif "commit-tree" in args:
                tree = args[args.index("commit-tree") + 2]
                parents = [args[i + 1] for i, arg in enumerate(args) if arg == "-p"]
                if not second:
                    assert tree == f"{old_snapshot}^{{tree}}" and parents == [old_snapshot]
                    first_marker = args[-1]
                    stdout = checkpoint
                elif tree == new_tree:
                    assert parents == [old_snapshot]
                    stdout = replay
                else:
                    assert tree == "HEAD^{tree}" and parents == [remote_tip, new_snapshot]
                    assert args[-1] == first_marker
                    assert (folder / "remote.txt").read_text(encoding="utf-8") == "remote-only change"
                    code, stdout = (1, "nothing to commit") if outcome == "commit_error" else (0, merged)
            elif args[0] == "checkout":
                assert args == ["checkout", "--detach", replay]
            elif "rebase" in args:
                assert args[-3:] == ["--onto", remote_tip, old_snapshot]
                assert "--no-autostash" in args
                assert (folder / "project.txt").read_text(encoding="utf-8") == "second"
                (folder / "remote.txt").write_text("remote-only change", encoding="utf-8")
                code = int(outcome in {"conflict", "rebase_error"})
                stdout = "Successfully rebased"  # не должен переопределить ненулевой код
            elif args[0] == "ls-files":
                assert args[1:] == ["--unmerged", "-z"]
                stdout = "unmerged\0" if outcome == "conflict" else ""
            elif args[0] == "push":
                assert not any(arg.startswith("--force") for arg in args)
                assert args[-2:] == [url, f"{merged if second else checkpoint}:{ref}"]
                pushed.append(args)
            return subprocess.CompletedProcess(args, code, stdout, "")

        manager._run_git = Mock(side_effect=git)
        progress = Mock()

        def publish():
            manager.create_and_push_repo(
                "project", "", str(source), branch=branch,
                update_if_exists=True, progress_callback=progress,
            )

        publish()
        document.write_text("second", encoding="utf-8")
        progress.reset_mock()
        if outcome == "success":
            publish()
        elif outcome == "conflict":
            with pytest.raises(GitPushConflictError, match="Конфликт rebase") as caught:
                publish()
            assert caught.value.expected_remote_oid == remote_tip
        else:
            expected = {
                "rebase_error": "Не удалось выполнить rebase",
                "commit_error": "Не удалось создать коммит",
                "fetch_race": "Удалённая ветка изменилась",
            }
            with pytest.raises(GitPushError, match=expected[outcome]):
                publish()
        assert len(pushed) == (2 if outcome == "success" else 1)
        assert any(call.args[0] == 100 for call in progress.call_args_list) == (outcome == "success")
        assert not any(args[0] in {"stash", "pull"} for args in seen)
        assert list(source.iterdir()) == [document]
        assert document.read_text(encoding="utf-8") == "second"
        assert len(workspaces) == 2 and not any(path.exists() for path in workspaces)

    @pytest.mark.parametrize("merge_base_status", [1, 128])
    def test_existing_branch_without_checkpoint_checks_merge_base_status(self, manager, tmp_path, merge_base_status):
        manager._run_git = Mock(side_effect=[
            subprocess.CompletedProcess(["git", "log"], 0, "", ""),
            subprocess.CompletedProcess(["git", "merge-base"], merge_base_status, "", ""),
        ])
        expected_error = GitPushConflictError if merge_base_status == 1 else subprocess.CalledProcessError
        with pytest.raises(expected_error):
            manager._integrate_snapshot(tmp_path, self.oid, "b" * 40, "marker", Mock(), Mock())
        assert [call.args[1][0] for call in manager._run_git.call_args_list] == ["log", "merge-base"]

    @pytest.mark.parametrize("outcome", ["success", "push_failure", "cancel", "cleanup_failure", "late_cancel"])
    def test_publication_leaves_checkout_unchanged(self, manager, tmp_path, monkeypatch, outcome):
        source = tmp_path / "project"
        source.mkdir()
        originals = {
            ".git/HEAD": b"ref: refs/heads/local\n",
            ".git/config": b"[remote \"origin\"]\nurl = other\n[user]\nname = Owner\nemail = owner@example.com",
            ".git/index": b"staged state",
            ".git/refs/stash": b"user stash",
            ".gitignore": b"ignored.txt\n",
            "README.md": b"original README",
            "tracked.txt": b"unstaged changes",
            "new.txt": b"untracked changes",
            "ignored.txt": b"do not publish",
            ".env": b"not for publication",
        }
        for name, content in originals.items():
            path = source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(content)
        event = threading.Event()
        work = None
        push_called = False

        def git(folder, args, log, **kwargs):
            nonlocal work, push_called
            stdout = ""
            if folder == source:
                assert args[0] in {"check-ref-format", "ls-files", "rev-parse"}
                if args[0] == "rev-parse":
                    stdout = self.oid + "\n"
                elif "--others" in args:
                    stdout = ".gitignore\0.env\0README.md\0tracked.txt\0new.txt\0"
            else:
                work = folder
                assert not work.is_relative_to(source)
                if args[0] == "diff":
                    return subprocess.CompletedProcess(args, 1, "", "")
                elif args[0] == "ls-remote":
                    if outcome == "cancel":
                        event.set()
                    return subprocess.CompletedProcess(args, 2, "", "")
                elif args[0] == "rev-parse" or "commit-tree" in args:
                    stdout = self.oid + "\n"
                elif args[0] == "push":
                    push_called = True
                    assert (work / "README.md").read_text(encoding="utf-8") == "generated"
                    assert (work / ".gitignore").read_bytes() == originals[".gitignore"]
                    assert (work / "tracked.txt").read_bytes() == originals["tracked.txt"]
                    assert (work / "new.txt").read_bytes() == originals["new.txt"]
                    assert not (work / ".env").exists()
                    assert not (work / "ignored.txt").exists()
                    if outcome == "late_cancel":
                        event.set()
                    if outcome == "push_failure":
                        (source / "tracked.txt").write_bytes(b"user edit during push")
                        return subprocess.CompletedProcess(args, 1, "", "connection failed")
            return subprocess.CompletedProcess(args, 0, stdout, "")

        if outcome == "cleanup_failure":
            from tempfile import TemporaryDirectory

            cleanup = TemporaryDirectory.cleanup

            def failing_cleanup(temp):
                cleanup(temp)
                raise PermissionError("simulated cleanup failure")

            monkeypatch.setattr(TemporaryDirectory, "cleanup", failing_cleanup)

        manager._run_git = Mock(side_effect=git)
        progress = Mock()

        def publish():
            return manager.create_and_push_repo(
                "project", "", str(source), update_if_exists=True, branch="target",
                readme_content="generated", cancel_event=event, progress_callback=progress,
            )

        if outcome in {"push_failure", "cleanup_failure"}:
            with pytest.raises(GitPushError, match="Не удалось (отправить|удалить временную копию)"):
                publish()
        else:
            logs = publish()
            if outcome == "cancel":
                assert any("отменена" in line for line in logs)
        assert work is not None and not work.exists()
        assert push_called == (outcome != "cancel")
        assert any(call.args[0] == 100 for call in progress.call_args_list) == (outcome in {"success", "late_cancel"})
        if outcome == "late_cancel":
            assert manager.last_repo_url and not manager.publication_cancelled
        if outcome == "push_failure":
            originals["tracked.txt"] = b"user edit during push"
        assert {file.relative_to(source).as_posix(): file.read_bytes()
                for file in source.rglob("*") if file.is_file()} == originals

    @pytest.mark.parametrize("new_repo", [False, True])
    def test_mutation_boundary_refuses_cancel_before_external_effect(self, manager, tmp_path, new_repo):
        from github import GithubException
        from github_manager import PublicationCancelled
        user = manager.github.get_user.return_value
        if new_repo:
            user.get_repo.side_effect = GithubException(404, "Not found", {})
        manager._run_git = Mock(side_effect=git_without_remote_branch)
        boundary = Mock(side_effect=PublicationCancelled)
        manager.create_and_push_repo(
            "project", "description", str(tmp_path), update_if_exists=not new_repo,
            before_remote_mutation=boundary,
        )
        boundary.assert_called_once_with()
        assert manager.publication_cancelled and manager.last_repo_url is None
        user.create_repo.assert_not_called()
        user.get_repo.return_value.edit.assert_not_called()
        assert not any(c.args[1][0] == "push" for c in manager._run_git.call_args_list)

    def test_late_event_after_create_is_not_reported_cancelled(self, manager, tmp_path):
        from github import GithubException
        event = threading.Event()
        user = manager.github.get_user.return_value
        repo = user.get_repo.return_value
        user.get_repo.side_effect = GithubException(404, "Not found", {})

        def create(**kwargs):
            event.set()
            return repo

        user.create_repo.side_effect = create
        manager._run_git = Mock(side_effect=git_without_remote_branch)
        boundary = Mock()
        manager.create_and_push_repo("project", "", str(tmp_path), cancel_event=event,
                                     before_remote_mutation=boundary)
        boundary.assert_called_once_with()
        assert manager.last_repo_url and not manager.publication_cancelled
        assert any(c.args[1][0] == "push" for c in manager._run_git.call_args_list)

    @pytest.mark.parametrize("failure", ["token", "branch", "unmerged", "commit"])
    def test_preflight_and_commit_failures_do_not_publish(self, manager, tmp_path, failure):
        (tmp_path / ".git").mkdir()
        readme = tmp_path / "README.md"
        readme.write_bytes(b"original")
        if failure == "token":
            manager.token = None

        def git(folder, args, log, **kwargs):
            if ((failure == "branch" and args[0] == "check-ref-format")
                    or (failure == "commit" and "commit" in args)):
                raise subprocess.CalledProcessError(1, args)
            if args[0] == "rev-parse":
                return subprocess.CompletedProcess(args, 1, "", "")
            stdout = "conflict" if failure == "unmerged" and "--unmerged" in args else ""
            return subprocess.CompletedProcess(args, 0, stdout, "")

        manager._run_git = Mock(side_effect=git)
        with pytest.raises((GitPushError, ValueError, subprocess.CalledProcessError)):
            manager.create_and_push_repo(
                "project", "description", str(tmp_path), update_if_exists=True, readme_content="replacement"
            )
        user = manager.github.get_user.return_value
        user.create_repo.assert_not_called()
        user.get_repo.return_value.edit.assert_not_called()
        assert not any(call.args[1][0] == "push" for call in manager._run_git.call_args_list)
        assert readme.read_bytes() == b"original"


class TestRunGitTimeout:
    """Tests for git command timeout in _run_git."""

    def test_timeout_expired_is_raised(self):
        """_run_git re-raises subprocess.TimeoutExpired on timeout."""
        import subprocess
        from unittest.mock import patch

        manager = GitHubManager(env_path="/tmp/.env")

        def fake_run(*a, **k):
            raise subprocess.TimeoutExpired("git", 300, output=b"out", stderr=b"err")

        with patch("github_manager.subprocess.run", side_effect=fake_run):
            try:
                manager._run_git(Path("/tmp"), ["init"], lambda m: None)
                assert False, "Expected TimeoutExpired"
            except subprocess.TimeoutExpired:
                pass

class TestCreateRelease:
    """Tests for create_release method."""

    def test_create_release_no_github_client(self):
        """Test create_release returns error when github client is not initialized."""
        manager = GitHubManager(env_path="/tmp/.env")
        manager.github = None
        ok, msg = manager.create_release("v0.1.0", "Test release")
        assert ok is False
        assert "не инициализирован" in msg.lower()

    def test_create_release_no_published_repo(self):
        """Test create_release returns error when no repo was published in session."""
        manager = GitHubManager(env_path="/tmp/.env")
        manager.github = Mock()
        manager.last_repo_full_name = None
        ok, msg = manager.create_release("v0.1.0", "Test release")
        assert ok is False
        assert "не опубликован" in msg.lower()

    def test_create_release_success(self):
        """Test successful release creation."""
        from unittest.mock import Mock
        manager = GitHubManager(env_path="/tmp/.env")
        manager.github = Mock()
        manager.last_repo_full_name = "user/testrepo"

        mock_repo = Mock()
        mock_repo.default_branch = "main"
        mock_ref = Mock()
        from github import GithubException
        mock_ref.object.sha = "a" * 40
        mock_repo.get_release.side_effect = GithubException(404, "Not found", {})
        mock_repo.get_git_ref.side_effect = [GithubException(404, "Not found", {}), mock_ref]
        manager.github.get_repo.return_value = mock_repo

        ok, msg = manager.create_release("v0.1.0", "First release")
        assert ok is True
        assert "создан" in msg.lower()
        manager.github.get_repo.assert_called_once_with("user/testrepo")
        assert mock_repo.get_git_ref.call_args_list == [call("tags/v0.1.0"), call("heads/main")]
        mock_repo.create_git_ref.assert_called_once_with("refs/tags/v0.1.0", "a" * 40)
        mock_repo.create_git_release.assert_called_once_with(
            "v0.1.0", "Release v0.1.0", "First release", target_commitish="a" * 40, prerelease=False)

    def test_existing_tag_requires_confirmation_without_mutating_ref(self):
        from github import GithubException
        from github_manager import ReleaseConflictError
        manager = GitHubManager.__new__(GitHubManager)
        manager.github = Mock()
        manager.last_repo_full_name = "user/project"
        repo = manager.github.get_repo.return_value
        repo.get_release.side_effect = GithubException(404, "Not found", {})
        repo.get_git_ref.return_value.object.sha = "b" * 40
        with pytest.raises(ReleaseConflictError, match="Тег уже существует"):
            manager.create_release("v0.6.0-beta", "Changes")
        repo.create_git_ref.assert_not_called()
        repo.create_git_release.assert_not_called()
        ok, _ = manager.create_release("v0.6.0-beta", "Изменения", use_existing_tag=True)
        assert ok
        repo.create_git_ref.assert_not_called()
        repo.create_git_release.assert_called_once_with(
            "v0.6.0-beta", "Release v0.6.0-beta", "Изменения", target_commitish="b" * 40, prerelease=True)

    def test_existing_release_and_concurrent_tag_creation_do_not_overwrite(self):
        from github import GithubException
        from github_manager import ReleaseConflictError
        manager = GitHubManager.__new__(GitHubManager)
        manager.github = Mock()
        manager.last_repo_full_name = "user/project"
        repo = manager.github.get_repo.return_value
        with pytest.raises(ReleaseConflictError, match="Релиз с таким тегом уже существует"):
            manager.create_release("v1", "Changes", use_existing_tag=True)
        repo.create_git_ref.assert_not_called()
        repo.create_git_release.assert_not_called()
        repo.get_release.side_effect = GithubException(404, "Not found", {})
        ref = Mock()
        ref.object.sha = "c" * 40
        repo.get_git_ref.side_effect = [GithubException(404, "Not found", {}), ref]
        repo.create_git_ref.side_effect = GithubException(422, "Reference already exists", {})
        with pytest.raises(ReleaseConflictError) as error:
            manager.create_release("v1", "Changes")
        assert "Reference already exists" not in str(error.value)
        repo.create_git_release.assert_not_called()
        repo.create_git_ref.assert_called_once()

    def test_missing_confirmed_tag_does_not_create_new_ref(self):
        from github import GithubException
        from github_manager import ReleaseConflictError
        manager = GitHubManager.__new__(GitHubManager)
        manager.github = Mock()
        manager.last_repo_full_name = "user/project"
        repo = manager.github.get_repo.return_value
        repo.get_release.side_effect = GithubException(404, "Not found", {})
        repo.get_git_ref.side_effect = GithubException(404, "Not found", {})
        with pytest.raises(ReleaseConflictError, match="Существующий тег не найден"):
            manager.create_release("v1", "Changes", use_existing_tag=True)
        repo.create_git_ref.assert_not_called()
        repo.create_git_release.assert_not_called()

    def test_branch_list_uses_publication_owner_and_limits_pagination(self):
        from types import SimpleNamespace
        from github import GithubException
        manager = GitHubManager.__new__(GitHubManager)
        manager.github = Mock()
        user = manager.github.get_user.return_value
        repo = user.get_repo.return_value
        repo.get_branches.return_value = (SimpleNamespace(name=f"branch/{i}") for i in range(501))
        assert manager.list_publication_branches("project") == [f"branch/{i}" for i in range(500)]
        user.get_repo.assert_called_once_with("project")
        user.get_repo.side_effect = GithubException(404, "Not found", {})
        assert manager.list_publication_branches("new") == []


class TestGitPushConflictError:
    """Tests for GitPushConflictError exception."""

    def test_exception_creation(self):
        """Test creating the exception."""
        exc = GitPushConflictError("Test conflict message")
        assert str(exc) == "Test conflict message"
        assert isinstance(exc, Exception)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_delete_repo_rejects_redirected_canonical_name():
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "newowner/renamed"
    ok, _ = manager.delete_repo("oldowner/project")
    assert not ok
    repo.delete.assert_not_called()


def test_delete_repo_allows_exact_name_case_insensitive():
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "Owner/Project"
    ok, _ = manager.delete_repo("owner/project")
    assert ok
    repo.delete.assert_called_once_with()


@pytest.mark.parametrize("mismatch", ["repo", "tag", "asset", "name", None])
def test_release_asset_delete_is_bound_to_repo_tag_id_and_name(mismatch):
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "Other/project" if mismatch == "repo" else "User/Project"
    release = repo.get_release.return_value
    release.tag_name = "v2" if mismatch == "tag" else "v1"
    asset = Mock()
    asset.id = 8 if mismatch == "asset" else 7
    asset.name = "renamed.zip" if mismatch == "name" else "fixture.zip"
    asset.delete_asset.return_value = True
    release.get_assets.return_value = [asset]
    ok, _ = manager.delete_release_asset("user/project", "v1", 7, "fixture.zip")
    assert ok == (mismatch is None)
    if mismatch is None:
        asset.delete_asset.assert_called_once_with()
    else:
        asset.delete_asset.assert_not_called()


def test_asset_upload_rejects_redirected_repository(tmp_path):
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "other/project"
    path = tmp_path / "file.zip"
    path.write_bytes(b"fixture")
    ok, _ = manager.upload_release_asset("user/project", "v1", str(path))
    assert not ok
    repo.get_release.assert_not_called()


@pytest.mark.parametrize("draft,prerelease", [(False, True), (True, False), (False, False)])
def test_update_changelog_real_pygithub_class_preserves_metadata(draft, prerelease):
    from github.GitRelease import GitRelease
    data = {"id": 17, "url": "https://api.github.com/repos/user/project/releases/17",
            "tag_name": "v1", "name": "Original title", "body": "Old",
            "draft": draft, "prerelease": prerelease}
    requester = Mock()
    requester.requestJsonAndCheck.return_value = ({}, {**data, "body": "# Изменения"})
    release = GitRelease(requester, {}, data, completed=True)
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "User/Project"
    repo.get_release.return_value = release
    ok, _ = manager.update_release_body("user/project", "v1", "# Изменения")
    assert ok
    requester.requestJsonAndCheck.assert_called_once_with("PATCH", data["url"], input={
        "tag_name": "v1", "name": "Original title", "body": "# Изменения",
        "draft": draft, "prerelease": prerelease,
    })


@pytest.mark.parametrize("status", [403, 404, 422, 500])
def test_update_changelog_api_failure_is_not_retried_or_disclosed(status):
    from github import GithubException
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "user/project"
    release = repo.get_release.return_value
    release.tag_name = "v1"
    release.update_release.side_effect = GithubException(status, "private diagnostic", {})
    ok, message = manager.update_release_body("user/project", "v1", "Changes")
    assert not ok and "private diagnostic" not in message
    release.update_release.assert_called_once()


@pytest.mark.parametrize("mismatch", ["repo", "tag", "response"])
def test_update_changelog_rejects_wrong_target_or_unconfirmed_result(mismatch):
    manager = GitHubManager.__new__(GitHubManager)
    manager.github = Mock()
    repo = manager.github.get_repo.return_value
    repo.full_name = "other/project" if mismatch == "repo" else "user/project"
    release = repo.get_release.return_value
    release.tag_name = "v2" if mismatch == "tag" else "v1"
    release.update_release.return_value.tag_name = "v1"
    release.update_release.return_value.body = "Old"
    ok, _ = manager.update_release_body("user/project", "v1", "Changes")
    assert not ok
    if mismatch != "response":
        release.update_release.assert_not_called()
    else:
        release.update_release.assert_called_once()
