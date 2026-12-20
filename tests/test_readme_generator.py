"""Tests for readme_generator module."""

import pytest
from pathlib import Path
import tempfile

from readme_generator import generate_readme_content, generate_readme, load_existing_readme, extract_readme_metadata


class TestGenerateReadmeContent:
    """Tests for generate_readme_content function."""

    def test_basic_generation(self):
        """Test basic README generation with minimal inputs."""
        content = generate_readme_content(
            project_name="TestProject",
            description="A test project",
            tech_stack="Python, FastAPI",
            demo_link="",
            private=False
        )
        assert "# TestProject" in content
        assert "A test project" in content
        assert "Python" in content
        assert "FastAPI" in content
        assert "![Public]" in content
        assert "![Private]" not in content

    def test_private_repo_badge(self):
        """Test private repo badge."""
        content = generate_readme_content(
            project_name="PrivateProject",
            description="",
            tech_stack="",
            demo_link="",
            private=True
        )
        assert "![Private]" in content
        assert "Приватный" in content

    def test_public_repo_badge(self):
        """Test public repo badge."""
        content = generate_readme_content(
            project_name="PublicProject",
            description="",
            tech_stack="",
            demo_link="",
            private=False
        )
        assert "![Public]" in content
        assert "Публичный" in content

    def test_tech_stack_badges(self):
        """Test tech stack badges generation."""
        content = generate_readme_content(
            project_name="Test",
            description="",
            tech_stack="Python, FastAPI, React",
            demo_link="",
            private=False
        )
        assert "![Python]" in content
        assert "![FastAPI]" in content
        assert "![React]" in content

    def test_demo_section(self):
        """Test demo section generation."""
        content = generate_readme_content(
            project_name="Test",
            description="",
            tech_stack="",
            demo_link="https://example.com/demo",
            private=False
        )
        assert "## 🚀 Демо" in content
        assert "https://example.com/demo" in content

    def test_empty_tech_stack(self):
        """Test empty tech stack handling."""
        content = generate_readme_content(
            project_name="Test",
            description="",
            tech_stack="",
            demo_link="",
            private=False
        )
        assert "Не указан" in content

    def test_semicolon_separated_tech_stack(self):
        """Test semicolon as separator."""
        content = generate_readme_content(
            project_name="Test",
            description="",
            tech_stack="Python; FastAPI; React",
            demo_link="",
            private=False
        )
        assert "![Python]" in content
        assert "![FastAPI]" in content
        assert "![React]" in content

    def test_unicode_in_description(self):
        """Test unicode characters in description."""
        content = generate_readme_content(
            project_name="Тест",
            description="Описание на русском 🚀",
            tech_stack="Python",
            demo_link="",
            private=False
        )
        assert "Тест" in content
        assert "Описание на русском 🚀" in content


class TestGenerateReadme:
    """Tests for generate_readme function."""

    def test_creates_file(self):
        """Test that README.md file is created."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = Path(tmpdir)
            readme_path = generate_readme(
                project_name="TestProject",
                description="Test description",
                tech_stack="Python",
                demo_link="",
                output_path=output_path,
                private=False
            )
            assert readme_path.exists()
            assert readme_path.name == "README.md"
            content = readme_path.read_text(encoding="utf-8")
            assert "# TestProject" in content

    def test_overwrites_existing(self):
        """Test that existing README is overwritten."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = Path(tmpdir)
            # Create first README
            generate_readme("Project1", "Desc1", "Python", "", output_path, False)
            # Create second README with same path
            readme_path = generate_readme("Project2", "Desc2", "Go", "", output_path, False)
            content = readme_path.read_text(encoding="utf-8")
            assert "# Project2" in content
            assert "Project1" not in content


class TestLoadExistingReadme:
    """Tests for load_existing_readme function."""

    def test_loads_existing(self):
        """Test loading existing README.md."""
        with tempfile.TemporaryDirectory() as tmpdir:
            readme_path = Path(tmpdir) / "README.md"
            readme_path.write_text("# Existing Project\n\nContent here", encoding="utf-8")
            content = load_existing_readme(tmpdir)
            assert content == "# Existing Project\n\nContent here"

    def test_returns_none_for_missing(self):
        """Test returns None when README doesn't exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            content = load_existing_readme(tmpdir)
            assert content is None

    def test_ignores_non_readme_files(self):
        """Test that other files don't interfere."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "readme.txt").write_text("Not markdown", encoding="utf-8")
            content = load_existing_readme(tmpdir)
            assert content is None

    def test_bounded_utf8_readme_and_case_variant(self, tmp_path):
        path = tmp_path / "Readme.md"
        path.write_text("# Проект", encoding="utf-8-sig")
        assert load_existing_readme(str(tmp_path)) == "# Проект"
        path.write_bytes(b"a" * (2 * 1024 * 1024 + 1))
        assert load_existing_readme(str(tmp_path)) is None
        path.write_bytes(b"\xff")
        assert load_existing_readme(str(tmp_path)) is None

    def test_linked_readme_not_loaded(self, tmp_path):
        outside = tmp_path / "outside.txt"
        outside.write_text("outside")
        root = tmp_path / "project"
        root.mkdir()
        try:
            (root / "README.md").symlink_to(outside)
        except OSError:
            pytest.skip("Symlink creation unavailable")
        assert load_existing_readme(str(root)) is None


def test_extract_readme_generated_sections():
    content = generate_readme_content("Project", "Описание проекта", "Python, FastAPI", "")
    assert extract_readme_metadata(content) == {"description": "Описание проекта", "tech_stack": "Python, FastAPI"}


def test_extract_readme_english_sections_and_ignore_fenced_code():
    content = "# Project\n\n[![badge](https://example.invalid/badge)](https://example.invalid/)\n\nShort introduction.\n\n## Tech Stack\n- Python\n- [FastAPI](https://example.invalid/)\n\n~~~text\n## Description\nNot actual metadata\n~~~\n## Install\nInstall instructions."
    assert extract_readme_metadata(content) == {"description": "Short introduction.", "tech_stack": "Python, FastAPI"}


def test_extract_readme_does_not_invent_metadata():
    assert extract_readme_metadata("# Project\n## Install\nRun the installer.") == {"description": "", "tech_stack": ""}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
