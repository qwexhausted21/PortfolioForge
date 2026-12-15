import os
from pathlib import Path

import pytest

from local_output import OutputError, output_directory
from project_templates import TemplateError, generate_templates, NAMES


def data(folder, **changes):
    return {"folder": str(folder), "stack": "python", "name": "sample", "version": "v2-beta",
            "license": "", "holder": "", "year": "", "files": ["README.md", ".gitignore", "CHANGELOG.md"], **changes}


@pytest.mark.parametrize("stack,expected", [("python", "__pycache__/"), ("javascript", "node_modules/"),
                                          ("rust", "target/"), ("universal", ".env")])
def test_project_templates_stacks_and_single_version(tmp_path, stack, expected):
    result = generate_templates(data(tmp_path, stack=stack))
    assert expected in result[".gitignore"]
    assert "# sample" in result["README.md"]
    assert result["CHANGELOG.md"].count("## v2-beta —") == 1
    assert "🇷🇺 Русский" in result["CHANGELOG.md"] and "🇬🇧 English" in result["CHANGELOG.md"]
    assert "LICENSE" not in result and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("license", ["MIT", "0BSD"])
def test_project_templates_license_is_explicit(tmp_path, license):
    with pytest.raises(TemplateError):
        generate_templates(data(tmp_path, files=list(NAMES)))
    result = generate_templates(data(tmp_path, files=list(NAMES), license=license, holder="Example Author", year="2026"))
    assert "2026 Example Author" in result["LICENSE"]
    assert "PERMISSION" in result["LICENSE"].upper() and set(result) == set(NAMES)


@pytest.mark.parametrize("files", [["../README.md"], ["README.md", "README.md"], [], ["CON"], [42]])
def test_project_templates_rejects_bad_names(tmp_path, files):
    with pytest.raises(TemplateError):
        generate_templates(data(tmp_path, files=files))


def test_project_templates_exclusive_write_and_symlink(tmp_path):
    with output_directory(str(tmp_path)) as directory:
        directory.write("README.md", lambda stream: stream.write(b"new"))
        with pytest.raises(FileExistsError):
            directory.write("README.md", lambda stream: stream.write(b"overwrite"))
        assert (tmp_path / "README.md").read_bytes() == b"new"
        target = tmp_path / "uncreated"
        try:
            (tmp_path / "LICENSE").symlink_to(target)
        except OSError:
            pytest.skip("Symlinks unavailable")
        with pytest.raises(FileExistsError):
            directory.write("LICENSE", lambda stream: stream.write(b"forbidden"))
        assert not target.exists()
    assert not list(tmp_path.glob(".portfolioforge-*.tmp"))


def test_project_templates_failed_writer_never_exposes_file(tmp_path):
    def writer(stream):
        stream.write(b"partial")
        raise ValueError("fixture")
    with output_directory(str(tmp_path)) as directory:
        with pytest.raises(ValueError):
            directory.write("README.md", writer)
        assert not directory.exists("README.md")
    assert list(tmp_path.iterdir()) == []


def test_project_templates_rejects_symlink_directory(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks unavailable")
    with pytest.raises((OutputError, OSError)):
        with output_directory(str(linked)):
            pytest.fail("Linked directory accepted")


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor race fixture")
def test_project_templates_directory_replacement_rejected(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with output_directory(str(project)) as directory:
        project.rename(tmp_path / "original")
        project.mkdir()
        with pytest.raises(OutputError):
            directory.write("README.md", lambda stream: stream.write(b"unexpected"))
    assert list(project.iterdir()) == [] and list((tmp_path / "original").iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX unnamed inode fixture")
def test_project_templates_inode_bound_promotion_and_late_conflict(tmp_path):
    with output_directory(str(tmp_path)) as directory:
        def writer(stream):
            stream.write(b"verified")
            assert list(tmp_path.iterdir()) == []
            (tmp_path / "README.md").write_bytes(b"concurrent")
        with pytest.raises(FileExistsError):
            directory.write("README.md", writer)
        assert (tmp_path / "README.md").read_bytes() == b"concurrent"
        def valid(stream):
            stream.write(b"verified")
            assert [p.name for p in tmp_path.iterdir()] == ["README.md"]
        directory.write("LICENSE", valid)
        assert (tmp_path / "LICENSE").read_bytes() == b"verified"


@pytest.mark.parametrize("holder", ["Example\u202eOwner", "Example " + "=".join(("token", "AbCdEf" + "1234567890"))])
def test_project_templates_rejects_unsafe_holder(tmp_path, holder):
    with pytest.raises(TemplateError):
        generate_templates(data(tmp_path, files=["LICENSE"], license="MIT", holder=holder, year="2026"))
