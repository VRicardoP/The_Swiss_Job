"""Vallas de publicación de `evaluate_profile` contra Postgres real.

Entre la lectura de candidatos (sin lock) y la escritura puede cambiar cualquier
pieza de la tupla evaluada: revisión del perfil, corpus o modelo canónico. Lo que
derivó se descarta ENTERO, sin escribir evaluaciones ni mover el feed. Vinieron de
la suite del cross-encoder (R-15), que era quien hacía larga esa ventana.
"""

import asyncio
import os

import pytest
import sqlalchemy as sa

from jobhunt_core import embeddings, matching
from jobhunt_core import profiles as core_profiles
from jobhunt_core.harvest.sink import RawListingSink
from jobhunt_core.tasks.embedding import _run_pending_impl
from jobhunt_core.tests.test_integration_dev_eval import (
    _cosine2_policy,
    _evaluate_shadow,
    _feed_actual,
)
from jobhunt_core.tests.test_integration_matching import (  # noqa: F401
    DirectionalBackend,
    _evaluate,
    _listing,
    _rows,
    _setup,
    db,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("CORE_ADMIN_DATABASE_URL"),
    reason="requiere BD (ejecutar vía core-migrate)",
)

TITULOS = ["python backend developer", "senior python engineer", "warehouse operative"]


def _interleave(monkeypatch, change):
    """Ejecuta `change` UNA vez tras leer los candidatos y antes de publicar, con
    la transacción de lectura todavía abierta."""
    original = matching.compute_policy_feed
    fired = []

    async def compute_then_change(*args, **kwargs):
        result = await original(*args, **kwargs)
        if not fired:
            fired.append(True)
            await change()
        return result

    monkeypatch.setattr(matching, "compute_policy_feed", compute_then_change)
    return fired


def _candidate(factory, created):
    """Política coseno nueva, ya canónica y aún sin una sola evaluación: si algo
    se escribe bajo ella, lo escribió la ejecución que se vigila."""
    polid = _cosine2_policy(factory, created)

    async def declare():
        async with factory() as s:
            await matching.declare_active_policies(s, [polid])
            await s.commit()

    asyncio.run(declare())
    return polid


def _evals(factory, polid):
    return _rows(
        factory,
        "SELECT count(*) AS n FROM match_evaluations WHERE scoring_policy_id = :sp",
        sp=polid,
    )[0].n


async def _edit_profile(factory, pid, **changes):
    async with factory() as s:
        # Si la evaluación retuviera el perfil, esto moriría esperando.
        await s.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
        cur = await core_profiles.current_revision(s, pid)
        await core_profiles.save_profile_revision(s, pid, dict(cur.content, **changes))
        await s.commit()


def test_editar_el_perfil_progresa_y_lo_rancio_no_se_publica(db, monkeypatch):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, mid, cosine_id, _ = _setup(factory, created, TITULOS)
    assert _evaluate(factory, pid, mid, cosine_id)["moved_current"] is True
    antes = _feed_actual(factory, pid)
    polid = _candidate(factory, created)
    fired = _interleave(
        monkeypatch, lambda: _edit_profile(factory, pid, target_roles=["QA Lead"])
    )

    assert _evaluate(factory, pid, mid, polid)["status"] == "descartado_por_deriva"
    assert fired
    assert _evals(factory, polid) == 0
    assert _feed_actual(factory, pid) == antes


def test_worker_lento_no_restaura_un_feed_mas_nuevo(db, monkeypatch):  # noqa: F811  (la fixture, no una redefinición)
    """Revisión 2026-09-04 P1: A lee sobre G1; el corpus avanza y B publica G2; A
    termina DESPUÉS. Sin revalidar corpus_generation, A borraba el puntero de la
    vacante nueva y restauraba el feed viejo."""
    factory, created = db
    pid, mid, cosine_id, _ = _setup(factory, created, TITULOS)
    assert _evaluate(factory, pid, mid, cosine_id)["moved_current"] is True
    b = {}

    async def advance_and_publish():
        async with factory() as s:
            await RawListingSink().handle(
                s,
                str(created["scopes"][0]),
                (_listing("j-race-g2", "python developer"),),
            )
            await s.commit()
        await _run_pending_impl(100, session_factory=factory)
        b.update(await matching.evaluate_profile(factory, pid, mid, cosine_id))

    _interleave(monkeypatch, advance_and_publish)
    embeddings.set_backend_factory(lambda name, version: DirectionalBackend())
    try:
        a = _evaluate(factory, pid, mid, cosine_id)
    finally:
        embeddings.set_backend_factory(None)

    assert b["moved_current"] is True and b["evaluated"] == len(TITULOS) + 1
    assert a["status"] == "descartado_por_deriva"
    assert len(_feed_actual(factory, pid)) == len(TITULOS) + 1


def test_modelo_desactivado_durante_la_evaluacion_no_publica(db, monkeypatch):  # noqa: F811  (la fixture, no una redefinición)
    factory, created = db
    pid, mid, cosine_id, _ = _setup(factory, created, TITULOS)
    assert _evaluate(factory, pid, mid, cosine_id)["moved_current"] is True
    antes = _feed_actual(factory, pid)
    polid = _candidate(factory, created)

    async def deactivate():
        async with factory() as s:
            await s.execute(
                sa.text("UPDATE embedding_models SET active = false WHERE id = :m"),
                {"m": mid},
            )
            await s.commit()

    _interleave(monkeypatch, deactivate)
    assert _evaluate(factory, pid, mid, polid)["status"] == "descartado_por_deriva"
    assert _evals(factory, polid) == 0
    assert _feed_actual(factory, pid) == antes


def test_activar_un_modelo_anterior_durante_la_evaluacion_descarta(db, monkeypatch):  # noqa: F811  (la fixture, no una redefinición)
    """Revisión 2026-09-04 1B: el modelo usado SIGUE activo, pero se activa uno
    anterior en el orden, ya embebido, y deja de ser el canónico. La valla compara
    el id EXACTO (canonical_model_id), no sólo que esté activo."""
    factory, created = db
    pid, mid, cosine_id, _ = _setup(factory, created, TITULOS)
    assert _evaluate(factory, pid, mid, cosine_id)["moved_current"] is True
    antes = _feed_actual(factory, pid)
    polid = _candidate(factory, created)

    async def register_earlier():
        async with factory() as s:
            m2 = await embeddings.register_model(
                s, "aa-modelo-anterior", "a" * 40, active=False
            )
            created["models"].append(m2)
            await s.commit()
            for sql in (
                "INSERT INTO offer_embeddings (text_hash, model_id, vector) "
                "SELECT text_hash, :m2, vector FROM offer_embeddings "
                "WHERE model_id = :m1",
                "INSERT INTO profile_embeddings "
                "(profile_id, profile_revision_id, model_id, vector) "
                "SELECT profile_id, profile_revision_id, :m2, vector "
                "FROM profile_embeddings WHERE model_id = :m1",
            ):
                await s.execute(sa.text(sql), {"m2": m2, "m1": mid})
            await s.commit()
            return m2

    m2 = asyncio.run(register_earlier())

    async def activate_earlier():
        async with factory() as s:
            await embeddings.declare_active_models(s, [m2, mid])
            await s.commit()

    # El alta de vectores ya movió la generación: la deriva vigilada es la del modelo.
    _interleave(monkeypatch, activate_earlier)
    assert _evaluate(factory, pid, mid, polid)["status"] == "descartado_por_deriva"
    assert _evals(factory, polid) == 0
    assert _feed_actual(factory, pid) == antes


def test_cambiar_solo_los_roles_es_otra_identidad_sin_reembeber(db):  # noqa: F811  (la fixture, no una redefinición)
    """`target_roles` crea otra revisión ⇒ evaluaciones nuevas, pero el texto
    embebido no cambia: el worker COPIA el vector. Volver al contenido original
    reactiva su revisión y no escribe nada."""
    factory, created = db
    pid, mid, cosine_id, _ = _setup(factory, created, TITULOS)
    n = len(TITULOS)
    assert _evaluate_shadow(factory, pid, mid, cosine_id)["new_evals"] == n

    class _Poison:
        def encode_batch(self, texts):
            raise AssertionError("forward pass con un cambio solo de roles")

    embeddings.set_backend_factory(lambda name, version: _Poison())
    try:
        for roles, new_evals in ((["Data Engineer"], n), ([], 0)):
            asyncio.run(_edit_profile(factory, pid, target_roles=roles))
            asyncio.run(_run_pending_impl(100, session_factory=factory))
            r = _evaluate_shadow(factory, pid, mid, cosine_id)
            assert (r["evaluated"], r["new_evals"]) == (n, new_evals), roles
    finally:
        embeddings.set_backend_factory(None)


def test_generacion_protegida_hasta_el_commit(db):  # noqa: F811  (la fixture, no una redefinición)
    """Revisión 2026-09-04 1A: A revalida en F3 (lee la generación FINAL) y
    se pausa ANTES de escribir; B intenta una mutación de elegibilidad
    (UPDATE de offer_embeddings ⇒ trigger sobre la fila única de
    corpus_generation). Con un SELECT ordinario B cometía G2 y A publicaba
    candidatos de G1 debajo; con FOR SHARE mantenido hasta el commit, B
    ESPERA (lock_timeout muerde) y solo procede tras la publicación de A."""
    import threading

    factory, created = db
    pid, mid, cosine_id, _ = _setup(factory, created, TITULOS[:2])

    dentro = threading.Event()
    barrera = threading.Event()

    async def hook():
        dentro.set()
        await asyncio.to_thread(barrera.wait, 60)

    matching.set_after_revalidation_hook(hook)
    resultado = {}

    def evaluar():
        async def run():
            return await matching.evaluate_profile(factory, pid, mid, cosine_id)

        resultado["r"] = asyncio.run(run())

    bloqueado = {}
    try:
        hilo = threading.Thread(target=evaluar)
        hilo.start()
        assert dentro.wait(timeout=60), "A no llegó a la revalidación"

        # B: mutación de elegibilidad con lock_timeout corto — DEBE esperar
        # a A (el trigger actualiza la fila que A tiene FOR SHARE).
        async def mutar():
            async with factory() as s:
                await s.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
                try:
                    # UPDATE válido que dispara el trigger de sentencia
                    await s.execute(
                        sa.text(
                            "UPDATE offer_embeddings SET vector = vector "
                            "WHERE model_id = :m"
                        ),
                        {"m": mid},
                    )
                    await s.commit()
                    return "cometio"
                except Exception as e:
                    await s.rollback()
                    orig = getattr(e, "orig", e)
                    return f"{type(e).__name__}:{type(orig).__name__}:{orig}"

        bloqueado["b"] = asyncio.run(mutar())
    finally:
        barrera.set()
        hilo.join(timeout=120)
        matching.set_after_revalidation_hook(None)

    # B fue BLOQUEADO por el LOCK (no por otro error) mientras A publicaba:
    # jamás corpus G2 + feed G1 sin señal pendiente.
    assert "LockNotAvailable" in bloqueado["b"], bloqueado
    assert resultado["r"]["status"] == "ok"
    assert resultado["r"]["moved_current"] is True
