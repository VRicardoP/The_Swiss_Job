"""El trap EXIT de deploy_nas.sh debe ser bash válido.

El 09-12-2026 una comilla simple anidada dentro del trap (A-63) hizo que
`trap` rechazara su cuerpo como «invalid signal specification»: el despliegue
abortaba con salida 2 antes de enviar la imagen. `bash -n` no lo ve, porque el
cuerpo es una cadena que sólo se interpreta al ejecutar `trap`.
"""

import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).with_name("deploy_nas.sh")
TRAP_BLOCK = re.compile(r"^trap 'rc=\$\?.*?^fi' EXIT$", re.MULTILINE | re.DOTALL)


def _run_trap(promoted: bool) -> subprocess.CompletedProcess:
    block = TRAP_BLOCK.search(SCRIPT.read_text()).group(0)
    prelude = (
        'set -euo pipefail; TMP="$(mktemp -d)"; E=/e; COMPOSE=c.yml; '
        "SERVICIO=bff; SHA=abc; SERVICIOS=(backend worker); "
        + ("PROMOVIDO=1; " if promoted else "")
    )
    return subprocess.run(
        ["bash", "-c", f"{prelude}\n{block}\nexit 1"],
        capture_output=True,
        text=True,
    )


def test_trap_prints_the_rollback_after_promoting():
    result = _run_trap(promoted=True)
    assert result.returncode == 1
    assert "invalid signal" not in result.stderr
    assert 'ssh nas "cp /e/c.yml.before-bff-abc /e/c.yml"' in result.stderr


def test_trap_stays_quiet_before_promoting():
    result = _run_trap(promoted=False)
    assert result.returncode == 1
    assert result.stderr == ""
