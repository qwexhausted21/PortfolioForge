import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import build_release
import install

REAL_INSTALL_DEPS = install.install_dependencies


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pf-installer-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root / "payload.pyz"
        build_release.create_payload(self.archive)
        self.data_root = self.root / "product"
        self.addCleanup(patch.stopall)
        patch.object(install, "product_root", return_value=self.data_root).start()
        patch.object(install, "check_prerequisites").start()
        self.dependencies = patch.object(install, "install_dependencies").start()

    def test_explicit_payload_and_launcher(self):
        with zipfile.ZipFile(self.archive) as archive:
            files = install.verified_payload(archive)
        self.assertEqual(set(files), set(build_release.FILES) |
                         {"requirements-runtime.txt", "portfolioforge", "PortfolioForge.cmd"})
        for forbidden in (".env", "saved_repos.json", "last_folder.json", "logs/app.log"):
            self.assertNotIn(forbidden, files)
        self.assertIn(b"PORTFOLIOFORGE_INSTALLED=1", files["portfolioforge"])
        self.assertIn(b"PORTFOLIOFORGE_INSTALLED=1", files["PortfolioForge.cmd"])
        self.assertNotIn(b"pytest", files["requirements-runtime.txt"])

    def test_release_version_matches_all_entrypoints(self):
        version = build_release.VERSION
        self.assertEqual(version, install.VERSION)
        for name in ("update_checker.py", "templates/index.html", "packaging/bootstrap.go",
                     "portfolio-forge.spec", "README.md", "CHANGELOG.md"):
            self.assertIn(version.encode(), build_release.read_allowed(name), name)
        self.assertEqual(build_release.read_allowed("CHANGELOG.md").count(
            ("## " + version + " —").encode()), 1)

    def test_docker_context_allows_runtime_python_modules(self):
        rules = set(build_release.read_allowed(".dockerignore").decode().splitlines())
        for name in build_release.FILES:
            if name.endswith(".py"):
                self.assertIn("!" + name, rules)
        self.assertIn("**", rules)
        self.assertNotIn("!.env", rules)

    def test_public_source_archive_excludes_local_workflow_and_history(self):
        source = self.root / "source.zip"
        build_release.create_source_archive(source)
        with zipfile.ZipFile(source) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), len(set(names)))
            self.assertEqual(set(names), {"PortfolioForge/" + name for name in build_release.SOURCE_FILES})
            for name in (".git", ".env", "saved_repos.json", "last_folder.json",
                         "logs/app.log", "AGENTS.md", "opencode.json", "forge_dispatch.py",
                         "tests/test_forge_dispatch.py"):
                self.assertNotIn("PortfolioForge/" + name, names)
            self.assertIn("PortfolioForge/.env.example", names)

    def test_install_reinstall_and_uninstall_preserve_user_data(self):
        data = self.data_root / "data"
        data.mkdir(parents=True)
        sentinel = data / "fixture.txt"
        sentinel.write_text("fixture")
        launcher = install.install(self.archive)
        self.assertTrue(launcher.is_file())
        self.assertEqual(json.loads((launcher.parent / install.MARKER).read_text()), install.MARKER_CONTENT)
        self.assertTrue(launcher.stat().st_mode & 0o100)
        with self.assertRaises(FileExistsError):
            install.install(self.archive)
        self.dependencies.assert_called_once()
        install.uninstall()
        self.assertFalse(launcher.parent.exists())
        self.assertEqual(sentinel.read_text(), "fixture")

    def test_failed_install_removes_only_new_version(self):
        data = self.data_root / "data"
        data.mkdir(parents=True)
        sentinel = data / "fixture.txt"
        sentinel.write_text("keep")
        self.dependencies.side_effect = RuntimeError("dependency failure")
        with self.assertRaisesRegex(RuntimeError, "dependency failure"):
            install.install(self.archive)
        self.assertFalse((self.data_root / "app" / install.VERSION).exists())
        self.assertEqual(sentinel.read_text(), "keep")

    def test_unmarked_directory_is_not_deleted(self):
        target = self.data_root / "app" / install.VERSION
        target.mkdir(parents=True)
        sentinel = target / "fixture.txt"
        sentinel.write_text("keep")
        with self.assertRaises(FileNotFoundError):
            install.uninstall()
        self.assertTrue(sentinel.exists())

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture")
    def test_linked_product_or_version_is_refused(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.data_root.symlink_to(outside, target_is_directory=True)
        with self.assertRaises((OSError, RuntimeError)):
            install.install(self.archive)
        self.assertEqual(list(outside.iterdir()), [])
        self.data_root.unlink()
        (self.data_root / "app").mkdir(parents=True)
        target = self.data_root / "app" / install.VERSION
        target.symlink_to(outside, target_is_directory=True)
        with self.assertRaises((OSError, RuntimeError)):
            install.uninstall()
        self.assertTrue(outside.is_dir())

    def test_invalid_archive_cannot_install(self):
        for name, digest in (("../outside", hashlib.sha256(b"x").hexdigest()),
                             ("app.py", "0" * 64)):
            bad = self.root / "bad.pyz"
            with zipfile.ZipFile(bad, "w") as archive:
                archive.writestr("__main__.py", "")
                archive.writestr("manifest.json", json.dumps({
                    "version": install.VERSION, "files": {name: digest}
                }))
                archive.writestr("payload/" + name, b"x")
            with self.assertRaises(RuntimeError):
                install.install(bad)
            self.assertFalse(self.data_root.exists())

    def test_dependency_environment_rejects_external_install_placement(self):
        malicious = {
            "PIP_TARGET": "/fixture/other", "PIP_PREFIX": "/fixture/prefix",
            "PIP_ROOT": "/fixture/root", "PIP_USER": "1",
            "PIP_CONFIG_FILE": "/fixture/config", "pip_target": "/fixture/lowercase",
            "PYTHONHOME": "/fixture/python", "PYTHONPATH": "/fixture/imports",
            "PYTHONUSERBASE": "/fixture/userbase", "VIRTUAL_ENV": "/fixture/venv",
        }
        with patch.dict(os.environ, malicious, clear=True):
            env = install.dependency_environment()
        self.assertEqual(env, {"PIP_CONFIG_FILE": os.devnull})

    def test_offline_wheelhouse_must_be_explicit(self):
        wheelhouse = self.root / "wheels"
        wheelhouse.mkdir()
        launcher = install.install(self.archive, wheelhouse)
        self.dependencies.assert_called_once_with(launcher.parent, wheelhouse)
        with patch.object(install.subprocess, "run") as run:
            with patch.dict(os.environ, {"PIP_TARGET": "/fixture/other"}, clear=True):
                REAL_INSTALL_DEPS(launcher.parent, wheelhouse)
        pip = run.call_args_list[1]
        self.assertIn("--require-virtualenv", pip.args[0])
        self.assertIn("--no-index", pip.args[0])
        self.assertIn(str(wheelhouse), pip.args[0])
        self.assertEqual(pip.kwargs["env"], {"PIP_CONFIG_FILE": os.devnull})


if __name__ == "__main__":
    unittest.main()
