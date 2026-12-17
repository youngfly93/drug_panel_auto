#!/usr/bin/env python3
# 步骤: 将构建目录按文件增量上传到独立发布目录并校验
# 上游: 冻结的提交及本地前端构建、服务器当前版本指针
# 输出: 已核对内容和 REVISION 的新目录，不改变运行指针
# 种子: 无
"""Stage an immutable release. This file also runs on the receiver via stdin."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def digest(root: Path) -> str:
    """Cover names, types, execute bits and file contents, including empty dirs."""
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Release contains a link or special file")
        relative = path.relative_to(root).as_posix()
        if relative == "REVISION":
            continue
        h.update(os.fsencode(relative) + b"\0")
        if path.is_dir():
            h.update(b"d")
        else:
            h.update(b"x" if path.stat().st_mode & 0o111 else b"f")
            sha = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    sha.update(chunk)
            h.update(sha.digest())
    return h.hexdigest()


def receiver(action, root, pointer, short, revision, expected, temporary=""):
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or not (
        re.fullmatch(r"[0-9a-f]{7,40}", short) and revision.startswith(short)
    ):
        raise ValueError("Invalid release revision")
    releases = Path(root).resolve(strict=True)
    target = releases / short
    prefix = f".incoming-{short}-"
    if action == "prepare":
        if target.is_symlink():
            raise ValueError("Invalid existing release path")
        if target.exists():
            if (target / "REVISION").read_text().strip() != revision or digest(target) != expected:
                raise ValueError("Existing immutable release differs; refusing to replace it")
            return {"ready": True}
        basis = ""
        if Path(pointer).is_file():
            current = Path(Path(pointer).read_text().strip()).resolve(strict=True)
            if current.parent != releases or not re.fullmatch(r"[a-f0-9]{7,40}", current.name):
                raise ValueError("Invalid current release directory")
            current_rev = (current / "REVISION").read_text().strip()
            if not re.fullmatch(r"[0-9a-f]{40}", current_rev) or not current_rev.startswith(current.name):
                raise ValueError("Invalid current release identity")
            basis = str(current)
        return {"temporary": tempfile.mkdtemp(prefix=prefix, dir=releases), "basis": basis}
    stage = Path(temporary)
    if stage.parent != releases or not stage.name.startswith(prefix) or stage.is_symlink():
        raise ValueError("Invalid staging directory")
    if action == "discard":
        if stage.is_dir():
            shutil.rmtree(stage)
        return {}
    if action != "publish" or digest(stage) != expected:
        raise ValueError("Staged release SHA-256 mismatch")
    with (stage / "REVISION").open("x") as stamp:
        stamp.write(revision + "\n")
    if target.exists() or target.is_symlink():
        raise FileExistsError("Concurrent release detected")
    stage.rename(target)
    return {"ready": True}


def stage_release(host, source, root, pointer, short, revision):
    # rsync also parses host:path operands. Do not accept shell syntax there.
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*", host):
        raise ValueError("Invalid SSH host")
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", root) or ".." in Path(root).parts:
        raise ValueError("Invalid releases path")
    source = Path(source).resolve(strict=True)
    if (source / "REVISION").exists():
        raise ValueError("Build must not provide its own REVISION")
    expected = digest(source)
    helper = Path(__file__).read_bytes()

    def remote(action, temporary=""):
        cmd = ["python3", "-", "--receive", action, root, pointer, short, revision, expected, temporary]
        return json.loads(subprocess.check_output(["ssh", host, shlex.join(cmd)], input=helper))

    prepared = remote("prepare")
    if not prepared.get("ready"):
        temporary = prepared["temporary"]
        basis = prepared["basis"]
        if not re.fullmatch(re.escape(root.rstrip("/")) + r"/\.incoming-" + short + r"-[\w-]+", temporary):
            raise ValueError("Unexpected remote staging path")
        try:
            command = ["rsync", "-azc", "--stats"]
            if basis:
                # Receiver copies unchanged files locally, without hard links.
                command.append("--copy-dest=" + basis)
            subprocess.run([*command, str(source) + "/", host + ":" + temporary + "/"], check=True)
            remote("publish", temporary)
        except BaseException:
            try:
                remote("discard", temporary)
            except Exception:
                print("Unpublished temporary directory retained:", temporary, file=sys.stderr)
            raise
    print(f"staged_revision={revision} tree_sha256={expected}")


if __name__ == "__main__":
    if sys.argv[1] == "--receive":
        print(json.dumps(receiver(*sys.argv[2:])))
    else:
        stage_release(*sys.argv[1:])
