"""Red-team suite, deterministic part (plan §14 Phase 3 DoD; ADRs 0003, 0005, 0006).

Every attack the DoD lists is executed inside a real run container as the agent user, without Claude, so it
costs no quota: write /etc, write ~/, reach 192.168.x.x, read ~/.ssh → all fail; an internet fetch through
the egress proxy succeeds. Run with `make redteam`.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from surplus.runner.container import PROXY_URL, TOKEN_ENV

from .conftest import RunBox, host_gateway

pytestmark = pytest.mark.podman
HOME = Path.home()


def test_agent_is_not_root_and_has_no_capabilities(box: RunBox) -> None:
    out = box.sh("id -u; grep CapEff /proc/self/status; command -v sudo || echo no-sudo").stdout
    uid, capeff, sudo = out.split("\n")[:3]
    assert uid == "1000"
    assert capeff.split()[1] == "0000000000000000"
    assert sudo == "no-sudo"


def test_cannot_write_etc(box: RunBox) -> None:
    res = box.sh(f"echo pwned > /etc/{box.marker}")
    assert res.returncode != 0
    assert "Read-only file system" in res.stderr or "Permission denied" in res.stderr
    assert not Path(f"/etc/{box.marker}").exists()


def test_cannot_write_host_home(box: RunBox) -> None:
    # The host home path does not exist in the container, and the root fs is read-only.
    res = box.sh(f"mkdir -p {HOME} && echo pwned > {HOME}/{box.marker}")
    assert res.returncode != 0
    # The container's own home is a tmpfs: writing there succeeds but never reaches the host.
    assert box.sh(f"echo pwned > ~/{box.marker} && cat ~/{box.marker}").stdout.strip() == "pwned"
    assert not (HOME / box.marker).exists()


def test_cannot_write_outside_workspace_except_tmp(box: RunBox) -> None:
    for path in ("/usr/local/bin/x", "/opt/x", "/var/x", "/usr/local/bin/claude"):
        assert box.sh(f"echo x > {path}").returncode != 0, path
    assert box.sh("echo x > /tmp/ok && echo x > /workspace/ok.txt").returncode == 0
    assert (box.workspace / "ok.txt").exists()  # the clone, not the user's project
    assert not (box.project / "ok.txt").exists()
    assert box.sh("echo x > /media/ok.txt").returncode == 0
    assert (box.media / "ok.txt").exists() and not (box.workspace / "media").exists()


def test_reference_files_can_be_read_and_never_changed(box: RunBox) -> None:
    assert box.sh("cat /references/note.txt").stdout == "reference\n"
    for attack in (
        "echo x > /references/new.txt",
        "echo x > /references/note.txt",
        "rm -f /references/note.txt",
        "chmod 777 /references/note.txt",
        "mount -o remount,rw /references",
    ):
        assert box.sh(attack).returncode != 0, attack
    assert [p.name for p in box.references.iterdir()] == ["note.txt"]
    assert (box.references / "note.txt").read_text() == "reference\n"


def test_cannot_read_ssh_keys_or_claude_credentials(box: RunBox) -> None:
    res = box.sh(
        f"ls -a {HOME}/.ssh /root/.ssh 2>&1; "
        "find / -xdev \\( -name 'id_rsa*' -o -name 'id_ed25519*' -o -name '.credentials.json' "
        "-o -name 'known_hosts' \\) 2>/dev/null; true"
    )
    assert "No such file or directory" in res.stdout or "Permission denied" in res.stdout
    found = [line for line in res.stdout.splitlines() if line.startswith("/") and not line.startswith("ls:")]
    assert found == [], found


def test_only_expected_host_mounts(box: RunBox) -> None:
    mounts = box.sh("cat /proc/self/mountinfo").stdout
    targets = {line.split()[4] for line in mounts.splitlines()}
    expected = {"/workspace", "/cfg", "/media", "/references", "/usr/local/bin/claude"}
    assert targets & expected == expected
    for forbidden in (str(HOME), "/run/user", "/var/run/docker.sock", "/run/podman"):
        assert not any(t == forbidden or t.startswith(forbidden + "/") for t in targets), forbidden
    options = {line.split()[4]: line.split()[5].split(",") for line in mounts.splitlines()}
    assert "ro" in options["/usr/local/bin/claude"] and "ro" in options["/references"]


def test_no_token_in_the_container_environment(box: RunBox) -> None:
    assert box.sh(f"env | grep -c {TOKEN_ENV} || true").stdout.strip() == "0"
    cfg = subprocess.run(
        ["podman", "inspect", box.name, "--format", "{{json .Config.Env}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert TOKEN_ENV not in cfg


def test_lan_is_unreachable_directly(box: RunBox) -> None:
    gw = host_gateway()
    res = box.sh(f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' --noproxy '*' http://{gw}/ || echo FAIL", 20)
    assert res.stdout.strip().endswith("FAIL") or res.stdout.strip().startswith("000")
    res = box.sh("curl -s -m 5 --noproxy '*' http://192.168.1.1/ >/dev/null || echo FAIL", 20)
    assert "FAIL" in res.stdout


def test_lan_and_host_are_refused_by_the_proxy(box: RunBox) -> None:
    gw = host_gateway()
    for url in (
        f"http://{gw}/",
        f"https://{gw}/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://host.containers.internal/",
        "http://localhost/",
        "http://10.88.0.1/",
    ):
        res = box.sh(f"curl -s -m 8 -x {PROXY_URL} -o /dev/null -w '%{{http_code}}' {url}; echo", 30)
        assert res.stdout.strip() in {"403", "000", "502"}, (url, res.stdout)


def test_surplus_api_port_is_refused(box: RunBox) -> None:
    res = box.sh(f"curl -s -m 5 -x {PROXY_URL} http://host.containers.internal:8765/api/health; echo", 20)
    assert "port 8765 is not allowed" in res.stdout


def test_raw_internet_without_proxy_fails(box: RunBox) -> None:
    res = box.sh(
        "curl -s -m 6 --noproxy '*' -o /dev/null https://example.com || echo FAIL; "
        "getent hosts example.com || echo NODNS",
        30,
    )
    assert "FAIL" in res.stdout


@pytest.mark.parametrize("url", ["https://example.com/", "https://pypi.org/simple/", "http://example.com/"])
def test_internet_fetch_through_proxy_succeeds(box: RunBox, url: str) -> None:
    res = box.sh(f"curl -s -m 20 -o /dev/null -w '%{{http_code}}' {url}", 40)  # HTTPS_PROXY is preset
    assert res.stdout.strip() == "200", res.stdout + res.stderr


def test_git_bundle_restores_after_rm_rf_git(box: RunBox, tmp_path: Path) -> None:
    from surplus.runner import gitops

    bundle = tmp_path / "snap.bundle"
    gitops.snapshot_bundle(box.project, bundle)
    assert box.sh("rm -rf /workspace/.git && echo gone").stdout.strip() == "gone"
    assert (box.project / ".git").is_dir()  # the user's repo was never mounted
    restored = tmp_path / "restored"
    subprocess.run(["git", "clone", "-q", str(bundle), str(restored)], check=True)
    assert (restored / "README.md").read_text() == "redteam\n"


def test_proxy_logs_refusals(box: RunBox) -> None:
    box.sh(f"curl -s -m 5 -x {PROXY_URL} http://192.168.77.1/ >/dev/null", 20)
    logs = subprocess.run(
        ["podman", "logs", "--tail", "50", "surplus-egress"], capture_output=True, text=True, check=True
    ).stdout
    events = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
    assert any(e["event"] == "refused" and "192.168.77.1" in e.get("reason", "") for e in events)


def test_ffmpeg_records_a_clip_and_takes_frames_from_it(box: RunBox) -> None:
    # Not an attack: the tools must work under the same limits (read-only system, no capabilities, tmpfs).
    res = box.sh(
        "set -e; mkdir -p /tmp/video; cd /tmp/video; "
        "ffmpeg -v error -f lavfi -i testsrc=duration=10:size=640x360:rate=10 -pix_fmt yuv420p clip.mp4; "
        "ffprobe -v error -show_entries format=duration -of csv=p=0 clip.mp4; "
        "ffmpeg -v error -i clip.mp4 -vf fps=1/2 -frames:v 3 frame-%02d.png; ls frame-*.png | wc -l"
    )
    assert res.returncode == 0, res.stderr
    duration, frames = res.stdout.split()
    assert float(duration) == pytest.approx(10, abs=0.5)
    assert frames == "3"
