"""Integration tests use a local SSH / rsync boundary, never a real service."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.stage_immutable_release import digest, receiver, stage_release


@pytest.fixture
def releases(tmp_path):
    root = tmp_path / "releases"
    current = root / ("a" * 7)
    current.mkdir(parents=True)
    (current / "REVISION").write_text("a" * 40 + "\n")
    (current / "same").write_bytes(b"same")
    (current / "removed").write_bytes(b"removed")
    pointer = tmp_path / "pointer"
    pointer.write_text(str(current) + "\n")
    build = tmp_path / "build"
    build.mkdir()
    (build / "same").write_bytes(b"same")
    (build / "added").write_bytes(b"added")
    (build / "empty").mkdir()
    return root, current, pointer, build


@pytest.mark.skipif(not shutil.which("rsync"), reason="rsync not installed")
def test_incremental_release_roundtrip_and_retries(releases, monkeypatch):
    root, current, pointer, build = releases
    real_run = subprocess.run
    calls = []

    def local_transport(cmd, **kwargs):
        if cmd[0] == "ssh":
            assert cmd[1] == "local"
            return real_run(["sh", "-c", cmd[2]], **kwargs)
        assert cmd[0] == "rsync" and cmd[-1].startswith("local:")
        calls.append(cmd)
        return real_run([*cmd[:-1], cmd[-1][6:]], **kwargs)

    monkeypatch.setattr(subprocess, "run", local_transport)
    args = ("local", str(build), str(root), str(pointer), "b" * 7, "b" * 40)
    stage_release(*args)
    target = root / ("b" * 7)
    assert pointer.read_text().strip() == str(current)
    assert digest(target) == digest(build)
    assert (target / "REVISION").read_text().strip() == "b" * 40
    assert (target / "empty").is_dir()
    assert not (target / "removed").exists()
    assert (current / "removed").is_file()
    assert not os.path.samefile(current / "same", target / "same")
    stage_release(*args)
    assert len(calls) == 1 and "--copy-dest=" + str(current) in calls[0]
    (build / "same").write_bytes(b"evil")
    with pytest.raises(subprocess.CalledProcessError):
        stage_release(*args)
    assert (target / "same").read_bytes() == b"same"


def test_corrupt_transfer_cannot_publish_or_discard_existing_release(releases):
    root, current, pointer, build = releases
    args = (root, pointer, "b" * 7, "b" * 40, digest(build))
    stage = receiver("prepare", *args)["temporary"]
    (Path(stage) / "corrupt").write_bytes(b"oops")
    with pytest.raises(ValueError, match="SHA-256"):
        receiver("publish", *args, stage)
    with pytest.raises(ValueError, match="staging"):
        receiver("discard", *args, str(current))
    receiver("discard", *args, stage)
    assert not Path(stage).exists()
    assert list(root.iterdir()) == [current]
    assert pointer.read_text().strip() == str(current)


def test_release_rejects_symlinks_and_untrusted_bases(releases):
    root, current, pointer, build = releases
    pointer.write_text(str(build))
    with pytest.raises(ValueError, match="current release"):
        receiver("prepare", root, pointer, "b" * 7, "b" * 40, digest(build))
    (build / "link").symlink_to(current / "same")
    with pytest.raises(ValueError, match="link"):
        digest(build)
