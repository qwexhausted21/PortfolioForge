import os
from pathlib import Path
import subprocess

import pytest

from merge_engine import MergeError, local_merge_plan, export_repository
from local_output import output_directory, publish_directory


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
    return subprocess.check_output(["git", "-c", "user.name=Fixture",
                                    "-c", "user.email=fixture@example.invalid",
                                    "-c", "commit.gpgsign=false", *args],
                                   cwd=root, env=env, stderr=subprocess.DEVNULL).decode().strip()


def data(a, b, parent, **changes):
    return {"left": str(a), "right": str(b), "destination": str(parent), "name": "merged",
            "left_revision": "WORKTREE", "right_revision": "WORKTREE", "policy": "stop",
            "allow_unrelated": False, **changes}


@pytest.fixture
def independent(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "same.txt").write_text("same\n")
    (b / "same.txt").write_text("same\n")
    (a / "a.txt").write_text("only A\n")
    (b / "b.txt").write_text("only B\n")
    return a, b


def test_merge_engine_independent_requires_consent_and_preserves_sources(tmp_path, independent):
    a, b = independent
    with pytest.raises(MergeError, match="общей истории"):
        with local_merge_plan(data(a, b, tmp_path)):
            pytest.fail("unrelated consent bypass")
    request = data(a, b, tmp_path, allow_unrelated=True)
    with local_merge_plan(request) as (work, plan, result, commit, roots):
        assert not result["blocked"] and result["base"] is None
        assert result["file_count"] == 3 and not result["conflicts"]
        assert result["changes"] == [{"path": "a.txt", "status": "added"}]
        assert len(git(work, "rev-list", "--parents", "-n", "1", commit).split()) == 3
        export = tmp_path / "prepared"
        export.mkdir()
        export_repository(work, plan, commit, export)
        with output_directory(tmp_path) as directory:
            publish_directory(directory, "merged", export)
        assert git(tmp_path / "merged", "rev-parse", "HEAD") == commit
        assert git(tmp_path / "merged", "status", "--porcelain") == ""
        assert (tmp_path / "merged" / "b.txt").read_text() == "only B\n"
        assert (tmp_path / "merged" / "a.txt").read_text() == "only A\n"
    assert sorted(p.name for p in a.iterdir()) == ["a.txt", "same.txt"]
    assert sorted(p.name for p in b.iterdir()) == ["b.txt", "same.txt"]
    with local_merge_plan(request) as (_, _, repeated, _, _):
        assert repeated["stamp"] == result["stamp"]


@pytest.mark.parametrize("policy,expected", [("stop",None),("local","left\n"),("remote","right\n")])
def test_merge_engine_add_add_policy_keeps_nonconflicting_files(tmp_path, independent, policy, expected):
    a,b = independent
    (a/"same.txt").write_text("left\n")
    (b/"same.txt").write_text("right\n")
    with local_merge_plan(data(a,b,tmp_path,allow_unrelated=True,policy=policy)) as (work,plan,result,commit,_):
        assert result["conflicts"] == [{"path":"same.txt","kind":"add/add","resolution":"blocked" if expected is None else policy}]
        assert result["blocked"] == (expected is None)
        if expected is not None:
            assert git(work,"show",commit+":same.txt") == expected.strip()
            assert set(git(work,"ls-tree","--name-only",commit).splitlines()) == {"a.txt","b.txt","same.txt"}


@pytest.fixture
def branches(tmp_path):
    root = tmp_path/"repo"
    root.mkdir()
    git(root,"init","-b","main")
    (root/"code.txt").write_text("first\nkeep1\nkeep2\nkeep3\nlast\n")
    (root/"delete.txt").write_text("original\n")
    git(root,"add",".");git(root,"commit","-m","base")
    base=git(root,"rev-parse","HEAD")
    git(root,"checkout","-b","left")
    (root/"code.txt").write_text("LEFT\nkeep1\nkeep2\nkeep3\nlast\n")
    (root/"left.txt").write_text("left\n")
    git(root,"add",".");git(root,"commit","-m","left")
    git(root,"checkout","-b","right",base)
    (root/"code.txt").write_text("first\nkeep1\nkeep2\nkeep3\nRIGHT\n")
    (root/"right.txt").write_text("right\n")
    git(root,"add",".");git(root,"commit","-m","right")
    return root,base


def test_merge_engine_branches_three_way_nonoverlap_and_dirty_checkout(tmp_path, branches):
    root,base=branches
    (root/"code.txt").write_text("unsaved working file\n")
    index=(root/".git/index").read_bytes()
    head=git(root,"rev-parse","HEAD")
    request=data(root,root,tmp_path,left_revision="refs/heads/left",right_revision="refs/heads/right")
    with local_merge_plan(request) as (work,plan,result,commit,_):
        assert result["base"]==base and not result["blocked"] and not result["conflicts"]
        assert git(work,"show",commit+":code.txt")=="LEFT\nkeep1\nkeep2\nkeep3\nRIGHT"
        assert set(git(work,"ls-tree","--name-only",commit).splitlines())=={"code.txt","delete.txt","left.txt","right.txt"}
    assert (root/"code.txt").read_text()=="unsaved working file\n"
    assert (root/".git/index").read_bytes()==index
    assert git(root,"rev-parse","HEAD")==head


@pytest.mark.parametrize("policy,first", [("stop",None),("local","LEFT"),("remote","OTHER")])
def test_merge_engine_overlapping_hunks_preserve_independent_edit(tmp_path, branches,policy,first):
    root,base=branches
    (root/"code.txt").write_text("OTHER\nkeep1\nkeep2\nkeep3\nRIGHT\n")
    git(root,"add","code.txt");git(root,"commit","-m","overlap")
    request=data(root,root,tmp_path,left_revision="refs/heads/left",right_revision="refs/heads/right",policy=policy)
    with local_merge_plan(request) as (work,plan,result,commit,_):
        assert result["blocked"]==(first is None)
        assert result["conflicts"]==[{"path":"code.txt","kind":"text","resolution":"blocked" if first is None else policy}]
        if first is not None:
            assert git(work,"show",commit+":code.txt")==first+"\nkeep1\nkeep2\nkeep3\nRIGHT"


def test_merge_engine_fast_forward(tmp_path,branches):
    root,base=branches
    request=data(root,root,tmp_path,left_revision=base,right_revision="refs/heads/right")
    with local_merge_plan(request) as (_,_,result,commit,_):
        assert commit==git(root,"rev-parse","refs/heads/right")
        assert result["changes"]==[]


def test_merge_engine_rename_ambiguity_fails_closed(tmp_path,branches):
    root,base=branches
    git(root,"checkout","left");git(root,"mv","delete.txt","renamed.txt");git(root,"commit","-m","rename")
    git(root,"checkout","right");(root/"delete.txt").write_text("changed\n")
    git(root,"add","delete.txt");git(root,"commit","-m","modify")
    request=data(root,root,tmp_path,left_revision="refs/heads/left",right_revision="refs/heads/right",policy="local")
    with local_merge_plan(request) as (_,_,result,commit,_):
        assert result["blocked"] and commit is None
        assert any(c["kind"]=="rename-ambiguous" for c in result["conflicts"])


@pytest.mark.parametrize("kind",["case","directory","symlink","secret"])
def test_merge_engine_rejects_unsafe_sources(tmp_path,independent,kind):
    a,b=independent
    if kind=="case":
        (a/"File").write_text("a");(b/"file").write_text("b")
    elif kind=="directory":
        (a/"path").write_text("a");(b/"path").mkdir();(b/"path"/"item").write_text("b")
    elif kind=="symlink":
        try: (a/"link").symlink_to(b/"b.txt")
        except OSError: pytest.skip("Symlink creation unavailable")
    else:
        (a/"secret.txt").write_text("ghp_"+"Z"*36)
    with pytest.raises(MergeError) as error:
        with local_merge_plan(data(a,b,tmp_path,allow_unrelated=True,policy="remote")):
            pytest.fail("unsafe source accepted")
    assert ("Z"*36) not in str(error.value)


def test_merge_engine_blocks_hidden_history_secret(tmp_path, branches):
    root,base=branches
    fixture="ghp_"+"Z"*36
    (root/"hidden.txt").write_text(fixture)
    git(root,"add",".");git(root,"commit","-m","fixture")
    (root/"hidden.txt").unlink();git(root,"add","-A");git(root,"commit","-m","remove")
    with pytest.raises(MergeError,match="истории"):
        with local_merge_plan(data(root,root,tmp_path,left_revision="refs/heads/left",
                                   right_revision="refs/heads/right",policy="local")):
            pytest.fail("unsafe history accepted")


def test_merge_engine_directory_promotion_never_overwrites(tmp_path):
    prepared=tmp_path/"prepared";prepared.mkdir();(prepared/"file").write_text("verified")
    existing=tmp_path/"merged";existing.mkdir();(existing/"file").write_text("owner")
    with output_directory(tmp_path) as directory:
        with pytest.raises(FileExistsError):publish_directory(directory,"merged",prepared)
    assert (existing/"file").read_text()=="owner"


def test_merge_engine_rejects_shared_output_namespace(tmp_path):
    from local_output import OutputError
    prepared = tmp_path / "prepared"; prepared.mkdir()
    (prepared / "file").write_text("verified")
    shared = tmp_path / "shared"; shared.mkdir(); shared.chmod(0o777)
    with output_directory(shared) as directory:
        with pytest.raises(OutputError):
            publish_directory(directory, "merged", prepared)
    assert not list(shared.iterdir())


def test_merge_engine_verifies_complete_staged_tree(tmp_path, monkeypatch):
    import local_output
    prepared = tmp_path / "prepared"; prepared.mkdir()
    (prepared / "file").write_text("verified")
    copy = local_output._copy_private_tree
    def inject(source, destination, **kwargs):
        copy(source, destination, **kwargs)
        (destination / "unexpected").write_text("not approved")
    monkeypatch.setattr(local_output, "_copy_private_tree", inject)
    with output_directory(tmp_path) as directory:
        with pytest.raises(local_output.OutputError):
            publish_directory(directory, "merged", prepared)
    assert not (tmp_path / "merged").exists()
    assert not list(tmp_path.glob(".portfolioforge-merge-*"))


def test_merge_engine_forged_remote_checkpoint_cannot_authorize_unrelated(tmp_path):
    from merge_engine import publication_base, Report
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "remote").write_text("remote")
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", "remote root")
    marker = "PortfolioForge checkpoint " + "a" * 64
    git(tmp_path, "commit", "--allow-empty", "-m", marker)
    remote = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "--orphan", "local")
    git(tmp_path, "rm", "-rf", ".")
    (tmp_path / "local").write_text("local")
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", "local root")
    local = git(tmp_path, "rev-parse", "HEAD")
    with pytest.raises(MergeError, match="общей истории"):
        publication_base(tmp_path, remote, local, marker, False, Report())
    assert publication_base(tmp_path, remote, local, marker, True, Report()) is None


def test_merge_engine_windows_archive_preserves_complete_repository(tmp_path, monkeypatch, independent):
    import local_output
    import zipfile
    a, b = independent
    with local_merge_plan(data(a, b, tmp_path, allow_unrelated=True)) as (work, plan, result, commit, _):
        export = tmp_path / "prepared"; export.mkdir()
        export_repository(work, plan, commit, export)
        class CapturedOutput:
            def write(self, name, writer):
                with (tmp_path / name).open("xb") as target:
                    writer(target)
        monkeypatch.setattr(local_output.sys, "platform", "win32")
        assert local_output.publish_merged_project(CapturedOutput(), "merged", export) == "merged.zip"
        with zipfile.ZipFile(tmp_path / "merged.zip") as archive:
            assert archive.testzip() is None
            assert ".git/HEAD" in archive.namelist()
            assert archive.read("a.txt") == b"only A\n"
            assert archive.read("b.txt") == b"only B\n"
            assert archive.read(".git/refs/heads/main").decode().strip() == commit
        with pytest.raises(FileExistsError):
            local_output.publish_merged_project(CapturedOutput(), "merged", export)
