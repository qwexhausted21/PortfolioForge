"""Tests for app module (FastAPI endpoints)."""

import pytest
from unittest.mock import Mock, patch, AsyncMock, MagicMock, call
from pathlib import Path
import tempfile
import json
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient
from fastapi.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect
import app as app_module
from app import app, _load_repos, _save_repos, _get_last_published_url


TEST_SESSION = "t" * 43


def test_source_data_directory_preserves_checkout(monkeypatch):
    monkeypatch.delenv("PORTFOLIOFORGE_INSTALLED", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert app_module._data_directory() == app_module.BASE_DIR


@pytest.mark.parametrize("platform,variable,product", [
    ("linux", "XDG_DATA_HOME", "portfolioforge"),
    ("win32", "LOCALAPPDATA", "PortfolioForge"),
])
def test_installed_data_directory_is_separate(monkeypatch, tmp_path, platform, variable, product):
    monkeypatch.setenv("PORTFOLIOFORGE_INSTALLED", "1")
    monkeypatch.setenv(variable, str(tmp_path))
    monkeypatch.setattr(sys, "platform", platform)
    assert app_module._data_directory() == tmp_path / product / "data"


def test_frozen_data_directory_and_relative_xdg_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("PORTFOLIOFORGE_INSTALLED", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", "relative")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert app_module._data_directory() == tmp_path / ".local/share/portfolioforge/data"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink fixture")
@pytest.mark.parametrize("linked", ["product", "data", "logs"])
def test_installed_data_directory_rejects_aliases(monkeypatch, tmp_path, linked):
    monkeypatch.setenv("PORTFOLIOFORGE_INSTALLED", "1")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    data = app_module._data_directory()
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = {"product": data.parent, "data": data, "logs": data / "logs"}[linked]
    alias.parent.mkdir(parents=True, exist_ok=True)
    alias.symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError, match="Каталог данных"):
        app_module._prepare_data_directory(data)
    assert list(outside.iterdir()) == []


def local_client(*, authenticated=False, peer="127.0.0.1"):
    async def local_asgi(scope, receive, send):
        if scope["type"] in {"http", "websocket"}:
            scope = {**scope, "client": (peer, 50000)}
        await app(scope, receive, send)

    return TestClient(
        local_asgi, base_url=f"http://{app_module._local_authority()}",
        headers={app_module.SESSION_HEADER: TEST_SESSION} if authenticated else {},
    )


@pytest.fixture
def client(monkeypatch):
    """Create test client."""
    monkeypatch.setattr(app_module, "SESSION_SECRET", TEST_SESSION)
    monkeypatch.setattr(app_module, "publication_tasks", app_module.PublicationTasks())
    return local_client(authenticated=True)


@pytest.fixture
def temp_repos_file():
    """Create temporary repos file for testing."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        f.write('[]')
        temp_path = f.name
    yield temp_path
    Path(temp_path).unlink(missing_ok=True)


class TestReposStorage:
    """Tests for repository storage functions."""

    def test_load_empty_repos(self, temp_repos_file):
        """Test loading empty repos list."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            repos = _load_repos()
            assert repos == []

    def test_save_and_load_repos(self, temp_repos_file):
        """Test saving and loading repos."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            test_repos = [
                {"name": "test1", "url": "https://github.com/user/test1"},
                {"name": "test2", "url": "https://github.com/user/test2"},
            ]
            _save_repos(test_repos)
            loaded = _load_repos()
            assert loaded == test_repos

    def test_get_last_published_url(self, temp_repos_file):
        """Test getting last published URL."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            _save_repos([
                {"name": "old", "url": "https://github.com/user/old", "updated_at": "2024-01-01"},
                {"name": "new", "url": "https://github.com/user/new", "updated_at": "2024-12-01"},
            ])
            url = _get_last_published_url()
            assert url == "https://github.com/user/new"

    def test_get_last_published_url_empty(self, temp_repos_file):
        """Test getting last published URL when empty."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            url = _get_last_published_url()
            assert url is None


class TestEndpoints:
    """Tests for FastAPI endpoints."""

    def test_index(self, client):
        """Test root endpoint returns HTML."""
        pytest.skip("Template rendering fails in test environment without full context")

    def test_select_folder_endpoint(self, client, tmp_path):
        project = tmp_path / "Проект с пробелами"
        project.mkdir()
        window = Mock()
        window.create_file_dialog.return_value = (str(project),)
        with patch("app.desktop_window", window), patch("app.LAST_FOLDER_FILE", tmp_path / "last.json"):
            response = client.post("/select-folder")
            assert response.status_code == 200
            assert response.json() == {"path": str(project), "repo_name": project.name}
            assert client.get("/last-folder").json() == {"folder": str(project)}
        window.create_file_dialog.assert_called_once_with(
            app_module.webview.FileDialog.FOLDER, directory=str(Path.home()), allow_multiple=False
        )

    def test_select_folder_cancelled(self, client, tmp_path):
        window = Mock()
        window.create_file_dialog.return_value = None
        history = tmp_path / "last.json"
        history.write_text(json.dumps({"folder": str(tmp_path)}), encoding="utf-8")
        before = history.read_bytes()
        with patch("app.desktop_window", window), patch("app.LAST_FOLDER_FILE", history):
            assert client.post("/select-folder").json() == {"path": "", "cancelled": True}
        assert history.read_bytes() == before

    def test_select_folder_outside_home(self, client, tmp_path):
        window = Mock()
        window.create_file_dialog.return_value = [str(tmp_path)]
        with patch("app.desktop_window", window), patch("app.LAST_FOLDER_FILE", tmp_path / "last.json"):
            assert client.post("/select-folder").json()["path"] == str(tmp_path)

    def test_select_folder_requires_native_window_and_session(self, client):
        with patch("app.desktop_window", None):
            assert client.post("/select-folder").status_code == 503
        window = Mock()
        with patch("app.desktop_window", window):
            assert local_client().post("/select-folder").status_code == 401
            assert client.post("/select-folder", headers={"Origin": "null"}).status_code == 403
            window.create_file_dialog.assert_not_called()

    def test_select_folder_error_releases_lock(self, client, tmp_path):
        window = Mock()
        window.create_file_dialog.side_effect = [RuntimeError("private diagnostic"), (str(tmp_path),)]
        with patch("app.desktop_window", window), patch("app.LAST_FOLDER_FILE", tmp_path / "last.json"):
            response = client.post("/select-folder")
            assert response.status_code == 500 and "private diagnostic" not in response.text
            assert client.post("/select-folder").status_code == 200

    def test_select_folder_concurrent_dialog_is_rejected(self, client, tmp_path):
        from threading import Event
        from concurrent.futures import ThreadPoolExecutor
        entered, release = Event(), Event()
        window = Mock()
        def choose(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return None
        window.create_file_dialog.side_effect = choose
        with patch("app.desktop_window", window), patch("app.LAST_FOLDER_FILE", tmp_path / "last.json"):
            with ThreadPoolExecutor(1) as pool:
                first = pool.submit(client.post, "/select-folder")
                try:
                    assert entered.wait(5)
                    assert client.post("/select-folder").status_code == 409
                    assert client.get("/publish/status").status_code == 200
                finally:
                    release.set()
                assert first.result(timeout=5).json()["cancelled"]
        window.create_file_dialog.assert_called_once()

    def test_generate_readme_endpoint(self, client):
        """Test generate-readme endpoint."""
        response = client.post(
            "/generate-readme",
            json={
                "project_name": "TestProject",
                "description": "Test description",
                "tech_stack": "Python, FastAPI",
                "demo_link": "",
                "private": False
            }
        )
        assert response.status_code == 200
        data = response.json()
        assert "content" in data
        assert "# TestProject" in data["content"]

    def test_publish_invalid_project_name(self, client):
        """Test publish rejects invalid project name on backend."""
        response = client.post(
            "/publish",
            json={
                "project_name": "Invalid Name!",
                "description": "",
                "tech_stack": "",
                "demo_link": "",
                "private": False,
                "folder_path": "/tmp/somefolder",
            },
        )
        assert response.status_code == 400
        data = response.json()
        assert "error" in data

    def test_publish_force_requires_expected_remote_oid(self, client):
        response = client.post("/publish", json={
            "project_name": "my-portfolio",
            "folder_path": "/not-used",
            "update_if_exists": True,
            "force_push": True,
        })
        assert response.status_code == 400
        assert "SHA" in response.json()["error"]

    def test_legacy_pull_rebase_cannot_touch_user_checkout(self, client, tmp_path):
        with patch("subprocess.run") as git:
            response = client.post("/git/pull-rebase", json={"folder_path": str(tmp_path)})
        assert response.status_code == 410
        assert "/publish" in response.json()["error"]
        git.assert_not_called()

    def test_publish_defers_readme_write_to_manager(self, client, tmp_path):
        readme = tmp_path / "README.md"
        readme.write_text("local edits", encoding="utf-8")
        manager = Mock()
        manager.preflight.return_value = {"ok": True, "errors": [], "warnings": []}
        manager.create_and_push_repo.side_effect = ValueError("preflight failed")

        def thread(*, target, daemon):
            return Mock(start=target)

        with patch("app.GitHubManager", return_value=manager), \
             patch("app.log_info"), patch("app.ws_loop", None), \
             patch("app.threading.Thread", side_effect=thread):
            response = client.post("/publish", json={
                "project_name": "project",
                "folder_path": str(tmp_path),
                "readme_content": "new content",
            })
        assert response.status_code == 200
        assert manager.create_and_push_repo.call_args.kwargs["readme_content"] == "new content"
        assert readme.read_text(encoding="utf-8") == "local edits"

    def test_publish_valid_project_name(self, client, tmp_path):
        """A valid local preflight with warnings still starts publication."""
        with patch("app.GitHubManager") as manager, patch("app.threading.Thread") as thread:
            manager.return_value.preflight.return_value = {"ok": True, "errors": [], "warnings": ["optional"]}
            response = client.post(
                "/publish", json={"project_name": "my-portfolio", "folder_path": str(tmp_path)},
            )
        assert response.status_code == 200
        thread.return_value.start.assert_called_once()

    def test_preflight_returns_results_and_does_not_start_publication(self, client, tmp_path):
        from github_manager import GitHubManager
        import subprocess
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "dummy_token"
        manager.github = Mock()
        manager._run_git = Mock(return_value=subprocess.CompletedProcess([], 0, "main", ""))
        with patch("app.GitHubManager", return_value=manager), patch("app.threading.Thread") as thread:
            response = client.post("/publish/preflight", json={"project_name": " project ", "folder_path": str(tmp_path)})
        assert response.status_code == 200
        assert response.json()["ok"] is True and response.json()["warnings"]
        assert response.headers["cache-control"] == "no-store"
        manager.github.get_user.assert_not_called()
        thread.assert_not_called()

    def test_manual_preflight_serializes_retries_until_cleanup(self, client, tmp_path):
        from threading import Event
        from concurrent.futures import ThreadPoolExecutor
        entered, release = Event(), Event()
        manager = Mock()
        manager.preflight.return_value = {"ok": True, "errors": [], "warnings": []}

        def cleanup():
            entered.set()
            assert release.wait(5)

        manager.github.close.side_effect = cleanup
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager), ThreadPoolExecutor(1) as pool:
            first = pool.submit(client.post, "/publish/preflight", json=payload)
            try:
                assert entered.wait(5)
                retry = client.post("/publish/preflight", json=payload)
                assert retry.status_code == 409 and retry.json()["ok"] is False
                assert client.get("/publish/status").status_code == 200
                manager.preflight.assert_called_once()
            finally:
                release.set()
            assert first.result(timeout=5).json()["ok"] is True
            assert client.post("/publish/preflight", json=payload).json()["ok"] is True

    def test_manual_preflight_exception_releases_lock(self, client, tmp_path):
        manager = Mock()
        manager.preflight.side_effect = [
            RuntimeError("private diagnostic"),
            {"ok": True, "errors": [], "warnings": []},
        ]
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager):
            first = client.post("/publish/preflight", json=payload)
            assert not first.json()["ok"] and "private diagnostic" not in first.text
            assert client.post("/publish/preflight", json=payload).json()["ok"]
        assert manager.github.close.call_count == 2

    def test_scan_deadline_blocks_direct_publish(self, client, tmp_path, monkeypatch):
        from github_manager import GitHubManager
        import project_scan
        import subprocess
        monkeypatch.setattr(project_scan, "SCAN_TIMEOUT", 0)
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "dummy_fixture_token"
        manager.github = Mock()
        manager._run_git = Mock(return_value=subprocess.CompletedProcess([], 0, "main", ""))
        with patch("app.GitHubManager", return_value=manager), patch("app.threading.Thread") as thread:
            response = client.post("/publish", json={
                "project_name": "project", "folder_path": str(tmp_path),
            })
        assert response.status_code == 400
        assert response.json()["job"]["state"] == "failed"
        assert any("Превышено время" in message for message in response.json()["errors"])
        manager.github.get_user.assert_not_called()
        thread.assert_not_called()

    def test_publish_rechecks_and_blocks_critical_error(self, client, tmp_path):
        result = {"ok": False, "errors": ["Папка не найдена"], "warnings": ["Нет описания"]}
        with patch("app.GitHubManager") as manager, patch("app.threading.Thread") as thread:
            manager.return_value.preflight.side_effect = [
                {"ok": True, "errors": [], "warnings": []}, result,
            ]
            data = {"project_name": "project", "folder_path": str(tmp_path)}
            assert client.post("/publish/preflight", json=data).json()["ok"] is True
            response = client.post("/publish", json=data)
        assert response.status_code == 400
        assert {key: response.json()[key] for key in (*result, "error")} == {**result, "error": result["errors"][0]}
        assert response.json()["job"]["state"] == "failed"
        manager.return_value.create_and_push_repo.assert_not_called()
        thread.assert_not_called()

    def test_content_preflight_and_direct_publish_block_secret_without_leak(self, client, tmp_path, caplog):
        from github_manager import GitHubManager
        token = "ghp_" + "Z" * 36
        path = tmp_path / "settings.txt"
        path.write_text(token, encoding="utf-8")
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "dummy_fixture_token"
        manager.github = Mock()
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager), patch("app.threading.Thread") as thread:
            preflight = client.post("/publish/preflight", json=payload)
            publish = client.post("/publish", json=payload)
        assert preflight.status_code == 200 and preflight.json()["ok"] is False
        assert publish.status_code == 400 and publish.json()["ok"] is False
        assert any("settings.txt" in e for e in preflight.json()["errors"])
        assert token not in preflight.text and token not in publish.text and token not in caplog.text
        thread.assert_not_called()
        manager.github.get_user.assert_not_called()
        assert path.read_text(encoding="utf-8") == token

    def test_content_warning_allows_publish_and_secret_readme_blocks(self, client, tmp_path):
        from github_manager import GitHubManager
        (tmp_path / "build").mkdir()
        (tmp_path / "build" / "output.bin").write_bytes(b"fixture")
        manager = GitHubManager.__new__(GitHubManager)
        manager.token = "dummy_fixture_token"
        manager.github = Mock()
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager), patch("app.threading.Thread") as thread:
            result = client.post("/publish/preflight", json=payload).json()
            assert result["ok"] and any("build/output.bin" in w for w in result["warnings"])
            assert client.post("/publish", json=payload).status_code == 200
            thread.return_value.start.assert_called_once()
            # Complete the synthetic worker before attempting a new publication.
            job = app_module.publication_tasks.snapshot()["job"]
            app_module.publication_tasks.finish(job["id"], "failed", "fixture")
            thread.reset_mock()
            token = "ghp_" + "Z" * 36
            response = client.post("/publish", json={**payload, "readme_content": token})
            assert response.status_code == 400 and token not in response.text
            thread.assert_not_called()
        manager.github.get_user.assert_not_called()

    @pytest.mark.parametrize("data", [[], {"folder_path": 123}, {"force_push": "true"}, {"private": []}])
    @pytest.mark.parametrize("path", ["/publish/preflight", "/publish"])
    def test_malformed_publish_payload(self, client, data, path):
        with patch("app.GitHubManager") as manager:
            response = client.post(path, json=data)
        assert response.status_code == 400 and response.json()["ok"] is False
        manager.assert_not_called()

    def test_generate_readme_missing_name(self, client):
        """Test generate-readme with missing project name."""
        response = client.post(
            "/generate-readme",
            json={"project_name": "", "description": "", "tech_stack": "", "demo_link": "", "private": False}
        )
        assert response.status_code == 400
        data = response.json()
        assert "error" in data

    def test_validate_token_endpoint(self, client):
        """Test validate-token endpoint."""
        with patch("app.GitHubManager") as mock_manager_class:
            mock_manager = Mock()
            mock_manager_class.return_value = mock_manager
            mock_manager.token = None
            mock_manager.profile_account.return_value = {"id": 123, "login": "testuser"}

            response = client.post("/validate-token", json={"token": "dummy_test"})
            assert response.status_code == 200
            data = response.json()
            assert data["ok"] is True
            assert "testuser" in data["message"]

    def test_validate_token_invalid(self, client):
        """Test validate-token with invalid token."""
        with patch("app.GitHubManager") as mock_manager_class:
            mock_manager = Mock()
            mock_manager_class.return_value = mock_manager
            mock_manager.profile_account.side_effect = app_module.RepositorySettingsError("Неверный токен", 401)

            response = client.post("/validate-token", json={"token": "dummy_invalid_fixture"})
            mock_manager.profile_account.assert_called_once_with()
            assert response.json()["message"] == "Неверный токен"
            assert response.status_code == 200
            data = response.json()
            assert data["ok"] is False

    def test_save_token_endpoint(self, client):
        """Test save-token endpoint."""
        with patch("app.GitHubManager") as mock_manager_class:
            mock_manager = Mock()
            mock_manager_class.return_value = mock_manager
            mock_manager.validate_token.return_value = (True, "OK")

            response = client.post("/save-token", json={"token": "dummy_newtoken"})
            assert response.status_code == 200
            data = response.json()
            assert data["ok"] is True
            mock_manager.save_token.assert_called_once_with("dummy_newtoken")
            assert mock_manager.method_calls[:2] == [
                call.validate_token("dummy_newtoken"), call.save_token("dummy_newtoken")
            ]

    def test_invalid_token_does_not_replace_saved_token(self, client):
        with patch("app.GitHubManager") as manager:
            manager.return_value.validate_token.return_value = (False, "Неверный токен")
            response = client.post("/save-token", json={"token": "dummy_invalid"})
        assert response.status_code == 400
        manager.return_value.save_token.assert_not_called()

    def test_repos_list_endpoint(self, client, temp_repos_file):
        """Test repos list endpoint."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            _save_repos([{"name": "test", "url": "https://github.com/user/test"}])
            response = client.get("/repos")
            assert response.status_code == 200
            data = response.json()
            assert len(data) == 1
            assert data[0]["name"] == "test"

    def test_add_repo_endpoint(self, client, temp_repos_file):
        """Test add repo endpoint."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            response = client.post(
                "/repos",
                json={"name": "newrepo", "url": "https://github.com/user/newrepo"}
            )
            assert response.status_code == 200
            data = response.json()
            assert data["ok"] is True

    def test_delete_repo_endpoint(self, client, temp_repos_file):
        """Test delete repo endpoint."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            _save_repos([{"name": "todelete", "url": "https://github.com/user/todelete"}])
            response = client.delete("/repos/todelete")
            assert response.status_code == 200
            data = response.json()
            assert data["ok"] is True

    def test_delete_github_repo_endpoint(self, client, temp_repos_file):
        """Test delete-github endpoint removes repo from GitHub and library."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            _save_repos([{"name": "todelete", "full_name": "user/todelete", "url": "https://github.com/user/todelete"}])
            with patch("app.GitHubManager") as mock_manager_class:
                mock_manager = Mock()
                mock_manager_class.return_value = mock_manager
                mock_manager.delete_repo.return_value = (True, "Репозиторий 'user/todelete' удалён с GitHub.")

                response = client.delete("/repos/todelete/delete-github")
                assert response.status_code == 200
                data = response.json()
                assert data["ok"] is True
                mock_manager.delete_repo.assert_called_once_with("user/todelete")

                # Репозиторий должен быть удалён из локальной библиотеки
                repos = _load_repos()
                assert len(repos) == 0

    def test_delete_github_repo_endpoint_not_found(self, client, temp_repos_file):
        """Test delete-github endpoint returns 404 when repo not in library."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            response = client.delete("/repos/nonexistent/delete-github")
            assert response.status_code == 404

    def test_last_folder_endpoint(self, client, temp_repos_file, tmp_path):
        """Test last-folder endpoint returns saved folder."""
        with patch("app.LAST_FOLDER_FILE", Path(temp_repos_file)):
            Path(temp_repos_file).write_text(json.dumps({"folder": str(tmp_path)}), encoding="utf-8")
            response = client.get("/last-folder")
            assert response.status_code == 200
            data = response.json()
            assert data["folder"] == str(tmp_path)

    @pytest.mark.parametrize("saved", [r"G:\BaoCode Projects\old", "relative/path", "/nonexistent-pf-fixture", 123])
    def test_last_folder_ignores_invalid_or_foreign_paths(self, client, tmp_path, saved):
        history = tmp_path / "last.json"
        history.write_text(json.dumps({"folder": saved}), encoding="utf-8")
        before = history.read_bytes()
        with patch("app.LAST_FOLDER_FILE", history):
            assert client.get("/last-folder").json() == {"folder": None}
        assert history.read_bytes() == before

    def test_last_folder_endpoint_empty(self, client, temp_repos_file):
        """Test last-folder endpoint when no folder saved."""
        with patch("app.LAST_FOLDER_FILE", Path(temp_repos_file)):
            Path(temp_repos_file).write_text("{}", encoding="utf-8")
            response = client.get("/last-folder")
            assert response.status_code == 200
            data = response.json()
            assert data["folder"] is None

    def test_publish_cancel_no_active(self, client):
        """An unknown job cannot cancel any publication."""
        response = client.post("/publish/cancel", json={"id": "a" * 32})
        assert response.status_code == 409
        data = response.json()
        assert data["ok"] is False

    def test_last_published_endpoint(self, client, temp_repos_file):
        """Test last-published endpoint."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            _save_repos([{"name": "test", "url": "https://github.com/user/test", "updated_at": "2024-12-01"}])
            response = client.get("/last-published")
            assert response.status_code == 200
            data = response.json()
            assert data["url"] == "https://github.com/user/test"

    def test_repo_details_endpoint(self, client, temp_repos_file):
        """Test repo details endpoint for auto-fill."""
        with patch("app.REPOS_FILE", Path(temp_repos_file)):
            _save_repos([{"name": "testrepo", "full_name": "user/testrepo", "description": "Test desc", "url": "https://github.com/user/testrepo", "private": False}])
            with patch("app.GitHubManager") as mock_manager_class:
                mock_manager = Mock()
                mock_manager_class.return_value = mock_manager
                mock_manager.github = None

                response = client.get("/repos/testrepo/details")
                assert response.status_code == 200
                data = response.json()
                assert data["ok"] is True
                assert data["repo"]["name"] == "testrepo"


class TestLocalSession:
    @pytest.mark.parametrize(("method", "path"), [
        ("POST", "/publish"), ("POST", "/publish/preflight"), ("POST", "/publish/cancel"),
        ("GET", "/publish/status"), ("POST", "/publish/resolve"),
        ("DELETE", "/repos/example/delete-github"), ("DELETE", "/repos/example"),
        ("POST", "/repos/manual"), ("GET", "/user-repos"),
        ("POST", "/validate-token"), ("POST", "/save-token"),
        ("POST", "/readme/load"), ("POST", "/select-folder"),
        ("POST", "/select-markdown"),
        ("GET", "/last-folder"), ("GET", "/repos/tags"),
        ("GET", "/repos/branches"),
        ("POST", "/repos/releases/v1"), ("POST", "/repos/releases/v1/body"),
        ("POST", "/repos/releases/v1/assets"),
        ("DELETE", "/repos/releases/v1/assets/123"),
    ])
    def test_protected_routes_require_session(self, client, method, path):
        with patch("app.GitHubManager") as manager:
            response = local_client().request(method, path)
        assert response.status_code == 401
        manager.assert_not_called()

    def test_public_shell_and_assets_never_include_session(self, client):
        public = local_client()
        for path in ("/", "/static/script.js"):
            response = public.get(path)
            assert response.status_code == 200
            assert TEST_SESSION not in response.text
            assert response.headers["X-Frame-Options"] == "DENY"
        assert public.get("/").headers["cache-control"] == "no-store"

    @pytest.mark.parametrize("headers", [
        {"Origin": "https://example.invalid"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": "null"},
        {"Host": "rebound.example.invalid"},
        {"Host": "rebound.example.invalid", "X-Forwarded-Host": "127.0.0.1"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ])
    def test_untrusted_host_or_origin_rejected_even_with_session(self, client, headers):
        with patch("app.GitHubManager") as manager:
            response = client.post("/save-token", headers=headers)
        assert response.status_code == 403
        assert "access-control-allow-origin" not in response.headers
        manager.assert_not_called()

    def test_nonlocal_peer_cannot_spoof_forwarded_headers(self, client):
        response = local_client(authenticated=True, peer="192.0.2.12").get(
            "/last-folder", headers={"X-Forwarded-For": "127.0.0.1"},
        )
        assert response.status_code == 403

    def test_query_cookie_and_wrong_header_are_not_credentials(self, client):
        public = local_client()
        public.cookies.set(app_module.SESSION_HEADER, TEST_SESSION)
        response = public.get("/last-folder", params={"session": TEST_SESSION})
        assert response.status_code == 401
        response = public.get("/last-folder", headers={app_module.SESSION_HEADER: "wrong"})
        assert response.status_code == 401

    def test_rejects_duplicate_session_headers(self, client):
        response = local_client().get("/last-folder", headers=[
            (app_module.SESSION_HEADER, TEST_SESSION),
            (app_module.SESSION_HEADER, TEST_SESSION),
        ])
        assert response.status_code == 401

    def test_same_origin_session_allows_api_and_disables_caching(self, client, tmp_path):
        path = tmp_path / "last-folder.json"
        path.write_text(json.dumps({"folder": str(tmp_path)}), encoding="utf-8")
        with patch("app.LAST_FOLDER_FILE", path):
            response = client.get("/last-folder", headers={
                "Origin": f"http://{app_module._local_authority()}",
                "Sec-Fetch-Site": "same-origin",
            })
        assert response.status_code == 200
        assert response.json() == {"folder": str(tmp_path)}
        assert response.headers["cache-control"] == "no-store"

    def test_browser_csrf_form_and_preflight_are_rejected(self, client):
        public = local_client()
        for method in ("POST", "OPTIONS"):
            response = public.request(method, "/publish", headers={
                "Origin": "https://example.invalid",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": app_module.SESSION_HEADER,
                "Content-Type": "application/x-www-form-urlencoded",
            }, content="project_name=unauthorized")
            assert response.status_code == 403
            assert "access-control-allow-origin" not in response.headers


class TestWebSocket:

    def test_ws_logs_connection(self, client):
        origin = f"http://{app_module._local_authority()}"
        with patch("app.log_buffer", [{"type": "log", "message": "test history"}]), local_client().websocket_connect(
            f"ws://{app_module._local_authority()}/ws/logs", headers={"Origin": origin},
            subprotocols=[app_module.WS_PROTOCOL, TEST_SESSION],
        ) as ws:
            assert ws.accepted_subprotocol == app_module.WS_PROTOCOL
            assert ws.receive_json() == {"type": "publication", "version": 0, "job": None}
            assert ws.receive_json() == {"type": "log", "message": "test history"}

    @pytest.mark.parametrize("invalid", ["missing_secret", "wrong_secret", "origin", "no_origin", "host", "peer"])
    def test_ws_rejects_before_subscribing(self, client, invalid):
        headers = {"Origin": f"http://{app_module._local_authority()}"}
        protocols = [app_module.WS_PROTOCOL, TEST_SESSION]
        if invalid == "missing_secret":
            protocols.pop()
        elif invalid == "wrong_secret":
            protocols[-1] = "wrong"
        elif invalid == "origin":
            headers["Origin"] = "https://example.invalid"
        elif invalid == "no_origin":
            headers.clear()
        elif invalid == "host":
            headers["Host"] = "rebound.example.invalid"
        peer = "192.0.2.12" if invalid == "peer" else "127.0.0.1"
        with patch("app.ws_clients", set()) as clients:
            with pytest.raises(WebSocketDisconnect) as denied:
                with local_client(peer=peer).websocket_connect(
                    f"ws://{app_module._local_authority()}/ws/logs",
                    headers=headers, subprotocols=protocols,
                ):
                    pytest.fail("Untrusted websocket was accepted")
            assert denied.value.code == 1008
            assert not clients


class TestDesktopSession:
    def test_cli_refuses_non_loopback_binding(self, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["app.py", "--host", "0.0.0.0"])
        with pytest.raises(SystemExit, match="2"):
            app_module.parse_cli_args()

    def test_desktop_reserves_port_and_provisions_only_expected_origin(self, client, monkeypatch):
        monkeypatch.setattr(app_module, "HOST", "127.0.0.1")
        monkeypatch.setattr(app_module, "PORT", 0)
        monkeypatch.setattr(sys, "argv", ["app.py", "--host", "localhost", "--port", "0"])
        listener = MagicMock()
        listener.getsockname.return_value = ("127.0.0.1", 51234)
        window = MagicMock()
        loaded_event = window.events.loaded

        def create_window(*args, **kwargs):
            listener.bind.assert_called_once_with(("127.0.0.1", 0))
            listener.listen.assert_called_once()
            assert kwargs["url"] == "http://127.0.0.1:51234/"
            return window

        with patch("app.socket.socket", return_value=listener), \
             patch("app.uvicorn.Config") as config, patch("app.uvicorn.Server") as server, \
             patch("app.threading.Thread") as thread, \
             patch("app.webview.create_window", side_effect=create_window), \
             patch("app.webview.start") as start:
            listener.__enter__.return_value = listener
            app_module.main()
        assert config.call_args.kwargs["proxy_headers"] is False
        assert config.call_args.kwargs["access_log"] is False
        assert thread.call_args.kwargs["target"] == server.return_value.run
        assert thread.call_args.kwargs["kwargs"] == {"sockets": [listener]}
        start.assert_called_once_with(debug=False, private_mode=True)
        window.run_js.assert_not_called()
        loaded_event.__iadd__.call_args.args[0]()
        script = window.run_js.call_args.args[0]
        assert script.startswith('if (this.top === this && this.location.origin === "http://127.0.0.1:51234"')
        assert "this.location.pathname === '/'" in script
        assert f'this.portfolioForgeStart("{TEST_SESSION}")' in script


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestReleaseAndMetadata:
    def test_release_conflict_has_safe_status_and_closes_client(self, client):
        from github_manager import ReleaseConflictError
        manager = Mock()
        manager.create_release.side_effect = ReleaseConflictError("Тег уже существует.")
        with patch("app.GitHubManager", return_value=manager):
            response = client.post("/repos/releases/v1?full_name=user/project", json={"body": "# Changes"})
        assert response.status_code == 409
        assert response.json()["error"] == "Тег уже существует."
        manager.create_release.assert_called_once_with("v1", "# Changes", use_existing_tag=False)
        manager.github.close.assert_called_once()

    def test_release_explicit_reuse_and_secret_body_validation(self, client):
        manager = Mock()
        manager.create_release.return_value = (True, "Created")
        route = "/repos/releases/v1?full_name=user/project"
        fixture = "ghp_" + "Z" * 36
        with patch("app.GitHubManager", return_value=manager):
            invalid = client.post(route, json={"body": fixture, "use_existing_tag": True})
            assert invalid.status_code == 400 and fixture not in invalid.text
            assert client.post(route + "", json={"tag_name": "other", "body": "Changes"}).status_code == 400
            assert client.post(route, json={"body": "Changes", "use_existing_tag": "true"}).status_code == 400
            assert client.post("/repos/releases/v1?full_name=user/..", json={"body": "Changes"}).status_code == 400
            response = client.post(route, json={"body": "Изменения", "use_existing_tag": True})
        assert response.status_code == 200 and response.json()["ok"]
        manager.create_release.assert_called_once_with("v1", "Изменения", use_existing_tag=True)

    def test_release_duplicate_concurrent_request_is_rejected(self, client):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        entered, release = Event(), Event()
        manager = Mock()
        def create(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return True, "Created"
        manager.create_release.side_effect = create
        route = "/repos/releases/v1?full_name=user/project"
        with patch("app.GitHubManager", return_value=manager), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(client.post, route, json={"body": "# Changes"})
            try:
                assert entered.wait(5)
                assert client.post(route, json={"body": "# Changes"}).status_code == 409
                assert client.get("/publish/status").status_code == 200
            finally:
                release.set()
            assert pending.result(timeout=5).status_code == 200
        manager.create_release.assert_called_once()

    def test_update_changelog_validates_text_before_remote_call(self, client):
        manager = Mock()
        manager.update_release_body.return_value = (True, "Saved")
        route = "/repos/releases/v1/body?full_name=user/project"
        with patch("app.GitHubManager", return_value=manager):
            assert client.post(route, json={"body": 123}).status_code == 400
            assert client.post(route, json={"body": "ghp_" + "Z" * 36}).status_code == 400
            assert client.post(route, json={"body": "# Исправления"}).status_code == 200
        manager.update_release_body.assert_called_once_with("user/project", "v1", "# Исправления")
        manager.github.close.assert_called_once()

    def test_changelog_failure_keeps_safe_message_and_releases_mutation_lock(self, client):
        manager = Mock()
        manager.update_release_body.side_effect = [(False, "Релиз не найден."), (True, "Saved")]
        route = "/repos/releases/v1/body?full_name=user/project"
        with patch("app.GitHubManager", return_value=manager):
            first = client.post(route, json={"body": "# Changes"})
            assert first.status_code == 502 and first.json()["message"] == "Релиз не найден."
            assert app_module._release_create_lock.acquire(blocking=False)
            try:
                assert client.post(route, json={"body": "# Changes"}).status_code == 409
            finally:
                app_module._release_create_lock.release()
            assert client.post(route, json={"body": "# Changes"}).status_code == 200
        assert manager.update_release_body.call_count == manager.github.close.call_count == 2

    def test_branch_lookup_is_authenticated_read_only_and_validates_name(self, client):
        manager = Mock()
        manager.list_publication_branches.return_value = ["main", "feature/test"]
        with patch("app.GitHubManager", return_value=manager):
            assert local_client().get("/repos/branches?name=project").status_code == 401
            assert client.get("/repos/branches?name=project", headers={"Origin": "null"}).status_code == 403
            assert client.get("/repos/branches?name=..").status_code == 400
            assert client.get("/repos/branches?name=user/project").status_code == 400
            result = client.get("/repos/branches?name=project")
        assert result.json() == {"branches": ["main", "feature/test"]}
        manager.list_publication_branches.assert_called_once_with("project")
        manager.create_and_push_repo.assert_not_called()
        manager.github.close.assert_called_once()

    def test_readme_load_returns_metadata_without_changing_file(self, client, tmp_path):
        path = tmp_path / "README.md"
        content = "# Project\n\n## Описание\nЛокальное приложение.\n\n## Стек технологий\n- Python\n- FastAPI"
        path.write_text(content, encoding="utf-8")
        result = client.post("/readme/load", json={"folder_path": str(tmp_path)})
        assert result.json() == {"content": content, "metadata": {
            "description": "Локальное приложение.", "tech_stack": "Python, FastAPI"}}
        assert path.read_text(encoding="utf-8") == content


class TestPublicationLifecycle:
    @staticmethod
    def manager():
        manager = Mock()
        manager.preflight.return_value = {"ok": True, "errors": [], "warnings": []}
        manager.publication_cancelled = False
        manager.last_repo_url = None
        return manager

    @staticmethod
    def wait_state(client, *states):
        import time
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snapshot = client.get("/publish/status").json()
            if snapshot["job"] and snapshot["job"]["state"] in states:
                return snapshot
            time.sleep(0.01)
        pytest.fail(f"Expected {states}, last state {snapshot}")

    def test_validation_reserves_slot_and_can_cancel(self, client, tmp_path):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        entered, release = Event(), Event()
        manager = self.manager()
        result = manager.preflight.return_value

        def validate(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return result

        manager.preflight.side_effect = validate
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager), ThreadPoolExecutor(1) as pool:
            future = pool.submit(client.post, "/publish", json=payload)
            try:
                assert entered.wait(5)
                current = client.get("/publish/status").json()
                assert current["job"]["state"] == "validating"
                assert client.post("/publish", json=payload).status_code == 409
                job_id = current["job"]["id"]
                assert client.post("/publish/cancel", json={"id": job_id}).json()["job"]["state"] == "cancelling"
                assert client.post("/publish", json=payload).status_code == 409
            finally:
                release.set()
            assert future.result(timeout=5).json()["job"]["state"] == "cancelled"
            manager.create_and_push_repo.assert_not_called()
        assert client.get("/publish/status").json()["job"]["state"] == "cancelled"

    @pytest.mark.parametrize("outcome", ["succeeded", "uncertain"])
    def test_irreversible_boundary_refuses_late_cancel_and_keeps_slot(self, client, tmp_path, outcome):
        from threading import Event
        entered, release = Event(), Event()
        manager = self.manager()
        callbacks = []

        def execute(*args, **kwargs):
            callbacks.append(kwargs["progress_callback"])
            kwargs["before_remote_mutation"]()
            kwargs["progress_callback"](100, "fixture progress")
            entered.set()
            assert release.wait(5)
            assert not kwargs["cancel_event"].is_set()
            if outcome == "uncertain":
                raise RuntimeError("synthetic-secret-error")
            manager.last_repo_url = "https://github.com/user/project"

        manager.create_and_push_repo.side_effect = execute
        payload = {"project_name": "project", "folder_path": str(tmp_path), "request_id": "a" * 32}
        with patch("app.GitHubManager", return_value=manager), patch("app.REPOS_FILE", tmp_path / "history.json"):
            response = client.post("/publish", json=payload)
            job_id = response.json()["job"]["id"]
            try:
                assert entered.wait(5)
                snap = client.get("/publish/status").json()
                assert snap["job"]["state"] == "committing"
                assert snap["job"]["percent"] == 99 and not snap["job"]["cancellable"]
                assert client.post("/publish/cancel", json={"id": job_id}).status_code == 409
                assert client.post("/publish", json=payload).status_code == 409
            finally:
                release.set()
            terminal = self.wait_state(client, outcome)
            assert terminal["job"]["id"] == job_id
            assert "synthetic-secret-error" not in repr(terminal)
            assert terminal["job"]["url"] == (manager.last_repo_url if outcome == "succeeded" else None)
            assert client.post("/publish/cancel", json={"id": job_id}).status_code == 409

            # Another job now owns the slot. Neither old callbacks nor old
            # cancellation requests may affect it.
            entered.clear()
            release.clear()
            new = client.post("/publish", json={**payload, "request_id": "b" * 32}).json()
            assert new["job"]["id"] != job_id
            try:
                assert entered.wait(5)
                before = client.get("/publish/status").json()
                callbacks[0](99, "stale")
                assert client.post("/publish/cancel", json={"id": job_id}).status_code == 409
                assert client.get("/publish/status").json() == before
            finally:
                release.set()
            self.wait_state(client, outcome)

    def test_cancel_running_waits_for_worker_and_releases_after_cleanup(self, client, tmp_path):
        from threading import Event
        from github_manager import PublicationCancelled
        entered, cleanup, release = Event(), Event(), Event()
        manager = self.manager()

        def execute(*args, **kwargs):
            entered.set()
            assert kwargs["cancel_event"].wait(5)
            with pytest.raises(PublicationCancelled):
                kwargs["before_remote_mutation"]()
            cleanup.set()
            assert release.wait(5)
            manager.publication_cancelled = True

        manager.create_and_push_repo.side_effect = execute
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager):
            job_id = client.post("/publish", json=payload).json()["job"]["id"]
            try:
                assert entered.wait(5)
                assert client.post("/publish/cancel", json={"id": job_id}).status_code == 200
                assert cleanup.wait(5)
                assert client.post("/publish", json=payload).status_code == 409
                assert client.get("/publish/status").json()["job"]["state"] == "cancelling"
            finally:
                release.set()
            self.wait_state(client, "cancelled")
        assert manager.last_repo_url is None

    def test_worker_and_thread_start_failures_release_slot(self, client, tmp_path):
        manager = self.manager()
        manager.create_and_push_repo.side_effect = RuntimeError("private-error-marker")
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager):
            with patch("app.threading.Thread", side_effect=RuntimeError("thread unavailable")):
                response = client.post("/publish", json=payload)
            assert response.status_code == 500
            assert response.json()["job"]["state"] == "failed"
            first = response.json()["job"]["id"]
            response = client.post("/publish", json=payload)
            assert response.status_code == 200 and response.json()["job"]["id"] != first
            result = self.wait_state(client, "failed")
            assert "private-error-marker" not in repr(result)
            assert result["job"]["url"] is None

    def test_cancel_and_boundary_are_atomic(self, client):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from github_manager import PublicationCancelled
        tasks = app_module.publication_tasks
        for _ in range(20):
            job_id, event, _ = tasks.reserve(None)
            assert tasks.start(job_id)
            gate = Barrier(2)

            def cancel():
                gate.wait(timeout=3)
                return tasks.cancel(job_id)[0]

            def remote():
                gate.wait(timeout=3)
                try:
                    tasks.begin_remote(job_id)
                    return True
                except PublicationCancelled:
                    return False

            with ThreadPoolExecutor(2) as pool:
                a, b = pool.submit(cancel), pool.submit(remote)
                accepted, mutated = a.result(timeout=5), b.result(timeout=5)
            assert accepted != mutated
            assert event.is_set() == accepted
            tasks.finish(job_id, "cancelled" if accepted else "succeeded", "fixture")

    def test_reconnect_receives_latest_snapshot_and_status_requires_session(self, client):
        tasks = app_module.publication_tasks
        job_id, _, _ = tasks.reserve("c" * 32)
        assert tasks.start(job_id)
        origin = f"http://{app_module._local_authority()}"
        def connect():
            return local_client().websocket_connect(
                f"ws://{app_module._local_authority()}/ws/logs",
                headers={"Origin": origin}, subprotocols=[app_module.WS_PROTOCOL, TEST_SESSION],
            )
        with patch("app.log_buffer", []):
            with connect() as ws:
                assert ws.receive_json() == tasks.snapshot()
            tasks.begin_remote(job_id)
            tasks.finish(job_id, "succeeded", "fixture", url="https://github.com/user/project")
            with connect() as ws:
                assert ws.receive_json() == client.get("/publish/status").json()
        assert local_client().get("/publish/status").status_code == 401
        assert client.get("/publish/status", headers={"Origin": "https://example.invalid"}).status_code == 403
        assert client.get("/publish/status").headers["cache-control"] == "no-store"
        assert TEST_SESSION not in client.get("/publish/status").text

    def test_invalid_identifiers_do_not_mutate_task(self, client, tmp_path):
        tasks = app_module.publication_tasks
        job_id, _, before = tasks.reserve(None)
        for value in (None, {}, "not-an-id", "a" * 33):
            assert client.post("/publish/cancel", json={"id": value}).status_code == 400
            assert tasks.snapshot() == before
        with patch("app.GitHubManager") as manager:
            response = client.post("/publish", json={"request_id": "secret-marker", "folder_path": str(tmp_path)})
        assert response.status_code == 400 and "secret-marker" not in response.text
        manager.assert_not_called()
        assert tasks.snapshot() == before

    def test_resolve_fences_delayed_and_duplicate_post(self, client, tmp_path):
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        late_id, current_id = "d" * 32, "e" * 32
        # The client lost its response before the original POST was admitted.
        resolved = client.post("/publish/resolve", json={"request_id": late_id}).json()
        assert resolved["resolution"] == "discarded" and resolved["job"] is None
        manager = self.manager()
        manager.create_and_push_repo.side_effect = RuntimeError("fixture failure")
        with patch("app.GitHubManager", return_value=manager):
            assert client.post("/publish", json={**payload, "request_id": current_id}).status_code == 200
            terminal = self.wait_state(client, "failed")
            assert client.post("/publish", json={**payload, "request_id": late_id}).status_code == 409
            assert client.post("/publish", json={**payload, "request_id": current_id}).status_code == 409
            assert manager.create_and_push_repo.call_count == 1
        assert client.get("/publish/status").json() == terminal
        assert client.post("/publish/resolve", json={"request_id": current_id}).json()["resolution"] == "accepted"
        assert client.post("/publish/resolve", json={"request_id": late_id}).json()["resolution"] == "discarded"
        assert client.post("/publish/resolve", json={"request_id": "bad"}).status_code == 400
        assert local_client().post("/publish/resolve", json={"request_id": "f" * 32}).status_code == 401

    def test_resolve_racing_reserve_has_one_definitive_outcome(self, client):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        tasks = app_module.publication_tasks
        for n in range(20):
            request_id = f"{n:032x}"
            gate = Barrier(2)

            def resolve():
                gate.wait(timeout=3)
                return tasks.resolve(request_id)["resolution"]

            def reserve():
                gate.wait(timeout=3)
                return tasks.reserve(request_id)[0]

            with ThreadPoolExecutor(2) as pool:
                a, b = pool.submit(resolve), pool.submit(reserve)
                resolution, job_id = a.result(timeout=5), b.result(timeout=5)
            assert (resolution == "accepted") == bool(job_id)
            if job_id:
                tasks.finish(job_id, "failed", "fixture")
            assert tasks.reserve(request_id)[0] is None
            assert tasks.resolve(request_id)["resolution"] == resolution

    def test_publication_logs_carry_job_id_and_replay_after_snapshot(self, client):
        from collections import deque
        tasks = app_module.publication_tasks
        first, _, _ = tasks.reserve(None)
        with patch("app.log_buffer", deque(maxlen=200)):
            with app_module._publication_log_scope(first):
                app_module.log_info("first fixture")
            tasks.finish(first, "failed", "fixture")
            second, _, _ = tasks.reserve(None)
            with app_module._publication_log_scope(second):
                app_module.log_info("second fixture")
            app_module.log_info("general fixture")
            origin = f"http://{app_module._local_authority()}"
            with local_client().websocket_connect(
                f"ws://{app_module._local_authority()}/ws/logs",
                headers={"Origin": origin}, subprotocols=[app_module.WS_PROTOCOL, TEST_SESSION],
            ) as ws:
                assert ws.receive_json() == tasks.snapshot()
                old, current, general = [ws.receive_json() for _ in range(3)]
                assert old["job_id"] == first and "first fixture" in old["message"]
                assert current["job_id"] == second and "second fixture" in current["message"]
                assert "job_id" not in general and "general fixture" in general["message"]

    def test_slot_held_until_github_client_cleanup(self, client, tmp_path):
        from threading import Event
        entered, release = Event(), Event()
        manager = self.manager()

        def cleanup():
            entered.set()
            assert release.wait(5)

        manager.github.close.side_effect = cleanup
        manager.create_and_push_repo.side_effect = RuntimeError("fixture")
        payload = {"project_name": "project", "folder_path": str(tmp_path)}
        with patch("app.GitHubManager", return_value=manager):
            assert client.post("/publish", json=payload).status_code == 200
            try:
                assert entered.wait(5)
                assert client.post("/publish", json=payload).status_code == 409
            finally:
                release.set()
            self.wait_state(client, "failed")
        manager.github.close.assert_called_once()


def test_exact_library_delete_preserves_other_owner(client, temp_repos_file):
    first = {"name": "same", "full_name": "alice/same", "url": "https://github.com/alice/same"}
    second = {"name": "same", "full_name": "bob/same", "url": "https://github.com/bob/same"}
    with patch("app.REPOS_FILE", Path(temp_repos_file)), patch("app.GitHubManager") as factory:
        _save_repos([first, second])
        assert client.delete("/repos/same").status_code == 409
        assert client.delete("/repos", params={"full_name": "alice/same"}).status_code == 200
        assert _load_repos() == [second]
        assert client.post("/repos", json=first).status_code == 200
        factory.return_value.delete_repo.return_value = (True, "Removed")
        assert client.delete("/repos", params={"full_name": "alice/same", "remote": True}).status_code == 200
        factory.return_value.delete_repo.assert_called_once_with("alice/same")
        assert _load_repos() == [second]


def test_slow_library_does_not_block_status_or_cancel(client):
    import asyncio
    import threading
    import httpx

    entered = threading.Event()
    release = threading.Event()

    def slow():
        entered.set()
        if not release.wait(5):
            raise TimeoutError("Test request was not released")
        return []

    async def exercise():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(
            transport=transport, base_url=f"http://{app_module._local_authority()}",
            headers={app_module.SESSION_HEADER: TEST_SESSION},
        ) as api:
            job_id, _, _ = app_module.publication_tasks.reserve(None)
            task = asyncio.create_task(api.get("/user-repos"))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                assert not task.done()
                response = await asyncio.wait_for(api.get("/publish/status"), 1)
                assert response.json()["job"]["id"] == job_id
                response = await asyncio.wait_for(api.post("/publish/cancel", json={"id": job_id}), 1)
                assert response.json()["ok"]
                assert not task.done()
            finally:
                release.set()
                await task

    with patch("app.GitHubManager") as factory:
        factory.return_value.github.get_user.return_value.get_repos.side_effect = slow
        asyncio.run(exercise())


def test_native_markdown_import_cancel_validation_and_session(client, tmp_path):
    source = tmp_path / "CHANGELOG.md"
    source.write_text("# Изменения", encoding="utf-8-sig")
    invalid = tmp_path / "other.txt"
    invalid.write_text("not Markdown")
    window = Mock()
    window.create_file_dialog.side_effect = [(str(source),), None, (str(invalid),)]
    with patch("app.desktop_window", window), patch("app.LAST_FOLDER_FILE", tmp_path / "last.json"):
        assert local_client().post("/select-markdown").status_code == 401
        assert client.post("/select-markdown", headers={"Origin": "null"}).status_code == 403
        response = client.post("/select-markdown", json={"path": str(invalid)})
        assert response.json() == {"content": "# Изменения", "name": source.name}
        assert client.post("/select-markdown").json() == {"cancelled": True}
        assert client.post("/select-markdown").status_code == 400
    assert window.create_file_dialog.call_count == 3
    assert window.create_file_dialog.call_args.kwargs["allow_multiple"] is False
    assert window.create_file_dialog.call_args.args[0] == app_module.webview.FileDialog.OPEN


@pytest.mark.parametrize("kind", ["oversize", "encoding", "symlink"])
def test_native_markdown_rejects_unsafe_file(client, tmp_path, kind):
    path = tmp_path / "CHANGELOG.md"
    if kind == "oversize":
        path.write_bytes(b"a" * (2 * 1024 * 1024 + 1))
    elif kind == "encoding":
        path.write_bytes(b"\xff")
    else:
        target = tmp_path / "target.txt"
        target.write_text("fixture")
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("Symlink creation unavailable")
    window = Mock()
    window.create_file_dialog.return_value = (str(path),)
    with patch("app.desktop_window", window):
        assert client.post("/select-markdown").status_code == 400


def test_release_asset_delete_validates_target_and_closes_manager(client):
    manager = Mock()
    manager.delete_release_asset.return_value = (True, "Файл удалён.")
    with patch("app.GitHubManager", return_value=manager):
        assert client.delete("/repos/releases/v1/assets/0", params={"full_name": "user/project", "name": "a.zip"}).status_code == 400
        assert client.delete("/repos/releases/v1/assets/7", params={"full_name": "user/..", "name": "a.zip"}).status_code == 400
        result = client.delete("/repos/releases/v1/assets/7", params={"full_name": "user/project", "name": "a.zip"})
    assert result.status_code == 200 and result.json()["ok"]
    manager.delete_release_asset.assert_called_once_with("user/project", "v1", 7, "a.zip")
    manager.github.close.assert_called_once()


def test_release_asset_upload_reads_selected_multipart(client):
    manager = Mock()
    def upload(repo, tag, path, name):
        assert (repo, tag, name) == ("user/project", "v1", "fixture.zip")
        assert Path(path).read_bytes() == b"fixture"
        return True, "Uploaded"
    manager.upload_release_asset.side_effect = upload
    with patch("app.GitHubManager", return_value=manager):
        result = client.post("/repos/releases/v1/assets?full_name=user/project", files={"file": ("fixture.zip", b"fixture")})
    assert result.status_code == 200 and result.json()["ok"]
    manager.github.close.assert_called_once()


def repository_settings_payload():
    expected = {"description": "Old", "homepage": "", "topics": ["python"], "default_branch": "main"}
    return {"repository_id": 42, "expected": expected,
            "desired": {**expected, "description": "New"}, "confirm_default_branch": False}


def test_repository_overview_api_session_and_cleanup(client):
    manager = Mock()
    manager.repository_overview.return_value = {"id": 42, "full_name": "user/project"}
    url = "/repos/overview?full_name=user/project"
    with patch("app.GitHubManager", return_value=manager):
        assert local_client().get(url).status_code == 401
        assert client.get(url, headers={"Origin": "null"}).status_code == 403
        assert client.get("/repos/overview?full_name=user/..").status_code == 400
        assert client.get(url).json()["repo"]["id"] == 42
    manager.repository_overview.assert_called_once_with("user/project")
    manager.github.close.assert_called_once()


@pytest.mark.parametrize("field,value", [
    ("homepage", "javascript:alert(1)"), ("homepage", "https://user:pass@example.invalid"),
    ("topics", ["bad topic"]), ("topics", ["dup", "dup"]),
    ("default_branch", "feature/new"), ("default_branch", "../invalid"),
    ("private", True), ("description", "ghp_" + "Z" * 36),
])
def test_repository_settings_rejects_invalid_or_sensitive_changes(client, field, value):
    data = repository_settings_payload()
    data["desired"][field] = value
    with patch("app.GitHubManager") as factory:
        response = client.post("/repos/settings?full_name=user/project", json=data)
    assert response.status_code == 400
    assert not factory.called


def test_repository_settings_api_serializes_and_validates_confirmation(client):
    data = repository_settings_payload()
    data["desired"]["default_branch"] = "feature/new"
    data["confirm_default_branch"] = True
    manager = Mock()
    def update(*args):
        job_id, _, _ = app_module.publication_tasks.reserve("a" * 32)
        assert job_id is None
        return data["desired"]
    manager.update_repository_settings.side_effect = update
    with patch("app.GitHubManager", return_value=manager):
        assert local_client().post("/repos/settings?full_name=user/project", json=data).status_code == 401
        result = client.post("/repos/settings?full_name=user/project", json=data)
    assert result.status_code == 200 and result.json()["ok"]
    manager.update_repository_settings.assert_called_once_with("user/project", 42, data["expected"], data["desired"], True)
    manager.github.close.assert_called_once()
    assert app_module.publication_tasks.reserve("a" * 32)[0] is None
    assert app_module.publication_tasks.reserve("b" * 32)[0]


def test_repository_settings_blocked_during_publication(client):
    assert app_module.publication_tasks.reserve(None)[0]
    with patch("app.GitHubManager") as factory:
        response = client.post("/repos/settings?full_name=user/project", json=repository_settings_payload())
    assert response.status_code == 409 and not factory.called


@pytest.mark.parametrize("first", ["settings", "delete"])
def test_repository_settings_and_remote_delete_exclude_each_other(client, tmp_path, first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    entered, release = Event(), Event()
    manager = Mock()
    data = repository_settings_payload()
    def change(*args):
        entered.set()
        assert release.wait(5)
        return data["desired"]
    def remove(*args):
        entered.set()
        assert release.wait(5)
        return True, "Deleted"
    manager.update_repository_settings.side_effect = change
    manager.delete_repo.side_effect = remove
    def settings():
        return client.post("/repos/settings?full_name=user/project", json=data)
    def delete():
        return client.delete("/repos?full_name=user/project&remote=true")
    first_call, second_call = (settings, delete) if first == "settings" else (delete, settings)
    with patch("app.REPOS_FILE", tmp_path/"repos.json"), patch("app.GitHubManager", return_value=manager), ThreadPoolExecutor(1) as pool:
        _save_repos([{"name": "project", "full_name": "user/project"}])
        pending = pool.submit(first_call)
        try:
            assert entered.wait(5)
            assert second_call().status_code == 409
            assert app_module.publication_tasks.reserve(None)[0] is None
            assert client.get("/publish/status").status_code == 200
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 200
    if first == "settings":
        manager.update_repository_settings.assert_called_once()
        manager.delete_repo.assert_not_called()
    else:
        manager.delete_repo.assert_called_once()
        manager.update_repository_settings.assert_not_called()
    assert app_module.publication_tasks.reserve(None)[0]


def test_publication_review_api_binds_preview_to_original_form(client, tmp_path):
    manager = Mock()
    manager.preflight.return_value = {"ok": True, "errors": [], "warnings": []}
    manager.preview_publication.return_value = {
        "stamp": "a" * 64, "repository": "user/project", "target": None,
        "partial_allowed": True, "history_transfer": False, "files": [{"id": "b" * 64}]}
    payload = {"project_name": "project", "folder_path": str(tmp_path)}
    with patch("app.GitHubManager", return_value=manager):
        assert local_client().post("/publish/preview", json=payload).status_code == 401
        result = client.post("/publish/preview", json=payload)
        assert result.status_code == 200
        data = result.json()
        review = {k: data[k] for k in ("stamp", "proof", "expires")}
        review["selected"] = ["b" * 64]
        review["confirm_history"] = False
        assert client.post("/publish/preflight", json={**payload, "review": review}).json()["ok"]
        for changes in ({"branch": "other"}, {"description": "changed"}, {"force_push": True},
                        {"review": {**review, "proof": "c" * 64}},
                        {"review": {**review, "selected": ["b" * 64] * 2}},
                        {"review": {**review, "expires": 0}}):
            assert client.post("/publish", json={**payload, "review": review, **changes}).status_code == 400
        manager.create_and_push_repo.assert_not_called()
        manager.preview_publication.assert_called_once()
        with patch("app.threading.Thread") as thread:
            accepted = client.post("/publish", json={**payload, "review": review})
            assert accepted.status_code == 200
            thread.return_value.start.assert_called_once()
            run = thread.call_args.kwargs["target"]
            manager.last_repo_url = "https://github.com/user/project"
            manager.publication_cancelled = False
            manager.create_and_push_repo.side_effect = lambda *a, **k: k["before_remote_mutation"]()
            with patch("app._upsert_repo"):
                run()
        assert manager.create_and_push_repo.call_args.kwargs["review"] == review
        assert app_module.publication_tasks.snapshot()["job"]["state"] == "succeeded"


def test_publication_review_api_blocks_critical_preflight(client):
    manager = Mock()
    manager.preflight.return_value = {"ok": False, "errors": ["Unsafe fixture"], "warnings": []}
    with patch("app.GitHubManager", return_value=manager):
        result = client.post("/publish/preview", json={"project_name": "project"})
    assert result.status_code == 400 and not result.json()["ok"]
    manager.preview_publication.assert_not_called()
    manager.github.close.assert_called_once()


def test_changelog_generator_api_session_validation_and_readonly(client, tmp_path):
    source = str(tmp_path)
    payload = {"folder": source, "base": "refs/tags/v1", "target": "HEAD", "version": "v2"}
    with patch("app.list_changelog_refs", return_value={"refs": [], "has_head": True}) as refs, \
         patch("app.generate_changelog", return_value={"body": "# Draft", "count": 0}) as generate, \
         patch("app.GitHubManager") as manager:
        assert local_client().post("/changelog/refs", json={"folder": source}).status_code == 401
        assert client.post("/changelog/generate", json=payload, headers={"Origin": "null"}).status_code == 403
        for invalid in ({**payload, "folder": ""}, {**payload, "folder": "relative"},
                        {**payload, "target": []}, {**payload, "extra": True},
                        {**payload, "version": "x\n"}, {**payload, "base": "x" * 1025}):
            assert client.post("/changelog/generate", json=invalid).status_code == 400
        assert client.post("/changelog/generate", content=iter([b" " * 16384] * 3),
                           headers={"Content-Type": "application/json"}).status_code == 400
        assert not generate.called
        assert client.post("/changelog/refs", json={"folder": source}).json()["has_head"]
        refs.assert_called_once_with(source)
        assert client.post("/changelog/generate", json=payload).json()["body"] == "# Draft"
        generate.assert_called_once_with(**payload)
        manager.assert_not_called()


def test_changelog_generator_lock_released_after_failure(client, tmp_path):
    from changelog_generator import ChangelogError
    data = {"folder": str(tmp_path), "base": "", "target": "HEAD", "version": "v2"}
    with patch("app.generate_changelog", side_effect=[ChangelogError("Безопасная ошибка"),
               RuntimeError("private diagnostic"), {"body": "# Draft"}]) as generate:
        assert app_module._changelog_lock.acquire(blocking=False)
        try:
            assert client.post("/changelog/generate", json=data).status_code == 409
        finally:
            app_module._changelog_lock.release()
        assert not generate.called
        first = client.post("/changelog/generate", json=data)
        assert first.status_code == 400 and first.json()["error"] == "Безопасная ошибка"
        second = client.post("/changelog/generate", json=data)
        assert second.status_code == 500 and "private diagnostic" not in second.text
        assert client.post("/changelog/generate", json=data).status_code == 200


def project_template_payload(folder, **changes):
    return {"folder": str(folder), "stack": "python", "name": "sample", "version": "v2",
            "license": "", "holder": "", "year": "", "files": ["README.md", ".gitignore"], **changes}


def test_project_templates_api_preview_confirm_and_no_overwrite(client, tmp_path):
    payload = project_template_payload(tmp_path)
    with patch("app._load_last_folder", return_value=str(tmp_path)), patch("app.GitHubManager") as manager:
        assert local_client().post("/templates/preview", json={"data": payload}).status_code == 401
        result = client.post("/templates/preview", json={"data": payload})
        assert result.status_code == 200 and result.json()["existing"] == []
        assert not list(tmp_path.iterdir())
        preview = result.json()
        save = {"data": payload, "proof": preview["proof"], "expires": preview["expires"], "confirm": True}
        assert client.post("/templates/save", json={**save, "confirm": False}).status_code == 400
        assert client.post("/templates/save", json={**save, "data": {**payload, "name": "different"}}).status_code == 409
        assert not list(tmp_path.iterdir())
        assert client.post("/templates/save", json=save).json()["created"] == ["README.md", ".gitignore"]
        assert (tmp_path / "README.md").read_text() == preview["files"]["README.md"]
        (tmp_path / "README.md").write_text("owner edits")
        conflict = client.post("/templates/save", json=save)
        assert conflict.status_code == 409 and conflict.json()["created"] == []
        assert (tmp_path / "README.md").read_text() == "owner edits"
        manager.assert_not_called()


def test_project_templates_api_selected_folder_and_late_conflict(client, tmp_path):
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    payload = project_template_payload(chosen)
    with patch("app._load_last_folder", return_value=str(chosen)):
        assert client.post("/templates/preview", json={"data": project_template_payload(other)}).status_code == 409
        preview = client.post("/templates/preview", json={"data": payload}).json()
        (chosen / ".gitignore").write_text("existing")
        save = {"data": payload, "proof": preview["proof"], "expires": preview["expires"], "confirm": True}
        result = client.post("/templates/save", json=save)
        assert result.status_code == 409 and result.json()["existing"] == [".gitignore"]
        assert not (chosen / "README.md").exists()
        assert (chosen / ".gitignore").read_text() == "existing"
        assert not list(other.iterdir())


def test_project_templates_save_blocked_during_publication(client, tmp_path):
    payload = project_template_payload(tmp_path)
    with patch("app._load_last_folder", return_value=str(tmp_path)):
        preview = client.post("/templates/preview", json={"data": payload}).json()
        assert app_module.publication_tasks.reserve(None)[0]
        result = client.post("/templates/save", json={"data": payload, "proof": preview["proof"],
                             "expires": preview["expires"], "confirm": True})
        assert result.status_code == 409 and not list(tmp_path.iterdir())


def test_project_templates_partial_batch_returns_confirmed_files(client, tmp_path):
    from local_output import OutputDirectory
    payload = project_template_payload(tmp_path)
    original = OutputDirectory.write
    def fail_second(directory, name, writer):
        if name == ".gitignore":
            raise OSError("fixture disk failure")
        return original(directory, name, writer)
    with patch("app._load_last_folder", return_value=str(tmp_path)):
        preview = client.post("/templates/preview", json={"data": payload}).json()
        with patch.object(OutputDirectory, "write", fail_second):
            result = client.post("/templates/save", json={"data": payload, "proof": preview["proof"],
                                 "expires": preview["expires"], "confirm": True})
    assert result.status_code == 409 and result.json()["created"] == ["README.md"]
    assert (tmp_path / "README.md").read_text() == preview["files"]["README.md"]
    assert not (tmp_path / ".gitignore").exists()
    assert app_module.publication_tasks.reserve(None)[0]


def test_project_templates_receipt_expired_or_directory_replaced(client, tmp_path):
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    payload = project_template_payload(chosen)
    with patch("app._load_last_folder", return_value=str(chosen)):
        preview = client.post("/templates/preview", json={"data": payload}).json()
        request = {"data": payload, "proof": preview["proof"], "expires": preview["expires"], "confirm": True}
        with patch("app.time.time", return_value=preview["expires"] + 1):
            assert client.post("/templates/save", json=request).status_code == 409
        chosen.rename(tmp_path / "old")
        chosen.mkdir()
        assert client.post("/templates/save", json=request).status_code == 409
        assert not list(chosen.iterdir())


def update_selection_fixture():
    from update_checker import installer_name
    import hashlib
    version = "v9.0.0-beta"
    return {"version": version, "name": installer_name(version), "size": 7,
            "sha256": hashlib.sha256(b"fixture").hexdigest(), "id": 42}


def update_result_fixture(selection):
    return {"current": "v0.7.0-beta", "available": True, "version": selection["version"],
            "notes": "# Release", "notes_truncated": False, "selection": selection, "warning": ""}


def test_update_checker_api_confirmation_receipt_and_native_destination(client, tmp_path):
    selection = update_selection_fixture()
    window = Mock()
    window.create_file_dialog.return_value = (str(tmp_path),)
    def download(value, directory):
        assert value == selection
        directory.write(value["name"], lambda stream: stream.write(b"fixture"))
        return value["sha256"]
    with patch("app.check_update", return_value=update_result_fixture(selection)) as check, \
         patch("app.download_update", side_effect=download) as transfer, \
         patch("app.desktop_window", window), patch("app.GitHubManager") as manager:
        assert local_client().post("/updates/check", json={}).status_code == 401
        assert client.post("/updates/check", json={"url": "https://example.invalid"}).status_code == 400
        assert not check.called
        result = client.post("/updates/check", json={}).json()
        receipt = {"selection": selection, "proof": result["proof"], "expires": result["expires"], "confirm": True}
        assert client.post("/updates/download", json={**receipt, "confirm": False}).status_code == 400
        assert client.post("/updates/download", json={**receipt, "selection": {**selection, "sha256": "a" * 64}}).status_code == 409
        assert client.post("/updates/download", json={**receipt, "selection": {**selection, "name": "../bad"}}).status_code == 400
        assert not window.create_file_dialog.called and not transfer.called
        result = client.post("/updates/download", json=receipt)
        assert result.status_code == 200 and result.json()["sha256"] == selection["sha256"]
        assert (tmp_path / selection["name"]).read_bytes() == b"fixture"
        assert client.post("/updates/download", json=receipt).status_code == 409
        transfer.assert_called_once()
        manager.assert_not_called()


def test_update_checker_api_cancel_expiry_and_network_error(client):
    from update_checker import UpdateError
    selection = update_selection_fixture()
    window = Mock()
    window.create_file_dialog.return_value = None
    with patch("app.check_update", side_effect=[update_result_fixture(selection), UpdateError("GitHub недоступен")]), \
         patch("app.desktop_window", window), patch("app.download_update") as transfer:
        result = client.post("/updates/check", json={}).json()
        receipt = {"selection": selection, "proof": result["proof"], "expires": result["expires"], "confirm": True}
        assert client.post("/updates/download", json=receipt).json() == {"cancelled": True}
        with patch("app.time.time", return_value=result["expires"] + 1):
            assert client.post("/updates/download", json=receipt).status_code == 409
        assert client.post("/updates/check", json={}).status_code == 502
        assert not transfer.called
        assert client.get("/publish/status").status_code == 200


def test_update_checker_author_open_is_fixed_and_authenticated(client):
    with patch("app.webbrowser.open", return_value=True) as open_browser:
        assert local_client().post("/author/open", json={}).status_code == 401
        assert client.post("/author/open", json={"url": "https://example.invalid"}).status_code == 400
        assert not open_browser.called
        assert client.post("/author/open", json={}).json() == {"ok": True}
        open_browser.assert_called_once_with("https://github.com/qwexhausted21", 2)


def merge_fixture(tmp_path, client):
    a, b = tmp_path / "left", tmp_path / "right"
    a.mkdir(); b.mkdir()
    (a / "a.txt").write_text("left")
    (b / "b.txt").write_text("right")
    data = {"left": str(a), "right": str(b), "destination": str(tmp_path),
            "left_revision": "WORKTREE", "right_revision": "WORKTREE",
            "policy": "stop", "allow_unrelated": True, "name": "merged"}
    tickets = {}
    for key in ("left", "right", "destination"):
        window = Mock()
        window.create_file_dialog.return_value = [data[key]]
        with patch.object(app_module, "desktop_window", window):
            response = client.post("/merge/select-folder", json={})
        assert response.status_code == 200
        tickets[key] = response.json()
    return data, tickets


def test_merge_api_preview_apply_and_no_overwrite(tmp_path, client):
    data, tickets = merge_fixture(tmp_path, client)
    payload = {"data": data, "tickets": tickets}
    with patch.object(app_module, "GitHubManager") as manager:
        response = client.post("/merge/preview", json=payload)
        assert response.status_code == 200, response.json()
        plan = response.json()
        assert plan["file_count"] == 2 and not plan["blocked"]
        assert not (tmp_path / "merged").exists()
        apply = {**payload, **{k: plan[k] for k in ("stamp", "proof", "expires")},
                 "confirm": True, "confirm_history": True}
        assert client.post("/merge/apply", json={**apply, "confirm_history": False}).status_code == 400
        assert client.post("/merge/apply", json={**apply, "proof": "0"*64}).status_code == 409
        response = client.post("/merge/apply", json=apply)
        assert response.status_code == 200, response.json()
        assert response.json()["tree"] == plan["tree"]
        assert (tmp_path / "merged" / "a.txt").read_text() == "left"
        assert (tmp_path / "merged" / "b.txt").read_text() == "right"
        assert client.post("/merge/apply", json=apply).status_code == 409
        manager.assert_not_called()
    assert (tmp_path / "left" / "a.txt").read_text() == "left"


def test_merge_api_rejects_stale_source_and_changed_ticket(tmp_path, client):
    data, tickets = merge_fixture(tmp_path, client)
    payload = {"data": data, "tickets": tickets}
    plan = client.post("/merge/preview", json=payload).json()
    apply = {**payload, **{k: plan[k] for k in ("stamp", "proof", "expires")},
             "confirm": True, "confirm_history": True}
    identity = app_module._merge_folder_identity(data["left"])
    expiry = tickets["left"]["expires"] + 1
    other = {**tickets, "left": {"path": data["left"], "expires": expiry,
        "proof": app_module._local_receipt("merge-folder", data["left"], identity, expiry)}}
    assert client.post("/merge/apply", json={**apply, "tickets": other}).status_code == 409
    (tmp_path / "left" / "a.txt").write_text("new")
    assert client.post("/merge/apply", json=apply).status_code == 409
    assert not (tmp_path / "merged").exists()


def test_merge_api_requires_native_tickets_and_authenticated_session(tmp_path, client):
    data, tickets = merge_fixture(tmp_path, client)
    payload = {"data": data, "tickets": tickets}
    assert local_client().post("/merge/preview", json=payload).status_code in (401, 403)
    assert client.post("/merge/preview", json={**payload, "tickets": {}}).status_code == 400
    assert client.post("/merge/preview", json={**payload, "data": {**data, "name": "../x"}}).status_code == 400
    assert client.post("/merge/preview", json={**payload, "data": {**data, "destination": data["left"]},
        "tickets": {**tickets, "destination": tickets["left"]}}).status_code == 409


def test_auto_merge_publication_requires_history_review(client):
    payload = {"project_name":"sample", "folder_path":"/synthetic/project", "branch":"main",
               "update_if_exists":True, "auto_merge":{"policy":"local", "allow_unrelated":False}}
    with patch.object(app_module, "GitHubManager") as manager:
        assert client.post("/publish", json=payload).status_code == 400
        assert client.post("/publish", json={**payload, "force_push": True}).status_code == 400
        manager.assert_not_called()


def test_profile_readme_receipt_requires_confirmation_and_same_token(client, monkeypatch):
    manager = Mock()
    manager.token = "dummy_profile_fixture"
    identity = {"account_id":123,"login":"fixture-user","repo_id":456,"branch":"main",
                "head":"a"*40,"sha":"b"*40}
    manager.profile_readme.return_value = (identity, "# Old")
    manager.save_profile_readme.return_value = True
    monkeypatch.setattr(app_module, "GitHubManager", lambda **kwargs: manager)
    loaded = client.get("/profile/readme")
    assert loaded.status_code == 200
    receipt = loaded.json()
    body = {key:receipt[key] for key in ("identity","proof","expires")}
    body.update(content="# New", confirm=False)
    assert client.post("/profile/readme", json=body).status_code == 400
    manager.save_profile_readme.assert_not_called()
    body["confirm"] = True
    manager.token = "dummy_other_fixture"
    assert client.post("/profile/readme", json=body).status_code == 409
    manager.save_profile_readme.assert_not_called()
    manager.token = "dummy_profile_fixture"
    tampered = {**body,"identity":{**identity,"repo_id":999}}
    assert client.post("/profile/readme", json=tampered).status_code == 409
    manager.save_profile_readme.assert_not_called()
    secret = "ghp_" + "Z" * 36
    refused = client.post("/profile/readme", json={**body, "content": secret})
    assert refused.status_code == 400 and secret not in refused.text
    manager.save_profile_readme.assert_not_called()
    response = client.post("/profile/readme", json=body)
    assert response.status_code == 200 and response.json()["changed"] is True
    manager.save_profile_readme.assert_called_once_with(identity,"# New")


def test_profile_endpoints_require_local_session():
    with local_client() as client:
        for path in ("/profile", "/profile/readme"):
            assert client.get(path).status_code in (401,403)
        assert client.post("/profile/readme",json={}).status_code in (401,403)


def test_release_target_selected_repository_verified(client):
    manager = Mock()
    manager.token = "dummy_profile_fixture"
    manager._profile_api.return_value = {"full_name":"FixtureOrg/sample"}
    with patch.object(app_module,"GitHubManager",return_value=manager):
        result = client.post("/repos/resolve-release-target",json={
            "project_name":"sample","selected_repo":"fixtureorg/sample","folder":""})
    assert result.status_code == 200 and result.json() == {"full_name":"FixtureOrg/sample"}
    manager._profile_api.assert_called_once_with("GET","/repos/fixtureorg/sample")
    manager.profile_account.assert_not_called()


@pytest.mark.parametrize("origin",["https://github.com/FixtureOrg/sample.git","git@github.com:FixtureOrg/sample.git","ssh://git@github.com/FixtureOrg/sample.git"])
def test_release_target_reads_origin_without_fetch(client,tmp_path,origin):
    import subprocess
    subprocess.run(["git","init","--template=",str(tmp_path)],check=True,capture_output=True)
    subprocess.run(["git","-C",str(tmp_path),"config","--local","remote.origin.url",origin],check=True)
    manager=Mock()
    manager.token="dummy_profile_fixture"
    manager._profile_api.return_value={"full_name":"FixtureOrg/sample"}
    with patch.object(app_module,"_load_last_folder",return_value=str(tmp_path)), patch.object(app_module,"GitHubManager",return_value=manager):
        result=client.post("/repos/resolve-release-target",json={"project_name":"sample","selected_repo":"","folder":str(tmp_path)})
    assert result.status_code==200,result.json()
    assert result.json()["full_name"]=="FixtureOrg/sample"
    manager.profile_account.assert_not_called()


def test_release_target_fallback_and_rejects_mismatched_canonical(client,tmp_path):
    manager=Mock()
    manager.token="dummy_profile_fixture"
    manager.profile_account.return_value={"login":"fixture-user"}
    manager._profile_api.return_value={"full_name":"fixture-user/sample"}
    payload={"project_name":"sample","selected_repo":"","folder":str(tmp_path)}
    with patch.object(app_module,"_load_last_folder",return_value=str(tmp_path)),patch.object(app_module,"GitHubManager",return_value=manager):
        assert client.post("/repos/resolve-release-target",json=payload).json()=={"full_name":"fixture-user/sample"}
        manager._profile_api.return_value={"full_name":"other/sample"}
        assert client.post("/repos/resolve-release-target",json=payload).status_code==409
    manager._profile_api.assert_called_with("GET","/repos/fixture-user/sample")


@pytest.mark.parametrize("origin",["https://other.invalid/org/sample.git","https://fixture:" + "dummy_secret" + "@github.com/org/sample.git","https://github.com/org/other.git"])
def test_release_target_unsafe_or_mismatched_origin_no_fallback(client,tmp_path,origin):
    import subprocess
    subprocess.run(["git","init","--template=",str(tmp_path)],check=True,capture_output=True)
    subprocess.run(["git","-C",str(tmp_path),"config","--local","remote.origin.url",origin],check=True)
    with patch.object(app_module,"_load_last_folder",return_value=str(tmp_path)),patch.object(app_module,"GitHubManager") as manager:
        result=client.post("/repos/resolve-release-target",json={"project_name":"sample","selected_repo":"","folder":str(tmp_path)})
    assert result.status_code==409
    assert "dummy_secret" not in result.text
    manager.assert_not_called()


def test_release_target_requires_session_and_selected_native_folder(client,tmp_path):
    body={"project_name":"sample","selected_repo":"","folder":str(tmp_path)}
    assert local_client().post("/repos/resolve-release-target",json=body).status_code in (401,403)
    with patch.object(app_module,"_load_last_folder",return_value=None),patch.object(app_module,"GitHubManager") as manager:
        assert client.post("/repos/resolve-release-target",json=body).status_code==409
    manager.assert_not_called()


def test_release_target_conflicting_library_owner_and_origin_refuses(client,tmp_path):
    import subprocess
    subprocess.run(["git","init","--template=",str(tmp_path)],check=True,capture_output=True)
    subprocess.run(["git","-C",str(tmp_path),"config","--local","remote.origin.url","https://github.com/OrgB/sample.git"],check=True)
    with patch.object(app_module,"_load_last_folder",return_value=str(tmp_path)),patch.object(app_module,"GitHubManager") as manager:
        response=client.post("/repos/resolve-release-target",json={"project_name":"sample","selected_repo":"OrgA/sample","folder":str(tmp_path)})
    assert response.status_code==409
    manager.assert_not_called()


def test_release_target_multiple_origin_urls_refused(client,tmp_path):
    import subprocess
    subprocess.run(["git","init","--template=",str(tmp_path)],check=True,capture_output=True)
    for url in ("https://github.com/OrgA/sample.git","https://github.com/OrgB/sample.git"):
        subprocess.run(["git","-C",str(tmp_path),"config","--local","--add","remote.origin.url",url],check=True)
    with patch.object(app_module,"_load_last_folder",return_value=str(tmp_path)),patch.object(app_module,"GitHubManager") as manager:
        assert client.post("/repos/resolve-release-target",json={"project_name":"sample","selected_repo":"","folder":str(tmp_path)}).status_code==409
    manager.assert_not_called()


def _account_fixture(client, monkeypatch, tmp_path, *, legacy=True):
    from account_store import AccountStore
    store = AccountStore(tmp_path / "secrets")
    monkeypatch.setattr(app_module, "account_store", store)
    monkeypatch.setattr(app_module, "_account_epoch", "a" * 32)
    monkeypatch.setattr(app_module, "_REVIEW_KEY", b"x" * 32)
    monkeypatch.setattr(app_module, "REPOS_FILE", tmp_path / "saved_repos.json")
    monkeypatch.setattr(app_module, "LAST_FOLDER_FILE", tmp_path / "last_folder.json")
    tokens = {name: "dummy_" + name + "_fixture" for name in ("alpha","beta","other")}
    accounts = {tokens["alpha"]: (101,"alpha"), tokens["beta"]: (202,"beta"), tokens["other"]: (303,"other")}
    managers = []
    def factory(*, env_path, token=None):
        value = (tokens["alpha"] if legacy else "") if token is None else token
        manager = Mock()
        manager.token = value
        def account():
            if value not in accounts:
                raise app_module.RepositorySettingsError("Токен не задан.",400)
            identity, login = accounts[value]
            return {"id":identity,"login":login}
        manager.profile_account.side_effect = account
        managers.append(manager)
        return manager
    monkeypatch.setattr(app_module,"GitHubManager",factory)
    return store,tokens,managers


def test_managed_accounts_migrate_switch_remove_and_isolate_library(client,monkeypatch,tmp_path):
    store,tokens,managers=_account_fixture(client,monkeypatch,tmp_path)
    legacy=[{"name":"legacy","full_name":"alpha/legacy","url":"https://github.com/alpha/legacy"}]
    app_module.REPOS_FILE.write_text(json.dumps(legacy))
    app_module.LAST_FOLDER_FILE.write_text(json.dumps({"folder":str(tmp_path)}))
    before=client.get("/accounts").json()
    assert before["managed"] is False
    client.headers[app_module.ACCOUNT_HEADER]=before["generation"]
    added=client.post("/accounts/add",json={"token":tokens["beta"],"confirm":True})
    assert added.status_code==200,added.json()
    state=added.json()
    assert state["active"]==202 and {a["login"] for a in state["accounts"]}=={"alpha","beta"}
    assert all(value not in added.text for value in tokens.values())
    assert client.get("/profile").status_code==409  # old generation
    client.headers[app_module.ACCOUNT_HEADER]=state["generation"]
    assert client.get("/profile").json()["account"]["login"]=="beta"
    assert client.get("/repos").json()==[]
    assert client.get("/last-folder").json()=={"folder":None}
    assert app_module._manager().token==tokens["beta"]
    app_module._save_repos([{"name":"beta-only"}])
    switched=client.post("/accounts/switch",json={"id":101,"confirm":True})
    assert switched.status_code==200,switched.json()
    client.headers[app_module.ACCOUNT_HEADER]=switched.json()["generation"]
    assert client.get("/repos").json()==legacy
    assert client.get("/last-folder").json()=={"folder":str(tmp_path)}
    assert app_module.REPOS_FILE.read_text()==json.dumps(legacy)
    assert app_module._manager().token==tokens["alpha"]
    removed=client.post("/accounts/remove",json={"id":101,"confirm":True})
    assert removed.status_code==200 and removed.json()["active"] is None
    client.headers[app_module.ACCOUNT_HEADER]=removed.json()["generation"]
    assert app_module._manager().token=="" and client.get("/repos").json()==[]
    assert client.get("/profile").status_code==400
    assert store.account_directory(101).joinpath("saved_repos.json").exists()
    assert client.get("/publish/status").json()["job"] is None
    assert client.get("/publish/status").json()["version"]>=3
    reopened=type(store)(store.directory)
    assert reopened.state()["active"] is None
    assert [row["login"] for row in reopened.state()["accounts"]]==["beta"]


def test_account_switch_blocked_during_publication_and_stale_receipt(client,monkeypatch,tmp_path):
    store,tokens,_=_account_fixture(client,monkeypatch,tmp_path,legacy=False)
    initial=client.get("/accounts").json()
    client.headers[app_module.ACCOUNT_HEADER]=initial["generation"]
    state=client.post("/accounts/add",json={"token":tokens["alpha"],"confirm":True}).json()
    client.headers[app_module.ACCOUNT_HEADER]=state["generation"]
    old_key=app_module._REVIEW_KEY
    job,_,_=app_module.publication_tasks.reserve("e"*32)
    denied=client.post("/accounts/add",json={"token":tokens["beta"],"confirm":True})
    assert denied.status_code==409 and app_module._REVIEW_KEY==old_key
    app_module.publication_tasks.finish(job,"failed","Fixture")
    assert client.post("/accounts/remove",json={"id":101,"confirm":False}).status_code==400
    accepted=client.post("/accounts/add",json={"token":tokens["beta"],"confirm":True})
    assert accepted.status_code==200 and app_module._REVIEW_KEY!=old_key
    assert client.post("/publish/preflight",json={}).status_code==409
    client.headers[app_module.ACCOUNT_HEADER]=accepted.json()["generation"]
    assert client.get("/publish/status").json()["job"] is None


def test_account_preferences_persist_and_validate(client,monkeypatch,tmp_path):
    store,_,_=_account_fixture(client,monkeypatch,tmp_path,legacy=False)
    assert client.get("/app/preferences").json()=={}
    settings={"theme":"dark","language":"en"}
    assert client.post("/app/preferences",json=settings).status_code==200
    assert type(store)(store.directory).preferences()==settings
    assert client.post("/app/preferences",json={"theme":"blue","language":"en"}).status_code==400
    assert store.preferences()==settings


def test_account_store_rejects_external_change_and_symlinks(tmp_path):
    from account_store import AccountStore,AccountError
    import os
    store=AccountStore(tmp_path/"secrets")
    assert store.state() is None
    other=AccountStore(store.directory)
    data={"active":101,"accounts":[{"id":101,"login":"alpha","token":"dummy_alpha_fixture"}]}
    other.save(data)
    with pytest.raises(AccountError):
        store.assert_current()
    if os.name=="posix":
        assert other.file.stat().st_mode & 0o077==0
        assert other.directory.stat().st_mode & 0o077==0
        other.file.chmod(0o644)
        with pytest.raises(AccountError):
            AccountStore(other.directory).state()
        other.file.chmod(0o600)
        target=tmp_path/"outside"
        target.write_bytes(b"fixture")
        other.file.unlink()
        other.file.symlink_to(target)
        with pytest.raises(AccountError):
            AccountStore(other.directory).state()
        assert target.read_bytes()==b"fixture"


def test_managed_account_http_requires_current_generation(client,monkeypatch,tmp_path):
    store,tokens,_=_account_fixture(client,monkeypatch,tmp_path,legacy=False)
    assert local_client().get("/accounts").status_code in (401,403)
    state=client.post("/accounts/add",json={"token":tokens["alpha"],"confirm":True}).json()
    assert state["active"]==101
    for path in ("/profile","/repos","/repos/browse-list","/app/preferences","/publish/status"):
        assert client.get(path).status_code==409
    client.headers[app_module.ACCOUNT_HEADER]=state["generation"]
    assert client.get("/profile").status_code==200
    assert client.post("/save-token",json={"token":tokens["beta"]}).status_code==409


def test_repository_browser_api_validates_path_and_is_read_only(client,monkeypatch):
    manager=Mock()
    manager.browse_repositories.return_value={"repos":[],"more":False}
    manager.browse_repository.return_value={"repo":{"full_name":"org/sample"},"view":"files"}
    monkeypatch.setattr(app_module,"GitHubManager",lambda **kwargs:manager)
    assert client.get("/repos/browse-list?page=101").status_code==400
    for path in ("../secret","dir/../secret","dir//file","dir\\file"):
        assert client.get("/repos/browse",params={"full_name":"org/sample","path":path}).status_code==400
    manager.browse_repository.assert_not_called()
    assert client.get("/repos/browse-list?page=2").status_code==200
    manager.browse_repositories.assert_called_once_with(2)
    assert client.get("/repos/browse",params={"full_name":"org/sample","branch":"feature/x","path":"src/main.py"}).status_code==200
    manager.browse_repository.assert_called_once_with("org/sample","feature/x","src/main.py","files")
    manager.create_and_push_repo.assert_not_called()


def test_add_account_reports_legacy_failure_without_replacing_account(client, monkeypatch, tmp_path):
    store, tokens, _ = _account_fixture(client, monkeypatch, tmp_path)
    before = client.get("/accounts").json()
    client.headers[app_module.ACCOUNT_HEADER] = before["generation"]
    legacy = app_module._manager()
    legacy.profile_account.side_effect = app_module.RepositorySettingsError("private diagnostic", 401)
    monkeypatch.setattr(app_module, "_manager", lambda: legacy)
    checked = client.post("/validate-token", json={"token": tokens["beta"]})
    assert checked.json()["ok"] is False
    assert "прежний аккаунт" in checked.json()["message"]
    response = client.post("/accounts/add", json={"token": tokens["beta"], "confirm": True})
    assert response.status_code == 401
    assert "прежний аккаунт" in response.json()["error"]
    assert "private diagnostic" not in response.text
    assert store.state() is None
    assert client.get("/accounts").json()["generation"] == before["generation"]


def test_check_then_add_same_legacy_identity_rechecks_without_duplicate_requests(client, monkeypatch, tmp_path):
    store, tokens, managers = _account_fixture(client, monkeypatch, tmp_path)
    client.headers[app_module.ACCOUNT_HEADER] = client.get("/accounts").json()["generation"]
    checked = client.post("/validate-token", json={"token": tokens["alpha"]})
    assert checked.json()["ok"] is True
    assert store.state() is None
    assert sum(m.profile_account.call_count for m in managers) == 1
    added = client.post("/accounts/add", json={"token": tokens["alpha"], "confirm": True})
    assert added.status_code == 200
    assert added.json()["active"] == 101
    assert sum(m.profile_account.call_count for m in managers) == 2


def test_first_account_after_launcher_copied_example(client, monkeypatch, tmp_path):
    from account_store import AccountStore
    store = AccountStore(tmp_path / "secrets")
    monkeypatch.setattr(app_module, "account_store", store)
    env_path = tmp_path / ".env"
    original = "GITHUB_TOKEN=ghp_ваш_токен_здесь\n"
    env_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(app_module, "ENV_PATH", env_path)
    monkeypatch.setenv("GITHUB_TOKEN", "")
    monkeypatch.delenv("GITHUB_TOKEN")
    client.headers[app_module.ACCOUNT_HEADER] = client.get("/accounts").json()["generation"]
    candidate = "dummy_first_fixture"
    verified = []

    def profile(manager):
        verified.append(manager.token)
        return {"id": 101, "login": "fixture-user"}

    monkeypatch.setattr(app_module.GitHubManager, "profile_account", profile)
    checked = client.post("/validate-token", json={"token": candidate})
    added = client.post("/accounts/add", json={"token": candidate, "confirm": True})
    assert checked.json()["ok"] is True
    assert added.status_code == 200
    assert verified == [candidate, candidate]
    assert AccountStore(store.directory).active()["id"] == 101
    assert env_path.read_text(encoding="utf-8") == original


def test_launcher_template_has_no_default_account():
    from dotenv import dotenv_values
    assert not dotenv_values(Path(app_module.__file__).parent / ".env.example").get("GITHUB_TOKEN")
