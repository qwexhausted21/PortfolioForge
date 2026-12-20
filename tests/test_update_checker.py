import hashlib
import io
import time
import sys
from types import SimpleNamespace
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

import update_checker as updater
from local_output import output_directory


TAG = "v9.0.0-beta"
NAME = "PortfolioForge-v9.0.0-beta-linux-x86_64.run"
CONTENT = b"synthetic installer fixture"
DIGEST = hashlib.sha256(CONTENT).hexdigest()


def selection(**changes):
    return {"version": TAG, "name": NAME, "size": len(CONTENT),
            "sha256": DIGEST, "id": 42, **changes}


def release(tag=TAG, prerelease=True, draft=False, **changes):
    name = "PortfolioForge-" + tag + "-linux-x86_64.run"
    def asset(filename, size, asset_id):
        return {"name": filename, "id": asset_id, "size": size, "state": "uploaded",
                "browser_download_url": updater.DOWNLOAD + tag + "/" + filename}
    manifest = f"{DIGEST}  {name}\n".encode()
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft, "body": "# Release",
            "assets": [asset(name, len(CONTENT), 42), asset("SHA256SUMS.txt", len(manifest), 43)], **changes}


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(updater, "sys", SimpleNamespace(platform="linux", executable=sys.executable))
    monkeypatch.setattr(updater.platform, "machine", lambda: "x86_64")


def test_update_checker_version_comparison_and_compatibility():
    v = updater.version_key
    assert v("v0.10.0-beta") > v("v0.9.9")
    assert v("v0.7.0") > v("v0.7.0-rc.2") > v("v0.7.0-beta.9") > v("v0.7.0-alpha")
    assert v("v0.7.0-beta.2") > v("v0.7.0-beta")
    assert v("v0.7.0-beta.10") > v("v0.7.0-beta.2")
    assert v("v01.0.0") is None and v("v1.0.0/evil") is None
    assert updater.installer_name(TAG) == NAME
    assert updater.installer_name(TAG, "win32", "AMD64").endswith("windows-x64-setup.exe")
    assert updater.installer_name(TAG, "linux", "aarch64") is None
    assert updater.installer_name(TAG, "darwin", "x86_64") is None


def test_update_checker_selects_highest_eligible_release(monkeypatch):
    releases = [release("v8.9.0"), release(TAG), release("v99.0.0-beta", draft=True),
                release("v100.0.0-beta", prerelease=False), release("v8.0.0", prerelease=False)]
    monkeypatch.setattr(updater, "_releases", lambda deadline: iter(releases))
    with patch.object(updater, "_read", return_value=f"{DIGEST}  {NAME}\n".encode()) as read:
        result = updater.check_update("v0.7.0-beta")
    assert result["available"] and result["version"] == TAG and result["selection"] == selection()
    assert read.call_args.args[0] == updater.DOWNLOAD + TAG + "/SHA256SUMS.txt"
    assert read.call_args.kwargs["asset"] is True
    with patch.object(updater, "_read", return_value=b"invalid"):
        result = updater.check_update("v0.7.0")
    assert result["version"] == "v8.0.0" and result["selection"] is None


def test_update_checker_no_new_release_and_no_network_download(monkeypatch):
    monkeypatch.setattr(updater, "_releases", lambda deadline: iter([release(TAG)]))
    with patch.object(updater, "_read") as read:
        assert updater.check_update("v9.0.0")["available"] is False
        read.assert_not_called()


@pytest.mark.parametrize("kind", ["missing", "duplicate", "foreign", "too-large", "wrong-platform", "bad-checksum"])
def test_update_checker_refuses_untrusted_asset(monkeypatch, kind):
    item = release()
    if kind == "missing":
        item["assets"].pop(0)
    if kind == "duplicate":
        item["assets"].append(dict(item["assets"][0]))
    if kind == "foreign":
        item["assets"][0]["browser_download_url"] = "https://example.invalid/file"
    if kind == "too-large":
        item["assets"][0]["size"] = updater.MAX_INSTALLER + 1
    if kind == "wrong-platform":
        item["assets"][0]["name"] = "PortfolioForge-v9.0.0-beta-windows-x64-setup.exe"
    monkeypatch.setattr(updater, "_releases", lambda deadline: iter([item]))
    with patch.object(updater, "_read", return_value=b"not a checksum") as read:
        result = updater.check_update("v0.7.0-beta")
    assert result["available"] and result["selection"] is None and result["warning"]
    if kind != "bad-checksum":
        read.assert_not_called()


def test_update_checker_checksum_parser_rejects_duplicate_and_paths():
    for raw in (f"{DIGEST}  {NAME}\n{DIGEST}  {NAME}\n", f"{DIGEST}  ../{NAME}\n",
                f"{DIGEST}  other.run\n"):
        with pytest.raises(updater.UpdateError):
            updater._checksum(raw.encode(), NAME)


class FixtureResponse:
    def __init__(self, content=b"", status=200, headers=None):
        self.content = io.BytesIO(content)
        self.status = status
        self.headers = headers or {}
        self.closed = False

    def getheader(self, name):
        return self.headers.get(name)

    def read1(self, size):
        return self.content.read(size)

    def close(self):
        self.closed = True


def stable_selection():
    return selection(version="v9.0.0", name=updater.installer_name("v9.0.0"))


def test_stable_update_channel_rejects_prerelease(monkeypatch):
    monkeypatch.setattr(updater, "_releases", lambda deadline: iter([release(TAG)]))
    assert not updater.check_update()["available"]
    with pytest.raises(updater.UpdateError):
        updater.validate_selection(selection())
    updater.validate_selection(stable_selection())


def test_update_checker_verified_download_is_exact_and_no_overwrite(tmp_path, monkeypatch):
    selected = stable_selection()
    calls = []
    @contextmanager
    def response(url, limit, **kwargs):
        calls.append(url)
        yield io.BytesIO(CONTENT)
    monkeypatch.setattr(updater, "_network_file", response)
    with output_directory(tmp_path) as directory:
        assert updater.download_update(selected, directory) == DIGEST
        assert (tmp_path / selected["name"]).read_bytes() == CONTENT
        with pytest.raises(FileExistsError):
            updater.download_update(selected, directory)
    assert calls == [updater.DOWNLOAD + selected["version"] + "/" + selected["name"]]
    assert [p.name for p in tmp_path.iterdir()] == [selected["name"]]


@pytest.mark.parametrize("content", [b"x" * len(CONTENT), CONTENT + b"extra", CONTENT[:-1]])
def test_update_checker_bad_hash_or_size_never_publishes(tmp_path, monkeypatch, content):
    @contextmanager
    def response(url, limit, **kwargs):
        yield io.BytesIO(content)
    monkeypatch.setattr(updater, "_network_file", response)
    with output_directory(tmp_path) as directory:
        with pytest.raises(updater.UpdateError):
            updater.download_update(stable_selection(), directory)
    assert not list(tmp_path.iterdir())


def test_update_checker_transport_canonical_and_anonymous(monkeypatch):
    redirect = FixtureResponse(status=302, headers={"Location": "https://release-assets.githubusercontent.com/asset?signature=fixture"})
    final = FixtureResponse(CONTENT)
    first, second = Mock(), Mock()
    first.getresponse.return_value, second.getresponse.return_value = redirect, final
    factory = Mock(side_effect=[first, second])
    monkeypatch.setattr(updater.http.client, "HTTPSConnection", factory)
    monkeypatch.setenv("GITHUB_TOKEN", "dummy_fixture")
    assert updater._read_inline(updater.DOWNLOAD + TAG + "/" + NAME, len(CONTENT), asset=True,
                         deadline=time.monotonic() + 10) == CONTENT
    assert [c.args[0] for c in factory.call_args_list] == ["github.com", "release-assets.githubusercontent.com"]
    for connection in (first, second):
        assert connection.request.call_args.args[0] == "GET"
        headers = connection.request.call_args.kwargs["headers"]
        assert not any(key.casefold() in {"authorization", "cookie"} for key in headers)
        assert "dummy_fixture" not in repr(connection.request.call_args)
        connection.close.assert_called_once()
    assert redirect.closed and final.closed


@pytest.mark.parametrize("location", ["https://example.invalid/file", "http://release-assets.githubusercontent.com/file",
                                      "https://release-assets.githubusercontent.com@evil.invalid/file",
                                      "https://release-assets.githubusercontent.com:443/file"])
def test_update_checker_transport_rejects_foreign_redirect(monkeypatch, location):
    connection = Mock()
    connection.getresponse.return_value = FixtureResponse(status=302, headers={"Location": location})
    factory = Mock(return_value=connection)
    monkeypatch.setattr(updater.http.client, "HTTPSConnection", factory)
    with pytest.raises(updater.UpdateError):
        updater._read_inline(updater.DOWNLOAD + TAG + "/" + NAME, 100, asset=True, deadline=time.monotonic() + 10)
    factory.assert_called_once()
    connection.close.assert_called_once()


def test_update_checker_no_api_redirect(monkeypatch):
    connection = Mock()
    connection.getresponse.return_value = FixtureResponse(status=302, headers={"Location": "https://api.github.com/other"})
    factory = Mock(return_value=connection)
    monkeypatch.setattr(updater.http.client, "HTTPSConnection", factory)
    with pytest.raises(updater.UpdateError):
        updater._read_inline(updater.API + "?page=1", 100, asset=False, deadline=time.monotonic() + 10)
    factory.assert_called_once()


def test_update_checker_absolute_worker_timeout(monkeypatch):
    monkeypatch.setattr(updater, "_worker_command", lambda: [
        sys.executable, "-I", "-S", "-c", "import time; time.sleep(20)"])
    start = time.monotonic()
    with pytest.raises(updater.UpdateError, match="время"):
        updater._read(updater.API + "?page=1", 100, asset=False, deadline=start + 0.3)
    assert time.monotonic() - start < 5


def test_update_checker_worker_environment_isolated_and_bytes_bounded(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "dummy_fixture")
    def run(command, **kwargs):
        assert command[1:3] == ["-I", "-S"]
        assert "GITHUB_TOKEN" not in kwargs["env"]
        assert "dummy_fixture" not in repr(kwargs["input"])
        assert 0 < kwargs["timeout"] <= 10
        kwargs["stdout"].write(b"fixture")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(updater.subprocess, "run", run)
    assert updater._read(updater.API + "?page=1", 7, asset=False,
                         deadline=time.monotonic() + 10) == b"fixture"
    with pytest.raises(updater.UpdateError):
        updater._read(updater.API + "?page=1", 6, asset=False, deadline=time.monotonic() + 10)


def test_update_checker_notes_strip_format_controls(monkeypatch):
    monkeypatch.setattr(updater, "_releases", lambda deadline: iter([release(body="Safe\u202e text\x00\nNext\tline")]))
    with patch.object(updater, "_read", return_value=f"{DIGEST}  {NAME}\n".encode()):
        result = updater.check_update("v0.7.0-beta")
    assert result["notes"] == "Safe text\nNext\tline"
