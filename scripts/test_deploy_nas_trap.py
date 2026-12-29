"""El trap EXIT de deploy_nas.sh y la vuelta atrás que anuncia.

El 09-12-2026 una comilla simple anidada dentro del trap (A-63) hizo que
`trap` rechazara su cuerpo como «invalid signal specification»: el despliegue
abortaba con salida 2 antes de enviar la imagen. `bash -n` no lo ve, porque el
cuerpo es una cadena que sólo se interpreta al ejecutar `trap`.
"""

import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("deploy_nas.sh")
TRAP_BLOCK = re.compile(r"^trap 'rc=\$\?.*?^fi' EXIT$", re.MULTILINE | re.DOTALL)
ROLLBACK = re.compile(r"^vuelta_atras\(\) \{.*?^\}$", re.MULTILINE | re.DOTALL)
RESTORE = 'ssh nas "cp /e/c.yml.before-bff-abc /e/c.yml"'


def _run_trap(state: str, before="r1", after="r1") -> subprocess.CompletedProcess:
    text = SCRIPT.read_text()
    prelude = (
        'set -euo pipefail; TMP="$(mktemp -d)"; E=/e; COMPOSE=c.yml; '
        "SERVICIO=bff; SHA=abc; SERVICIOS=(backend worker); "
        f"CABEZA_ANTES='{before}'; CABEZA_NUEVA='{after}'; {state}"
    )
    parts = [prelude, ROLLBACK.search(text).group(0), TRAP_BLOCK.search(text).group(0)]
    return subprocess.run(
        ["bash", "-c", "\n".join([*parts, "exit 1"])], capture_output=True, text=True
    )


def test_trap_prints_the_rollback_after_promoting():
    result = _run_trap("PROMOVIDO=1")
    assert result.returncode == 1
    assert "invalid signal" not in result.stderr
    assert RESTORE in result.stderr


def test_trap_stays_quiet_before_promoting():
    result = _run_trap("")
    assert result.returncode == 1
    assert result.stderr == ""


# R-45: la imagen anterior contra una base ya migrada queda en `not_ready` (H16)
# o ni arranca, así que restaurar el compose no es una vuelta atrás.
@pytest.mark.parametrize("state", ["PROMOVIDO=1", "MIGRADO=1"])
@pytest.mark.parametrize("before, after", [("r1", "r2"), ("", "r2"), ("", "")])
def test_with_a_migration_only_forward(state, before, after):
    result = _run_trap(state, before, after)
    assert result.returncode == 1
    assert RESTORE not in result.stderr
    assert "sólo se avanza" in result.stderr
    assert f"{before or 'desconocida'} -> {after or 'desconocida'}" in result.stderr
    assert "destruye" in result.stderr


def test_heads_are_read_before_migrating():
    text = SCRIPT.read_text()
    assert text.index('CABEZA_ANTES="$(ssh') < text.index("-m jobhunt_core.migrate")
