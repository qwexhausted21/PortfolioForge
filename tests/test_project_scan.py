"""PF-DEV-002: synthetic data, local Git only, no publication or credentials."""
from pathlib import Path
import os
import subprocess
from unittest.mock import Mock, patch

import pytest
from github import GithubException

import project_scan as scanner
from github_manager import GitHubManager, GitPushError


FAKE_TOKEN = "ghp_" + "Z" * 36


def git(root, *args):
    assert args[0] != "push"
    return subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def initialize(root):
    git(root, "init", "--template=")


def commit(root):
    git(root, "add", "-A")
    git(root, "commit", "-m", "synthetic fixture")
    return git(root, "rev-parse", "HEAD")


def write(root, relative, data):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


def manager():
    instance = GitHubManager.__new__(GitHubManager)
    instance.token = "dummy_fixture_token"
    instance.github = Mock()
    instance.last_repo_url = instance.last_repo_full_name = None
    user = instance.github.get_user.return_value
    user.login = "fixture"
    user.get_repo.side_effect = GithubException(404, "Not found", {})
    return instance


def forbid_remote_git(instance):
    actual = instance._run_git
    def run(folder, args, log, **kwargs):
        assert args[0] not in {"push", "ls-remote"}
        if args[0] == "fetch":
            # Only the existing local snapshot fetch is allowed.
            assert args[-2].startswith(str(Path(folder).parent))
        return actual(folder, args, log, **kwargs)
    instance._run_git = Mock(side_effect=run)


def test_non_repo_gitignore_nested_negation_and_examples(tmp_path):
    write(tmp_path, ".gitignore", "private/*\n!private/public.txt\n*.log\n")
    write(tmp_path, "private/credentials.json", FAKE_TOKEN)
    write(tmp_path, "ignored.log", FAKE_TOKEN)
    write(tmp_path, ".env.example", "API_KEY=YOUR_API_KEY_HERE\n")
    write(tmp_path, "private/public.txt", "safe")
    write(tmp_path, "main.py", "token = self.token\npassword = os.getenv('PASSWORD')\n")
    before = files(tmp_path)
    assert scanner.scan_project(tmp_path) == ([], [])
    assert files(tmp_path) == before and not (tmp_path / ".git").exists()
    write(tmp_path, "private/public.txt", FAKE_TOKEN)
    errors, warnings = scanner.scan_project(tmp_path)
    assert errors and "private/public.txt" in errors[0] and not warnings
    assert FAKE_TOKEN not in repr((errors, warnings))


def test_tracked_files_are_checked_even_when_ignored(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "credentials.json", "{}")
    git(tmp_path, "add", "credentials.json")  # staged, not committed
    write(tmp_path, ".gitignore", "credentials.json\n")
    before = files(tmp_path)
    errors, _ = scanner.scan_project(tmp_path)
    assert any("credentials.json" in e and ".gitignore" in e for e in errors)
    assert files(tmp_path) == before


def test_exact_untracked_dotenv_is_excluded_but_warned(tmp_path):
    write(tmp_path, ".env", FAKE_TOKEN)
    errors, warnings = scanner.scan_project(tmp_path)
    assert not errors and any(".env" in w and ".gitignore" in w for w in warnings)
    assert FAKE_TOKEN not in repr(warnings)
    write(tmp_path, ".gitignore", ".env\n")
    assert scanner.scan_project(tmp_path) == ([], [])


@pytest.mark.parametrize("relative", [
    ".env.production", "config/production.env", "config/private.pem",
    "secrets/notes.txt", "credentials.json", ".docker/config.json", ".ssh/id_ed25519",
])
def test_confidential_names_block_without_echoing_content(tmp_path, relative):
    write(tmp_path, relative, "synthetic private data")
    errors, _ = scanner.scan_project(tmp_path)
    assert errors and "конфиденциальный" in errors[0]
    assert "synthetic private data" not in repr(errors)


@pytest.mark.parametrize("data", [
    FAKE_TOKEN.encode(),
    b"password" + b" = '" + b"VeryPrivateFixture123!" + b"'",
    b"client_secret: VeryPrivateFixture123!",
    b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----\nsynthetic\n",
    FAKE_TOKEN.encode("utf-16-le"),
])
def test_secret_signatures_are_redacted(tmp_path, data):
    write(tmp_path, "settings.txt", data)
    errors, warnings = scanner.scan_project(tmp_path)
    assert errors and "settings.txt" in errors[0]
    assert FAKE_TOKEN not in repr((errors, warnings))
    assert "VeryPrivateFixture123!" not in repr((errors, warnings))
    assert "BEGIN OPENSSH" not in repr((errors, warnings))


def test_secret_split_across_scan_chunks_and_secret_filename(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "CHUNK", 64)
    write(tmp_path, "normal.txt", b"a" * 61 + FAKE_TOKEN.encode())
    write(tmp_path, FAKE_TOKEN + ".txt", "safe")
    errors, _ = scanner.scan_project(tmp_path)
    assert any("normal.txt" in e for e in errors)
    assert any("файл #" in e for e in errors)
    assert FAKE_TOKEN not in repr(errors)


def test_metadata_and_generated_readme_are_checked_without_echo():
    errors, warnings = scanner.scan_project(None, ("clean", FAKE_TOKEN, "password" + "='" + "VeryPrivateFixture123!" + "'"))
    assert errors and not warnings
    assert FAKE_TOKEN not in repr(errors) and "VeryPrivateFixture123!" not in repr(errors)


def test_secret_value_in_filename_is_redacted_in_all_findings(tmp_path):
    value = "PrivateFixture123!"
    write(tmp_path, f"build/{value}.txt", f"password = '{value}'")
    errors, warnings = scanner.scan_project(tmp_path)
    assert errors and warnings and any("файл #" in e for e in errors)
    assert any("файл #" in w for w in warnings)
    assert value not in repr((errors, warnings))


def test_artifacts_large_files_and_gitignore(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "WARN_FILE_BYTES", 100)
    monkeypatch.setattr(scanner, "MAX_FILE_BYTES", 200)
    write(tmp_path, "build/output.bin", b"0" * 100)
    write(tmp_path, "huge.bin", b"0" * 201)
    write(tmp_path, "bundle.zip", b"opaque")
    errors, warnings = scanner.scan_project(tmp_path)
    assert any("huge.bin" in e and "100 МиБ" in e for e in errors)
    assert any("build/output.bin" in w and "50 МиБ" in w for w in warnings)
    assert any("build/output.bin" in w and ".gitignore" in w for w in warnings)
    assert any("bundle.zip" in w and "вручную" in w for w in warnings)
    write(tmp_path, ".gitignore", "build/\nhuge.bin\nbundle.zip\n")
    assert scanner.scan_project(tmp_path) == ([], [])


def test_real_threshold_oversized_sparse_file(tmp_path):
    with (tmp_path / "oversized.bin").open("wb") as stream:
        stream.truncate(100 * 1024 * 1024 + 1)
    errors, _ = scanner.scan_project(tmp_path)
    assert errors and "100 МиБ" in errors[0]


def test_scan_budget_failure_blocks_and_does_not_expose_raw_details(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_SCAN_BYTES", 10)
    write(tmp_path, "data.txt", "a" * 11)
    errors, _ = scanner.scan_project(tmp_path)
    assert errors
    with patch("project_scan._git", side_effect=scanner.ScanFailure(FAKE_TOKEN)):
        errors, _ = scanner.scan_project(tmp_path)
    assert errors and FAKE_TOKEN not in repr(errors)


@pytest.mark.parametrize("data", [
    b"ghp_" + b"A" * 36, b"gho_" + b"B" * 36,
    b"ghu_" + b"C" * 36, b"ghs_" + b"D" * 36, b"ghr_" + b"E" * 36,
    b"github_pat_" + b"A" * 40,
    b"AKIA" + b"A" * 16, b"ASIA" + b"B" * 16,
    b"AIza" + b"A" * 35, b"xoxb-" + b"A" * 20,
    b"sk-" + b"A" * 25, b"eyJ" + b"A" * 12 + b".eyJ" + b"B" * 12 + b"." + b"C" * 16,
    b"https://" + b"user:" + b"FixtureValue12@" + b"example.invalid/",
    b"-----BEGIN " + b"RSA PRIVATE KEY-----",
    b"API_KEY" + b"='FixtureValue12'",
    b"ACCESS_TOKEN" + b"='FixtureValue12'",
    b"AUTH_TOKEN" + b"='FixtureValue12'",
    b"PASSWD" + b"='FixtureValue12'",
    b"CLIENT_SECRET" + b"='FixtureValue12'",
    b"PRIVATE_KEY" + b"='FixtureValue12'",
])
def test_fast_path_keeps_every_signature_family(data):
    assert scanner._secret_kind(data)
    assert scanner._secret_kind(data.decode("ascii").encode("utf-16-le"))


def test_cumulative_timeout_fails_closed_for_worktree_and_history(tmp_path, monkeypatch):
    initialize(tmp_path)
    write(tmp_path, "safe.txt", "safe")
    head = commit(tmp_path)
    clock = [0.0]
    monkeypatch.setattr(scanner.time, "monotonic", lambda: clock[0])
    real_git = scanner._git

    def slow_git(*args, **kwargs):
        result = real_git(*args, **kwargs)
        clock[0] += scanner.SCAN_TIMEOUT + 1
        return result

    monkeypatch.setattr(scanner, "_git", slow_git)
    for check in (lambda: scanner.scan_project(tmp_path), lambda: scanner.scan_revision(tmp_path, head)):
        errors, _ = check()
        assert any("Превышено время" in message for message in errors)


def test_timeout_in_stream_is_not_swallowed_as_one_file_error(tmp_path, monkeypatch):
    write(tmp_path, "safe.txt", "safe")
    with patch("project_scan._stream_secret", side_effect=scanner.ScanTimeout):
        errors, _ = scanner.scan_project(tmp_path)
    assert len(errors) == 1 and "Превышено время" in errors[0]


@pytest.mark.skipif(os.name == "nt", reason="requires symlink support")
def test_symlink_target_is_not_read(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = write(tmp_path, "outside.txt", FAKE_TOKEN)
    (root / "link.txt").symlink_to(outside)
    errors, warnings = scanner.scan_project(root)
    assert not errors and any("символическая ссылка" in w for w in warnings)
    (root / "dangerous-link").symlink_to(FAKE_TOKEN)
    errors, _ = scanner.scan_project(root)
    assert errors and FAKE_TOKEN not in repr(errors)


@pytest.mark.skipif(os.name == "nt" or os.open not in os.supports_dir_fd,
                    reason="requires POSIX directory descriptors")
def test_snapshot_copy_parent_swap_cannot_read_outside_project(tmp_path, monkeypatch):
    source, work, outside = (tmp_path / name for name in ("source", "work", "outside"))
    work.mkdir()
    write(source, "sub/file.txt", "inside fixture")
    write(outside, "file.txt", "outside fixture")
    actual = os.stat
    raced = False

    def race(path, *args, **kwargs):
        nonlocal raced
        info = actual(path, *args, **kwargs)
        leaf = os.fspath(path) in {"file.txt", str(source / "sub/file.txt")}
        if not raced and leaf and not kwargs.get("follow_symlinks", True):
            raced = True
            (source / "sub").rename(source / "old")
            (source / "sub").symlink_to(outside, target_is_directory=True)
        return info

    monkeypatch.setattr(os, "stat", race)
    GitHubManager._copy_snapshot_file(source, work, Path("sub/file.txt"))
    assert raced and (work / "sub/file.txt").read_text() == "inside fixture"
    assert (outside / "file.txt").read_text() == "outside fixture"


@pytest.mark.skipif(os.name == "nt" or os.open not in os.supports_dir_fd,
                    reason="requires POSIX directory descriptors")
def test_snapshot_copy_leaf_swap_cannot_read_outside_project(tmp_path, monkeypatch):
    source, work = tmp_path / "source", tmp_path / "work"
    work.mkdir()
    leaf = write(source, "file.txt", "inside fixture")
    outside = write(tmp_path, "outside.txt", "outside fixture")
    actual = os.stat
    raced = False

    def race(path, *args, **kwargs):
        nonlocal raced
        info = actual(path, *args, **kwargs)
        if (not raced and os.fspath(path) in {"file.txt", str(leaf)}
                and not kwargs.get("follow_symlinks", True)):
            raced = True
            leaf.unlink()
            leaf.symlink_to(outside)
        return info

    monkeypatch.setattr(os, "stat", race)
    with pytest.raises(GitPushError, match="безопасно скопировать"):
        GitHubManager._copy_snapshot_file(source, work, Path("file.txt"))
    assert raced and not (work / "file.txt").exists()
    assert outside.read_text() == "outside fixture"


@pytest.mark.skipif(os.name == "nt", reason="requires symlink support")
def test_snapshot_copy_never_writes_through_previously_copied_symlink(tmp_path):
    source, work, outside = (tmp_path / name for name in ("source", "work", "outside"))
    for folder in (source, work, outside):
        folder.mkdir()
    (source / "sub").symlink_to(outside, target_is_directory=True)
    GitHubManager._copy_snapshot_file(source, work, Path("sub"))
    assert (work / "sub").is_symlink()
    (source / "sub").unlink()
    write(source, "sub/file.txt", "inside fixture")
    with pytest.raises(GitPushError, match="безопасно скопировать"):
        GitHubManager._copy_snapshot_file(source, work, Path("sub/file.txt"))
    assert not (outside / "file.txt").exists()


def test_history_secret_still_blocks_after_deletion_and_ignore(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "config.txt", FAKE_TOKEN)
    write(tmp_path, "secrets/notes.txt", "not a token")
    commit(tmp_path)
    (tmp_path / "config.txt").unlink()
    (tmp_path / "secrets/notes.txt").unlink()
    write(tmp_path, ".gitignore", "config.txt\nsecrets/\n")
    commit(tmp_path)
    before = files(tmp_path)
    errors, _ = scanner.scan_project(tmp_path)
    assert any("История Git (объект" in e for e in errors)
    assert any("История Git (дерево" in e for e in errors)
    assert FAKE_TOKEN not in repr(errors) and files(tmp_path) == before


def test_clean_history_and_tracked_deletion_are_allowed(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "safe.txt", "safe")
    commit(tmp_path)
    (tmp_path / "safe.txt").unlink()
    assert scanner.scan_project(tmp_path) == ([], [])


def test_grafts_cannot_hide_secret_in_actual_commit_ancestry(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "secret.txt", FAKE_TOKEN)
    commit(tmp_path)
    (tmp_path / "secret.txt").unlink()
    head = commit(tmp_path)
    write(tmp_path, ".git/info/grafts", head + "\n")
    # Establish that ordinary Git traversal really hides the parent.
    assert len(git(tmp_path, "rev-list", "HEAD").splitlines()) == 1
    before = files(tmp_path)
    for errors, warnings in (scanner.scan_project(tmp_path), scanner.scan_revision(tmp_path, head)):
        assert any("История Git (объект" in e for e in errors)
        assert FAKE_TOKEN not in repr((errors, warnings))
    assert files(tmp_path) == before


def test_history_large_blob_blocks_even_after_deletion(tmp_path, monkeypatch):
    initialize(tmp_path)
    write(tmp_path, "big.bin", b"0" * 201)
    commit(tmp_path)
    (tmp_path / "big.bin").unlink()
    commit(tmp_path)
    monkeypatch.setattr(scanner, "MAX_FILE_BYTES", 200)
    errors, _ = scanner.scan_project(tmp_path)
    assert any("История Git" in e and "100 МиБ" in e for e in errors)


def test_direct_manager_call_blocks_before_github(tmp_path, caplog):
    write(tmp_path, "config.txt", FAKE_TOKEN)
    before = files(tmp_path)
    instance = manager()
    forbid_remote_git(instance)
    with pytest.raises(ValueError) as caught:
        instance.create_and_push_repo("project", "", str(tmp_path))
    instance.github.get_user.assert_not_called()
    assert FAKE_TOKEN not in str(caught.value) and FAKE_TOKEN not in caplog.text
    assert files(tmp_path) == before


@pytest.mark.parametrize("existing", [False, True])
def test_snapshot_gate_detects_secret_added_after_preflight(tmp_path, caplog, existing):
    source = tmp_path / "project"
    source.mkdir()
    write(source, "safe.txt", "clean")
    instance = manager()
    forbid_remote_git(instance)
    user = instance.github.get_user.return_value
    if existing:
        user.get_repo.side_effect = None
    def inject():
        write(source, "changed.txt", FAKE_TOKEN)
        return user
    instance.github.get_user.side_effect = inject
    with pytest.raises(GitPushError, match="Проверка содержимого снимка") as caught:
        instance.create_and_push_repo("project", "description", str(source), update_if_exists=existing)
    user.create_repo.assert_not_called()
    user.get_repo.return_value.edit.assert_not_called()
    assert not any(c.args[1][0] == "push" for c in instance._run_git.call_args_list)
    assert FAKE_TOKEN not in str(caught.value) and FAKE_TOKEN not in caplog.text
    assert files(source) == {"safe.txt": b"clean", "changed.txt": FAKE_TOKEN.encode()}


def test_staging_output_is_not_logged_and_committed_data_is_rechecked(tmp_path, caplog):
    source = tmp_path / "project"
    source.mkdir()
    write(source, "safe.txt", "clean")
    instance = manager()
    actual = instance._run_git
    def run(folder, args, log, **kwargs):
        assert args[0] not in {"push", "ls-remote"}
        if args[0] == "add":
            # Simulate a change in the temporary tree and untrusted Git/filter output.
            write(folder, "filtered.txt", FAKE_TOKEN)
            log(FAKE_TOKEN)
        return actual(folder, args, log, **kwargs)
    instance._run_git = Mock(side_effect=run)
    with pytest.raises(GitPushError, match="Проверка содержимого снимка"):
        instance.create_and_push_repo("project", "", str(source))
    instance.github.get_user.return_value.create_repo.assert_not_called()
    assert FAKE_TOKEN not in caplog.text
    assert files(source) == {"safe.txt": b"clean"}


def test_outgoing_merged_revision_gate_blocks_before_push(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "safe.txt", "clean")
    base = commit(tmp_path)
    instance = manager()
    forbid_remote_git(instance)
    instance._remote_tip = Mock(return_value=base)
    def integrate(*args):
        write(tmp_path, "merged.txt", FAKE_TOKEN)
        return commit(tmp_path)
    instance._integrate_snapshot = Mock(side_effect=integrate)
    with pytest.raises(GitPushError, match="Проверка содержимого снимка") as caught:
        instance._push_snapshot(tmp_path, "https://example.invalid/repo.git", "main", True, None, "fixture", Mock(), Mock())
    assert not any(c.args[1][0] == "push" for c in instance._run_git.call_args_list)
    assert FAKE_TOKEN not in str(caught.value)


def test_merged_secret_blocks_remote_description_edit_and_push(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    write(source, "safe.txt", "clean")
    instance = manager()
    forbid_remote_git(instance)
    user = instance.github.get_user.return_value
    user.get_repo.side_effect = None
    repo = user.get_repo.return_value
    repo.clone_url = "https://example.invalid/repo.git"
    instance._remote_tip = Mock(side_effect=lambda work, *args: git(work, "rev-parse", "HEAD"))

    def integrate(work, *args):
        write(work, "merged.txt", FAKE_TOKEN)
        return commit(work)

    instance._integrate_snapshot = Mock(side_effect=integrate)
    with pytest.raises(GitPushError, match="Проверка содержимого снимка") as caught:
        instance.create_and_push_repo("project", "description", str(source), update_if_exists=True)
    repo.edit.assert_not_called()
    user.create_repo.assert_not_called()
    assert not any(c.args[1][0] == "push" for c in instance._run_git.call_args_list)
    assert FAKE_TOKEN not in str(caught.value)


def test_final_gate_includes_fetched_ancestry_if_remote_branch_disappears(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "secret.txt", FAKE_TOKEN)
    remote_tip = commit(tmp_path)
    (tmp_path / "secret.txt").unlink()
    write(tmp_path, "safe.txt", "clean")
    merged = commit(tmp_path)
    instance = manager()
    forbid_remote_git(instance)
    instance._remote_tip = Mock(return_value=remote_tip)
    instance._integrate_snapshot = Mock(return_value=merged)
    with pytest.raises(GitPushError, match="Проверка содержимого снимка") as caught:
        instance._push_snapshot(tmp_path, "https://example.invalid/repo.git", "main", True, None, "fixture", Mock(), Mock())
    assert not any(c.args[1][0] == "push" for c in instance._run_git.call_args_list)
    assert FAKE_TOKEN not in str(caught.value)


def test_unmerged_git_diagnostic_is_not_logged(tmp_path, caplog):
    initialize(tmp_path)
    write(tmp_path, "safe.txt", "clean")
    commit(tmp_path)
    before = files(tmp_path)
    instance = manager()
    actual = instance._run_git
    def run(folder, args, log, **kwargs):
        assert args[0] not in {"push", "ls-remote"}
        if args == ["ls-files", "--unmerged"]:
            log(FAKE_TOKEN)
            return subprocess.CompletedProcess(args, 0, "conflict", FAKE_TOKEN)
        return actual(folder, args, log, **kwargs)
    instance._run_git = Mock(side_effect=run)
    with pytest.raises(GitPushError, match="конфликты Git") as caught:
        instance.create_and_push_repo("project", "", str(tmp_path))
    instance.github.get_user.return_value.create_repo.assert_not_called()
    assert FAKE_TOKEN not in str(caught.value) and FAKE_TOKEN not in caplog.text
    assert files(tmp_path) == before


def test_mock_remote_push_diagnostic_is_not_logged(tmp_path):
    initialize(tmp_path)
    write(tmp_path, "safe.txt", "clean")
    commit(tmp_path)
    instance = manager()
    actual = instance._run_git
    logger = Mock()
    def run(folder, args, log, **kwargs):
        if args[0] == "push":
            # Intercept the command: no remote push is executed.
            log(FAKE_TOKEN)
            return subprocess.CompletedProcess(args, 1, "", FAKE_TOKEN)
        assert args[0] != "ls-remote"
        return actual(folder, args, log, **kwargs)
    instance._run_git = Mock(side_effect=run)
    with pytest.raises(GitPushError, match="код Git: 1") as caught:
        instance._push_snapshot(tmp_path, "https://example.invalid/repo.git", "main", False, None, "fixture", logger, Mock())
    assert FAKE_TOKEN not in str(caught.value)
    assert FAKE_TOKEN not in repr(logger.call_args_list)
