"""El candado de `nas_backup_daily.sh` no sobrevive a su dueño (R-42).

Tras un corte de luz o un SIGKILL el `trap` no corre y el directorio
`backup-running` queda en disco: bloqueaba todas las copias siguientes.
"""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("nas_backup_daily.sh")
FAKE_DOCKER = """#!/bin/bash
case "$*" in
  *"inspect swissjob-core-api-r5"*) echo swissjob-core:point5-a1b2c3d ;;
  *pg_restore*) cat >/dev/null ;;
  *) echo '{"synthetic":true}' ;;
esac
"""


@pytest.fixture
def backup(tmp_path):
    """Script con las rutas del NAS cambiadas por un directorio temporal."""
    root = tmp_path / "private"
    ops = root / "e13-erasure"
    ops.mkdir(parents=True)
    root.chmod(0o700)
    ops.chmod(0o700)
    docker = tmp_path / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o700)
    script = tmp_path / "nas_backup_daily.sh"
    script.write_text(
        SCRIPT.read_text()
        .replace(
            "/share/CACHEDEV1_DATA/.qpkg/container-station/bin/docker", str(docker)
        )
        .replace("/share/CACHEDEV1_DATA/homes/Ricardo/jobhunt-backups", str(root))
        .replace('test "$(id -u)" = 1000', "true")
        .replace("\nsync\n", "\ntrue\n")
        .replace("sleep 5", "sleep 0")
    )
    return script, ops


def _run(script):
    return subprocess.run(["bash", str(script)], capture_output=True, text=True)


def _dead_pid() -> int:
    process = subprocess.Popen(["true"])
    process.wait()
    return process.pid


@pytest.mark.parametrize("owner", ["dead", "reused", "empty", "missing"])
def test_orphan_lock_is_discarded(backup, owner):
    script, ops = backup
    lock = ops / "backup-running"
    lock.mkdir()
    # `reused`: tras un reinicio el PID apuntado puede ser de otro proceso vivo.
    pid = {"dead": str(_dead_pid()), "reused": str(os.getpid()), "empty": ""}
    if owner in pid:
        (lock / "pid").write_text(pid[owner])
    result = _run(script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BACKUP_STALE_LOCK" in result.stdout
    assert (ops / "last-backup-success").is_file()
    assert not lock.exists()


def test_lock_of_a_running_backup_still_blocks(backup):
    script, ops = backup
    lock = ops / "backup-running"
    lock.mkdir()
    # Otra ejecución viva del mismo script: `bash <ruta del script>`.
    owner = subprocess.Popen(
        ["bash", "-c", "read -r _", str(script)], stdin=subprocess.PIPE
    )
    try:
        (lock / "pid").write_text(f"{owner.pid}\n")
        result = _run(script)
    finally:
        owner.communicate()
    assert result.returncode == 2
    assert "BACKUP_BLOCKED" in result.stdout
    assert (lock / "pid").read_text() == f"{owner.pid}\n"
