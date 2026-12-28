"""Lo que el CI ejecuta queda fijado y el arranque de los workers se prueba (R-44)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/ci.yml").read_text()


def test_actions_are_pinned_by_commit():
    uses = re.findall(r"uses:\s*(\S+)", WORKFLOW)
    assert uses
    assert [u for u in uses if not re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u)] == []


def test_token_is_read_only():
    assert re.search(r"(?m)^permissions:\n  contents: read\n(?! )", WORKFLOW)


def test_backend_test_uses_the_production_postgres():
    dockerfile = (ROOT / "docker/postgres-core/Dockerfile").read_text()
    pinned = re.search(r"(?m)^FROM (\S+@sha256:\S+)$", dockerfile).group(1)
    assert re.findall(r"image: (pgvector/\S+)", WORKFLOW) == [pinned]


def test_docker_build_starts_the_workers_it_built():
    job = WORKFLOW[WORKFLOW.index("\n  docker-build:") :]
    assert "smoke_worker swissjob-core:dev jobhunt_core.celery_app" in job
    assert "smoke_worker ci-backend-prod celery_app" in job
