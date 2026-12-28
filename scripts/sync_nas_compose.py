#!/usr/bin/env python3
"""Regenera una copia de `deploy/nas/` desde el compose VIVO, sin sus secretos (R-46).

La copia versionada es el patrón: donde ella dice `${VARIABLE}` se conserva la
variable y el valor vivo se descarta. Del compose vivo sólo pasa lo que ya está en
la copia, una etiqueta de imagen `point5-<sha>` o un valor inocuo por su forma
(booleano o número corto). Cualquier otra cosa aborta sin escribir y nombra SÓLO
la ruta de la clave, nunca el valor. El resultado pasa además por
`check_no_secrets.py`. Los comentarios del compose vivo no se copian.

yagni: un cambio legítimo de texto libre (un comando, una URL nueva) también
aborta y se escribe a mano en la copia; ampliar `_INOCUO` si llega a molestar.

Uso: sync_nas_compose.py COMPOSE_VIVO COPIA_VERSIONADA   (escribe, no commitea)
"""

from __future__ import annotations

import re
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import yaml

from check_no_secrets import revisar

# Sin lector en el código; siguen en el compose vivo hasta que el propietario
# autorice retirarlas. No vuelven a la copia, pero se avisa de que están.
SIN_LECTOR = (
    "CORE_FEEDBACK_ENABLED",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "POSTGRES_USER",
)
_SIN_LECTOR = re.compile(rf"(?m)^ +({'|'.join(SIN_LECTOR)}):.*\n")
_IMAGEN = re.compile(r"swissjob-[a-z]+:point5-[0-9a-f]{7,40}")
_INOCUO = re.compile(r"true|false|on|off|\d{1,10}[a-z]{0,2}", re.IGNORECASE)
_CLAVE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
_ESTRUCTURA = re.compile(r"[\s:,\[\]{}-]*")

Ruta = tuple[str, ...]


class SyncError(Exception):
    """Motivo del aborto; su texto no lleva nunca un valor del compose vivo."""


def _scalars(
    node: yaml.Node, path: Ruta = ()
) -> Iterator[tuple[Ruta, bool, yaml.Node]]:
    """Escalares en orden de aparición: `(ruta, es_clave, nodo)`."""
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            child = (*path, str(key.value))
            yield child, True, key
            yield from _scalars(value, child)
    elif isinstance(node, yaml.SequenceNode):
        for index, value in enumerate(node.value):
            yield from _scalars(value, (*path, str(index)))
    else:
        yield path, False, node


def _compose(text: str) -> yaml.Node:
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        # El mensaje de PyYAML cita la línea, que puede llevar un secreto.
        raise SyncError("YAML ilegible") from None
    if not isinstance(node, yaml.MappingNode):
        raise SyncError("no es un compose")
    return node


def _raw(text: str, node: yaml.Node) -> str:
    return text[node.start_mark.index : node.end_mark.index]


def _live_raw(text: str, node: yaml.Node) -> str:
    """Texto vivo del escalar, sólo si no arrastra nada más que su valor.

    La marca de PyYAML incluye el ancla o la etiqueta (`&x valor`) y el comentario
    de un bloque: copiarlos sin mirar los publicaría.
    """
    raw = _raw(text, node)
    if raw.strip("'\"") != node.value:
        raise SyncError("sintaxis no admitida en un valor (¿ancla o etiqueta?)")
    return raw


def _is_harmless(path: Ruta, value: str) -> bool:
    if path[-1] == "image":
        return _IMAGEN.fullmatch(value) is not None
    # Un índice de lista no: `- 123456` puede seguir a un `--requirepass`.
    return not path[-1].isdigit() and _INOCUO.fullmatch(value) is not None


def _gap(text: str) -> str:
    """Lo que hay entre dos escalares, sin comentarios: sólo puntuación YAML."""
    clean = re.sub(r"#[^\n]*", "", text)
    clean = re.sub(r"[ \t]+(?=\n)", "", clean)
    clean = re.sub(r"\n{2,}", "\n", clean)
    if not _ESTRUCTURA.fullmatch(clean):
        raise SyncError("sintaxis no admitida entre dos valores (¿ancla o etiqueta?)")
    return clean


def _leaves(text: str) -> dict[Ruta, tuple[str, str]]:
    return {
        path: (node.value, _raw(text, node))
        for path, is_key, node in _scalars(_compose(text))
        if not is_key
    }


def _emit(live: str, path: Ruta, is_key: bool, node: yaml.Node, known: dict) -> str:
    """Texto que va a la copia, o "" si el valor no se puede dar por bueno."""
    if is_key:
        if not _CLAVE.fullmatch(node.value):
            raise SyncError(f"clave con forma no admitida bajo {'.'.join(path[:-1])}")
        return _live_raw(live, node)
    value, raw = known.get(path, (None, ""))
    if "${" in raw or node.value == value:
        return raw
    return _live_raw(live, node) if _is_harmless(path, node.value) else ""


def redact(live: str, versioned: str) -> str:
    """Cuerpo del compose vivo con los valores sensibles de la copia versionada."""
    known = _leaves(versioned)
    pieces: list[str] = []
    unknown: list[str] = []
    cursor = 0
    for path, is_key, node in _scalars(_compose(live)):
        pieces.append(_gap(live[cursor : node.start_mark.index]))
        cursor = node.end_mark.index
        text = _emit(live, path, is_key, node, known)
        # Un escalar vacío (`clave:`) es "" legítimamente: no hay valor que ocultar.
        if not text and node.value:
            unknown.append(".".join(path))
        pieces.append(text)
    if unknown:
        raise SyncError(f"valores que la copia no conoce: {', '.join(unknown)}")
    return "".join(pieces).strip() + "\n"


def _header(versioned: str) -> str:
    return re.match(r"(?:#[^\n]*\n)*", versioned).group(0)


def _check(text: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        candidate = Path(tmp) / "compose.yml"
        candidate.write_text(text)
        findings = [h.removeprefix(f"{candidate}:") for h in revisar(candidate)]
    if findings:
        raise SyncError("check_no_secrets lo rechaza: " + "; ".join(findings))


def sync(live_path: Path, target: Path) -> bool:
    live, versioned = live_path.read_text(), target.read_text()
    leftovers = sorted(set(_SIN_LECTOR.findall(live)))
    if leftovers:
        print(f"el compose vivo conserva variables sin lector: {', '.join(leftovers)}")
    result = _header(versioned) + redact(_SIN_LECTOR.sub("", live), versioned)
    _check(result)
    if result == versioned:
        return False
    target.write_text(result)
    return True


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"uso: {argv[0]} COMPOSE_VIVO COPIA_VERSIONADA", file=sys.stderr)
        return 2
    try:
        changed = sync(Path(argv[1]), Path(argv[2]))
    except SyncError as error:
        print(f"ABORTA, {argv[2]} no se ha tocado: {error}", file=sys.stderr)
        return 1
    print(f"{argv[2]}: {'actualizado, falta commitearlo' if changed else 'al día'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
