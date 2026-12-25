"""Exercise the installed cron entry points without touching real connectors."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/iyun129_watchdog_cloudflared.sh"
STUCK = "backoff:9 unacked:1 lastack:265684 lastrcv:278609 retrans:1/22"
FRESH = "lastrcv:2581 lastack:2039 retrans:0/12"


def _fixture(tmp_path, standby=False):
    tag = "-standby" if standby else ""
    suffix = "_standby" if standby else ""
    port = 20243 if standby else 20242
    script = tmp_path / f"watchdog_panel_cloudflared{suffix}.sh"
    shutil.copyfile(SCRIPT, script)
    (tmp_path / f"panel-cloudflared{tag}.pid").write_text(str(os.getpid()))
    (tmp_path / "test-only").write_text("fixture")
    (tmp_path / f"start_panel_cloudflared{suffix}.sh").write_text(
        'echo "started" >> "$RUNTIME_DIR/starts"\n'
    )
    tools = {
        "sleep": "exit 0",
        "flock": 'exit "${LOCKED:-0}"',
        "cat": (
            'case "$1" in /proc/*/comm) echo "${PROCESS:-cloudflared}";; '
            '*) exec /bin/cat "$@";; esac'
        ),
        "curl": (
            'echo "$@" >> "$RUNTIME_DIR/urls"\necho "cloudflared_tunnel_ha_connections ${COUNT:-2}"'
        ),
        "ss": (
            'if [ -e "$RUNTIME_DIR/sampled" ]; then printf "%s\\n" "$SECOND"; '
            'else touch "$RUNTIME_DIR/sampled"; printf "%s\\n" "$FIRST"; fi\n'
            'exit "${SS_EXIT:-0}"'
        ),
    }
    for cmd, content in tools.items():
        path = tmp_path / cmd
        path.write_text("#!/bin/sh\n" + content + "\n")
        path.chmod(0o700)

    def run(*edges, second=None, **flags):
        def sockets(samples):
            return "\n".join(
                f'ESTAB 0 39 local:5678 edge:7844 users:(("cloudflared",pid={pid},fd=3)) {stats}'
                for pid, stats in [(os.getpid(), s) for s in samples] + [(os.getpid() + 1, FRESH)]
            )

        (tmp_path / "sampled").unlink(missing_ok=True)
        env = {
            "RUNTIME_DIR": str(tmp_path),
            "CLOUDFLARED_TOKEN_FILE": str(tmp_path / "test-only"),
            "TUNNEL_RESTART_THRESHOLD": "1",
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "FIRST": sockets(edges),
            "SECOND": sockets(edges if second is None else second),
            **flags,
        }
        result = subprocess.run(["bash", str(script)], env=env, timeout=8)
        urls = tmp_path / "urls"
        if urls.exists():
            assert all(f":{port}/metrics" in line for line in urls.read_text().splitlines())
        return result.returncode

    return run


@pytest.mark.parametrize("standby", [False, True])
def test_stalled_despite_healthy_metrics_restarts_once(tmp_path, standby):
    run = _fixture(tmp_path, standby)
    assert run(STUCK, STUCK) == 0
    assert (tmp_path / "starts").read_text() == "started\n"
    assert run(STUCK, STUCK) == 0
    assert (tmp_path / "starts").read_text() == "started\n"


@pytest.mark.parametrize(
    "samples,options",
    [
        ([STUCK, FRESH], {}),
        ([STUCK, STUCK.replace("unacked:1", "unacked:0")], {}),
        ([STUCK, STUCK.replace("lastack:265684", "lastack:451")], {}),
        ([STUCK], {}),
        ([], {}),
        ([STUCK, STUCK], {"second": [FRESH, STUCK]}),
        ([STUCK, STUCK], {"SS_EXIT": "1"}),
        ([STUCK, STUCK], {"LOCKED": "1"}),
    ],
)
def test_no_restart_on_ambiguous_or_recovering_edges(tmp_path, samples, options):
    assert _fixture(tmp_path)(*samples, **options) == 0
    assert not (tmp_path / "starts").exists()


def test_zero_connection_recovery_and_reused_pid_protection(tmp_path):
    run = _fixture(tmp_path)
    assert run(COUNT="0", PROCESS="python") != 0
    assert not (tmp_path / "starts").exists()
    assert run(COUNT="0") == 0
    assert (tmp_path / "starts").read_text() == "started\n"
