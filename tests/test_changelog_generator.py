import os
import subprocess

import pytest

from changelog_generator import ChangelogError, generate_changelog, list_changelog_refs


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="")
    return subprocess.check_output(["git", "-c", "user.name=Fixture",
                                    "-c", "user.email=fixture@example.invalid",
                                    "-c", "commit.gpgsign=false", *args],
                                   cwd=root, env=env, stderr=subprocess.DEVNULL).decode().strip()


@pytest.fixture
def history(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "commit", "--allow-empty", "-m", "Earlier version")
    git(root, "tag", "-a", "v1", "-m", "Previous release")
    for subject in ("feat(ui)!: Новый экран", "fix: Button", "security: Validate inputs",
                    "docs: security discussion", "chore: <script>alert(1)</script>"):
        git(root, "commit", "--allow-empty", "-m", subject)
    return root


def test_generate_changelog_real_range(history):
    head = git(history, "rev-parse", "HEAD")
    refs = list_changelog_refs(str(history))
    assert refs["has_head"]
    assert {r["ref"] for r in refs["refs"]} == {"refs/heads/main", "refs/tags/v1"}
    result = generate_changelog(str(history), "refs/tags/v1", "HEAD", "v2-beta")
    assert result["count"] == 5 and result["target"] == head
    assert result["base"] == git(history, "rev-parse", "v1^{commit}")
    assert [c["category"] for c in result["commits"]] == ["other", "other", "security", "fix", "new"]
    assert "Earlier version" not in result["body"]
    assert result["body"].count("## v2-beta —") == 1
    assert "🇷🇺 Русский" in result["body"] and "🇬🇧 English" in result["body"]
    assert "Новый экран" in result["body"] and "<script>" not in result["body"]
    assert git(history, "rev-parse", "HEAD") == head
    assert git(history, "status", "--porcelain") == ""


def test_generate_changelog_empty_and_initial_range(history):
    assert generate_changelog(str(history), "HEAD", "HEAD", "v2")["count"] == 0
    assert generate_changelog(str(history), "", "HEAD", "v2")["count"] == 6


@pytest.mark.parametrize("target", ["--all", "HEAD~1", "a" * 40, "refs/tags/missing"])
def test_generate_changelog_rejects_unknown_revision(history, target):
    with pytest.raises(ChangelogError):
        generate_changelog(str(history), "", target, "v2")


def test_generate_changelog_rejects_reverse_range(history):
    with pytest.raises(ChangelogError, match="предком"):
        generate_changelog(str(history), "HEAD", "refs/tags/v1", "v2")


def test_generate_changelog_rejects_secret_subject(history):
    fixture = "ghp_" + "Z" * 36
    git(history, "commit", "--allow-empty", "-m", fixture)
    with pytest.raises(ChangelogError) as error:
        generate_changelog(str(history), "", "HEAD", "v2")
    assert fixture not in str(error.value)


def test_changelog_refs_empty_repository(tmp_path):
    git(tmp_path, "init", "-b", "main")
    assert list_changelog_refs(str(tmp_path)) == {"refs": [], "has_head": False}


def test_generate_changelog_refuses_partial_repository(history):
    git(history, "config", "remote.origin.promisor", "true")
    with pytest.raises(ChangelogError, match="Неполная"):
        generate_changelog(str(history), "", "HEAD", "v2")


def test_generate_changelog_refuses_external_git_dir(tmp_path, history):
    root = tmp_path / "linked"
    root.mkdir()
    (root / ".git").write_text("gitdir: " + str(history / ".git"))
    with pytest.raises(ChangelogError):
        list_changelog_refs(str(root))


@pytest.mark.parametrize("name", ["objects", "refs", "config", "packed-refs"])
def test_changelog_generator_refuses_internal_git_links(tmp_path, history, name):
    git(history, "pack-refs", "--all")
    original = history / ".git" / name
    external = tmp_path / ("external-" + name)
    original.rename(external)
    try:
        original.symlink_to(external, target_is_directory=external.is_dir())
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ChangelogError, match="Связанные"):
        list_changelog_refs(str(history))


def test_changelog_generator_rejects_local_config_include(tmp_path, history):
    external = tmp_path / "external.config"
    external.write_text("[remote \"origin\"]\n    promisor = true\n")
    git(history, "config", "include.path", str(external))
    with pytest.raises(ChangelogError, match="включения"):
        list_changelog_refs(str(history))


def test_changelog_generator_ignores_global_configuration(tmp_path, history, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[malformed\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    assert generate_changelog(str(history), "refs/tags/v1", "HEAD", "v2")["count"] == 5


def test_changelog_generator_refuses_alternate_objects(history):
    (history / ".git/objects/info/alternates").write_text("/synthetic/external\n")
    with pytest.raises(ChangelogError, match="хранилище"):
        list_changelog_refs(str(history))


def test_changelog_generator_rejects_inline_credential(history):
    fixture = "AbCdEf" + "1234567890"
    git(history, "commit", "--allow-empty", "-m", "fix: " + "=".join(("token", fixture)))
    with pytest.raises(ChangelogError, match="секрет") as error:
        generate_changelog(str(history), "refs/tags/v1", "HEAD", "v2")
    assert fixture not in str(error.value)


def test_changelog_generator_limits_metadata(history, monkeypatch):
    monkeypatch.setattr("changelog_generator.MAX_METADATA_ENTRIES", 1)
    with pytest.raises(ChangelogError, match="Слишком много"):
        list_changelog_refs(str(history))
