"""Regresiones permanentes de invalidación y publicación."""

import asyncio

import sqlalchemy as sa

from jobhunt_core import matching
from jobhunt_core.tasks import matching as matching_tasks
from jobhunt_core.tests.test_integration_matching import db, _setup  # noqa: F401  (fixture/marca de pytest: se importa para que la resuelva por nombre)


async def _declare(factory, pid):
    # Mismo orden transaccional que PUT /profiles/{id}/exclusions.
    async with factory() as s:
        await s.execute(
            sa.text("SELECT id FROM profiles WHERE id=:p FOR UPDATE"), {"p": pid}
        )
        await matching.declare_profile_exclusions(
            s, pid, [{"kind": "title_contains", "pattern": "python"}]
        )
        await s.commit()


async def _pending(factory):
    async with factory() as s:
        return await matching_tasks._recovery_targets(s)


def test_exclusion_change_must_rearm_recovery(db):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, mid, pol, _ = _setup(factory, created, ["python developer", "python engineer"])

    async def check():
        await matching_tasks._evaluate_and_record(factory, pid)
        assert pid not in await _pending(factory)
        await _declare(factory, pid)
        async with factory() as s:
            rows, _ = await matching.feed(s, pid)
        assert len(rows) == 2
        assert pid in await _pending(factory), (
            "Dos ofertas excluidas siguen servidas SIN señal de recuperación"
        )

    asyncio.run(check())


def test_exclusion_change_during_preparation_must_fence_publication(db, monkeypatch):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, mid, pol, _ = _setup(factory, created, ["python developer", "python engineer"])
    original = matching.compute_policy_feed
    fired = False

    async def prepare_then_edit(*args, **kwargs):
        nonlocal fired
        result = await original(*args, **kwargs)
        if not fired:
            fired = True
            await _declare(factory, pid)
        return result

    monkeypatch.setattr(matching, "compute_policy_feed", prepare_then_edit)

    async def check():
        result = await matching.evaluate_profile(factory, pid, mid, pol)
        async with factory() as s:
            rows, _ = await matching.feed(s, pid)
        assert result["status"] == "descartado_por_deriva", (
            f"Publica snapshot anterior a exclusiones: {result}, feed_n={len(rows)}"
        )

    asyncio.run(check())
