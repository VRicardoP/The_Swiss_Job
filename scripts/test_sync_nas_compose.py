"""La copia de `deploy/nas/` se regenera sin que un secreto llegue al repo (R-46)."""

import re
from pathlib import Path

import pytest

pytest.importorskip("yaml")

from sync_nas_compose import main  # noqa: E402  (tras el importorskip)

ROOT = Path(__file__).resolve().parents[1]
COPIES = ("core.configured.yml", "swissjob.configured.yml")
SECRET = "Zx9Kq2" + "Lm8Pw4Rt6Yv1Bn3"
VERSIONED = """# Cabecera de la copia.
services:
  api:
    image: swissjob-core:point5-aaaaaaa
    environment:
      CORE_FLAG: 'false'
      GROQ_API_KEY: ${GROQ_API_KEY}
      URL_PUBLICA: ${URL_PUBLICA:-http://x}
    command:
    - redis-server
    - --requirepass
    - ${REDIS_PASSWORD}
"""
LIVE = f"""# comentario vivo con {SECRET}
services:
  api:
    image: swissjob-core:point5-bbbbbbb  # antes {SECRET}

    environment:
      CORE_FLAG: 'true'
      CORE_NUEVA: 'on'
      CORE_FEEDBACK_ENABLED: 'true'
      GROQ_API_KEY: {SECRET}
      URL_PUBLICA: http://{SECRET}.example
    command:
    - redis-server
    - --requirepass
    - {SECRET}
"""


def _sync(tmp_path, live, versioned=VERSIONED):
    source, target = tmp_path / "live.yml", tmp_path / "copy.yml"
    source.write_text(live)
    target.write_text(versioned)
    return main(["sync", str(source), str(target)]), target.read_text()


def test_live_changes_arrive_and_secrets_do_not(tmp_path, capsys):
    code, text = _sync(tmp_path, LIVE)
    assert code == 0
    assert text == VERSIONED.replace("aaaaaaa", "bbbbbbb").replace(
        "CORE_FLAG: 'false'\n", "CORE_FLAG: 'true'\n      CORE_NUEVA: 'on'\n"
    )
    out = "".join(capsys.readouterr())
    assert "CORE_FEEDBACK_ENABLED" in out
    assert SECRET not in out


@pytest.mark.parametrize(
    "old, new, reported",
    [
        # Clave nueva con nombre sensible, y con uno que no lo parece.
        ("CORE_NUEVA: 'on'", f"NUEVO_TOKEN: {SECRET}", "environment.NUEVO_TOKEN"),
        ("CORE_NUEVA: 'on'", f"CORE_NUEVA: {SECRET}", "environment.CORE_NUEVA"),
        ("CORE_NUEVA: 'on'", "CORE_NUEVA: hunter", "environment.CORE_NUEVA"),
        # Forma inocua pero nombre sensible: lo para check_no_secrets.
        ("CORE_NUEVA: 'on'", "NUEVO_PASSWORD: '123456'", "NUEVO_PASSWORD"),
        # La lista cambia de tamaño y la variable deja de casar por posición.
        ("    - redis-server\n", "", "command.1"),
        ("- redis-server\n", "- redis-server\n    - '123456'\n", "command.1"),
        ("point5-bbbbbbb", SECRET, "image"),
        ("CORE_NUEVA: 'on'", f"CORE_NUEVA: &{SECRET} 'on'", "sintaxis"),
        ("CORE_NUEVA: 'on'", f"CORE_NUEVA: | # {SECRET}\n        on", "CORE_NUEVA"),
        ("    environment:", f"    environment: &{SECRET}", "sintaxis"),
        ("CORE_NUEVA: 'on'", f"CORE_NUEVA: '{SECRET}", "YAML ilegible"),
    ],
)
def test_unknown_values_abort_naming_only_the_key(tmp_path, capsys, old, new, reported):
    assert old in LIVE
    code, text = _sync(tmp_path, LIVE.replace(old, new))
    assert code == 1
    assert text == VERSIONED
    out = "".join(capsys.readouterr())
    assert reported in out
    assert SECRET not in out and "hunter" not in out and "123456" not in out


@pytest.mark.parametrize("name", COPIES)
def test_committed_copies_are_a_fixed_point(tmp_path, name):
    """Con cada `${VARIABLE}` resuelta, la copia vuelve a sí misma byte a byte."""
    versioned = (ROOT / "deploy/nas" / name).read_text()
    live = re.sub(r"\$\{[^}]+\}", SECRET, versioned)
    assert SECRET in live
    assert _sync(tmp_path, live, versioned) == (0, versioned)


def test_deploy_syncs_last_and_does_not_fail_because_of_it():
    script = (ROOT / "scripts/deploy_nas.sh").read_text()
    call = 'if ! python3 scripts/sync_nas_compose.py "$TMP/compose.yml" "deploy/nas/$COMPOSE"'
    assert script.index(call) > script.index('echo "== listo')
