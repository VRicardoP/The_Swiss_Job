"""Reproducciones externas del 2026-09-07; se ejecutan bajo jobhunt_core/tests.

Quedan DOS sondas independientes (la del materializador se fue con él, R-15),
separadas abajo por sus propios comentarios de sección. Cada una se pegó aquí con su bloque de imports, y de ahí venían doce
E402 y diez F811: `asyncio` se importaba tres veces y `db`/`_setup` dos. Los
imports están ahora unidos arriba, que es lo que pytest necesita y lo que hace
legible el fichero; las secciones siguen marcadas.
"""

import asyncio
import os

import sqlalchemy as sa

from jobhunt_core import matching
from jobhunt_core.tests.dev_tools import dev_eval
from jobhunt_core.tests.test_integration_dev_eval import _judgments_file
from jobhunt_core.tests.test_integration_matching import (
    _evaluate,
    _setup,
    db,  # noqa: F401  (fixture de pytest: se importa para que la resuelva por nombre)
)


def test_new_exclusions_empty_feed_must_remove_previous_results(db):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, mid, pol, vacs = _setup(
        factory, created, ["python developer", "python engineer"]
    )
    assert _evaluate(factory, pid, mid, pol)["evaluated"] == 2

    async def check():
        async with factory() as s:
            await s.execute(
                sa.text(
                    "INSERT INTO profile_exclusions (profile_id,kind,pattern) VALUES (:p,'title_contains','python')"
                ),
                {"p": pid},
            )
            await s.commit()
        result = await matching.evaluate_profile(factory, pid, mid, pol)
        assert result["evaluated"] == 0
        async with factory() as s:
            rows, _ = await matching.feed(s, pid)
        assert rows == [], f"Se siguen sirviendo {len(rows)} ofertas excluidas"

    asyncio.run(check())


# --- Sonda 2: el mismo sello no debe certificar dos restricciones ---


def test_same_seal_cannot_certify_two_different_exclusions(db):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, mid, _, vacs = _setup(
        factory, created, ["python developer", "python engineer"]
    )
    judgments = _judgments_file([f"P,{vid},2" for vid in vacs.values()])

    async def check():
        async with factory() as session:
            seal = await dev_eval.build_universe_manifest(
                session, {"P": pid}, model_id=str(mid), allow_unknown_release=True
            )
        reports = []
        for exclusions in ([], [next(iter(vacs.values()))]):
            try:
                async with factory() as session:
                    report = await dev_eval.evaluate_dev(
                        session,
                        "cosine:v1",
                        {"P": pid},
                        judgments,
                        model_id=str(mid),
                        universe=seal,
                        exclude_vacancy_ids=exclusions,
                        allow_unknown_release=True,
                    )
            except ValueError:
                if exclusions:
                    return
                raise
            reports.append(report["payload"]["profiles"]["P"])
        assert (
            not all(r["elegible"] for r in reports)
            or reports[0]["feed_n"] == reports[1]["feed_n"]
        ), (
            f"Mismo sello, ambos elegibles, tamaños {[r['feed_n'] for r in reports]}, nDCG {[r['ndcg10'] for r in reports]}"
        )

    try:
        asyncio.run(check())
    finally:
        os.unlink(judgments)
