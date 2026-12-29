"""Tarea Celery de cosecha por scope (A-04) — cola core.harvest.

Se cablea AHORA que existe el sink real (RawListingSink): con un sink no-op el
estado del scope avanzaría sin persistir. Convención del repo: tareas con
`def` + asyncio.run(_impl()).
"""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import logging
import uuid
from typing import Any

import sqlalchemy as sa

from jobhunt_core.celery_app import celery_app
from jobhunt_core.database import task_session_factory
from jobhunt_core.harvest.outbound import harvest_client
from jobhunt_core.harvest.provider import ProviderConfigError
from jobhunt_core.harvest.providers import UnknownProviderError, get_provider
from jobhunt_core.harvest.runner import run_scope
from jobhunt_core.harvest.sink import RawListingSink
from jobhunt_core.harvest.types import ScopeRunResult

logger = logging.getLogger(__name__)

WEEKLY_CADENCE_HOURS = 168
HARVEST_CADENCES = (6, 12, 24, WEEKLY_CADENCE_HOURS)
SIX_HOUR_SOURCES = frozenset(
    {"jobgether", "himalayas", "jobicy", "jobscout24", "jobroom"}
)
TWELVE_HOUR_SOURCES = frozenset(
    {
        "arbeitnow",
        "ostjob",
        "financejobs",
        "irishjobs",
        "nav_arbeidsplassen",
        "publicjobs",
        "schuljobs",
        "weworkremotely",
    }
)
# Fuentes de cuota de pago: una pasada por semana (JSearch cobra por página).
WEEKLY_SOURCES = frozenset({"jsearch"})
# Lo que un intento puede tardar en empezar tras su despacho (cola y reintento).
# Sin restarlo, el backoff de N horas nunca vence en el despacho de N horas
# después y dura siempre una ventana de más (R-07).
BACKOFF_START_TOLERANCE_S = 15 * 60


@celery_app.task(name="jobhunt.harvest.run_scope", bind=True, max_retries=1)
def run_scope_task(
    self,
    scope_id: str,
    run_key: str | None = None,
    jsearch_query: str | None = None,
) -> dict[str, Any]:
    provider_override = None
    if jsearch_query is not None:
        from jobhunt_core.harvest.providers.native_jsearch import (
            DEFAULT_COUNTRY,
            DEFAULT_DATE_POSTED,
            DEFAULT_NUM_PAGES,
            DEFAULT_PAGE,
            JSearchProvider,
            SearchParams,
        )

        provider_override = JSearchProvider(
            SearchParams(
                query=jsearch_query,
                country=DEFAULT_COUNTRY,
                date_posted=DEFAULT_DATE_POSTED,
                page=DEFAULT_PAGE,
                num_pages=DEFAULT_NUM_PAGES,
            )
        )
    try:
        impl_kwargs = {}
        if run_key is not None:
            impl_kwargs["run_key"] = run_key
        if provider_override is not None:
            impl_kwargs["provider_override"] = provider_override
        result = asyncio.run(_run_scope_impl(scope_id, **impl_kwargs))
    except (UnknownProviderError, ProviderConfigError) as exc:
        # Config PERMANENTE (provider desconocido / params inválidos, rev. 2ª
        # #3): excepciones CONCRETAS — un KeyError interno cualquiera no debe
        # clasificarse como configuración. Falla explícito SIN retry.
        logger.error(
            "harvest.run_scope %s: config inválida: %s — sin retry", scope_id, exc
        )
        raise
    except Exception as exc:
        # Transitorios (HTTP, BD): AQUÍ sí retry.
        logger.error("harvest.run_scope %s falló: %s", scope_id, exc)
        raise self.retry(exc=exc, countdown=120)
    if result.status == "error" and result.blocked_with is None:
        # 'stale'/'skipped'/'partial'/'not_found' NO se reintentan (no son
        # fallos de fuente). Un BLOQUEO del portal tampoco (R-06): insistir a
        # los 120 s es lo que nos pide que no hagamos, y contaría doble en el
        # kill-switch. Espera a la ventana siguiente.
        raise self.retry(exc=RuntimeError(result.error or "run error"), countdown=120)
    return {
        "scope_id": result.scope_id,
        "status": result.status,
        "listings": result.listings,
        "pages": result.pages,
        # Sin esto, un 'partial' por fallo a mitad de barrido era indistinguible en el
        # resultado Celery de un 'partial' por tope de páginas (auditoría G10 P3-3).
        "error": result.error,
        "blocked_with": result.blocked_with,
    }


@celery_app.task(name="jobhunt.harvest.check_health")
def check_harvest_health_task() -> dict:
    """Vigilancia de la salud de la cosecha (G9 P2-C, jobhunt_core/harvest/health.py).

    Observabilidad LIGERA y de solo lectura: va en el beat y se rutea a core.default
    —jamás detrás de un lote de cosecha en core.harvest—, igual que la vigilancia del
    slot de la sombra. Sin retry: si falla, el siguiente tick vuelve a medir."""
    return asyncio.run(_check_harvest_health_impl())


async def _check_harvest_health_impl() -> dict:
    from jobhunt_core.harvest.health import check_harvest_health

    async with task_session_factory() as session_factory:
        async with session_factory() as session:
            return await check_harvest_health(session)


@celery_app.task(name="jobhunt.harvest.run_all", bind=True, max_retries=1)
def run_all_task(self, run_key: str) -> dict[str, Any]:
    """Orquestador del RUN de cosecha (A-11): idempotente por run_key — el
    reintento reutiliza el mismo harvest_run (id determinista) y SALTA los
    scopes ya terminados con éxito; solo re-ejecuta errores/colgados."""
    try:
        return asyncio.run(_run_all_impl(run_key))
    except Exception as exc:
        logger.error("harvest.run_all %s falló: %s", run_key, exc)
        raise self.retry(exc=exc, countdown=120)


async def _run_all_impl(run_key: str) -> dict[str, Any]:
    from jobhunt_core import runs

    results: dict[str, str] = {}
    # Los MOTIVOS van en una clave PARALELA (auditoría G11 P3-1): `scopes` lo leen tests
    # y operadores como un mapa scope→estado, y cambiarle la forma rompería a todos. Sin
    # esto, un 'partial' por sobre roto a mitad de barrido era indistinguible en el
    # resultado Celery de un 'partial' por tope de páginas —dos cosas con urgencias
    # opuestas— y un fallo de CONFIGURACIÓN (permanente) se archivaba como 'error' a
    # secas. `54c5322` lo arregló en la tarea individual y esta se quedó atrás.
    errores: dict[str, str] = {}
    executed = skipped = 0
    async with task_session_factory() as session_factory:
        async with session_factory() as session:
            run_id = await runs.start_run(session, run_key)
            scope_ids = (
                (
                    await session.execute(
                        sa.text(
                            "SELECT id FROM harvest_scopes WHERE enabled ORDER BY id"
                        )
                    )
                )
                .scalars()
                .all()
            )
            await session.commit()
        for scope_id in scope_ids:
            async with session_factory() as session:
                token = await runs.claim_scope_run(session, run_id, scope_id)
                await session.commit()
            if token is None:
                # Ya hecho en este run — o en marcha por OTRO worker (claim
                # atómico con lease): en ambos casos NO se duplica.
                skipped += 1
                results[str(scope_id)] = "skipped"
                continue
            try:
                # El token del claim FENCE también el fetch/persistencia: un worker desahuciado no
                # muta source_scope_state del vigente (P1 rev. externa integral ronda 2). El
                # heartbeat mantiene VIVO ese claim mientras dura el fetch: sin él, una fuente lenta
                # (>SCOPE_LEASE_S) hacía que otro run_all re-armara el scope y golpeara la fuente
                # externa por duplicado (residual conocido, bloqueante en Fase D).
                async with runs.scope_heartbeat(
                    session_factory, run_id, scope_id, token
                ):
                    result = await _run_scope_impl(str(scope_id), token)
                status = result.status
                motivo = result.error
            except Exception as exc:  # el run sigue con el resto de scopes
                logger.warning("run %s: scope %s falló: %s", run_key, scope_id, exc)
                status = "error"
                motivo = _describe_scope_failure(exc)
            if motivo:
                errores[str(scope_id)] = motivo[:200]
            executed += 1
            async with session_factory() as session:
                # Fencing: si el lease venció y OTRO worker re-armó el scope, finish devuelve
                # False (no sobrescribe el estado ajeno) — se registra pero no cuenta como cierre.
                closed = await runs.finish_scope_run(
                    session, run_id, scope_id, status, token
                )
                await session.commit()
            results[str(scope_id)] = status if closed else "superseded"
        async with session_factory() as session:
            overall = await runs.finish_run(session, run_id)
            await session.commit()
    return {
        "run_id": str(run_id),
        "status": overall,
        "executed": executed,
        "skipped": skipped,
        "scopes": results,
        "errores": errores,
    }


def _describe_scope_failure(exc: Exception) -> str:
    """El motivo de un scope caído, distinguiendo lo PERMANENTE de lo transitorio.

    Un provider desconocido o unos `params` inválidos no se arreglan reintentando: quien
    lea el resultado del run tiene que saber que hay que tocar la configuración, no
    esperar. La tarea individual ya hace esta distinción (sin retry); la orquestada la
    perdía por el camino."""
    if isinstance(exc, (UnknownProviderError, ProviderConfigError)):
        return f"config inválida (permanente, no se reintenta): {exc}"
    return str(exc)


def source_cadence_hours(source_name: str) -> int:
    """Cadencia automática de una fuente; las nuevas empiezan a 24 h."""
    normalized = source_name.casefold()
    if normalized in WEEKLY_SOURCES:
        return WEEKLY_CADENCE_HOURS
    if normalized in SIX_HOUR_SOURCES:
        return 6
    if normalized in TWELVE_HOUR_SOURCES:
        return 12
    return 24


def failure_backoff_hours(consecutive_failures: int) -> int:
    """Descanso progresivo de un scope averiado; cero mantiene su cadencia."""
    if consecutive_failures < 2:
        return 0
    if consecutive_failures == 2:
        return 12
    if consecutive_failures == 3:
        return 24
    return 48


def backoff_elapsed(
    consecutive_failures: int, seconds_since_attempt: float | None
) -> bool:
    delay = failure_backoff_hours(consecutive_failures)
    return (
        delay == 0
        or seconds_since_attempt is None
        or seconds_since_attempt >= delay * 3600 - BACKOFF_START_TOLERANCE_S
    )


def current_window(cadence_hours: int) -> str:
    """Etiqueta del slot en curso, en la zona que decide el disparo.

    H8/T11: se truncaba en UTC, pero el beat dispara en Europe/Zurich (crontab
    local). Con el desfase estacional la etiqueta no correspondía al disparo,
    y en el cambio de hora dos disparos distintos podían caer en la misma
    ventana —o saltarse una—. Se ancla a la MISMA zona que el crontab.

    La cadencia forma parte de la clave para que reclasificar una fuente no
    colisione con una ventana anterior.
    """
    if cadence_hours not in HARVEST_CADENCES:
        raise ValueError(f"cadencia de cosecha no válida: {cadence_hours}")
    zurich = datetime.now(ZoneInfo("Europe/Zurich"))
    if cadence_hours == WEEKLY_CADENCE_HOURS:
        # El slot semanal empieza el lunes a las 00:00 de Zurich.
        monday = zurich - timedelta(days=zurich.weekday())
        return monday.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    return zurich.replace(
        hour=(zurich.hour // cadence_hours) * cadence_hours,
        minute=0,
        second=0,
        microsecond=0,
    ).isoformat()


@celery_app.task(name="jobhunt.harvest.dispatch_native", bind=True, max_retries=2)
def dispatch_native_task(
    self, cadence_hours: int, window: str | None = None
) -> dict[str, Any]:
    """Dispatch bounded work for the requested source cadence.

    The dispatcher performs no external fetch. A broker failure can re-send
    earlier scopes: stable per-window/per-scope run keys absorb completed work.
    Retries retain the ORIGINAL window even across its boundary. Scope enabled
    is rechecked by the worker; deploying this task does not enable any source.
    """
    if window is None:
        window = current_window(cadence_hours)
    try:
        scope_ids = asyncio.run(_enabled_native_scope_ids(cadence_hours))
        for scope_id in scope_ids:
            run_scope_task.apply_async(
                kwargs={
                    "scope_id": scope_id,
                    "run_key": f"native:{cadence_hours}h:{window}:{scope_id}",
                },
                # A-41: caduca con SU cadencia. Con 6 h fijas, un scope de 12 o
                # 24 h no atendido a tiempo se descartaba en silencio hasta la
                # ventana siguiente.
                expires=cadence_hours * 3600,
            )
    except Exception as exc:
        raise self.retry(
            exc=exc,
            countdown=120,
            kwargs={"cadence_hours": cadence_hours, "window": window},
        )
    return {
        "cadence_hours": cadence_hours,
        "window": window,
        "dispatched": len(scope_ids),
    }


async def _enabled_native_scope_ids(cadence_hours: int) -> list[str]:
    if cadence_hours not in HARVEST_CADENCES:
        raise ValueError(f"cadencia de cosecha no válida: {cadence_hours}")
    async with task_session_factory() as factory:
        async with factory() as session:
            # Do not silently filter unregistered sources: they must produce
            # their explicit configuration error, visible to health monitoring.
            return [
                str(row.id)
                for row in (
                    await session.execute(
                        sa.text(
                            "SELECT hs.id, s.name, "
                            "COALESCE(sss.consecutive_failures, 0) "
                            "  AS consecutive_failures, "
                            "EXTRACT(EPOCH FROM (clock_timestamp() - "
                            "  latest.last_attempt_at)) AS seconds_since_attempt "
                            "FROM harvest_scopes hs "
                            "JOIN sources s ON s.id = hs.source_id "
                            "LEFT JOIN source_scope_state sss "
                            "  ON sss.scope_id = hs.id "
                            "LEFT JOIN ("
                            "  SELECT scope_id, MAX(started_at) AS last_attempt_at "
                            "  FROM source_harvest_runs GROUP BY scope_id"
                            ") latest ON latest.scope_id = hs.id "
                            "WHERE hs.enabled ORDER BY hs.id"
                        )
                    )
                ).all()
                if source_cadence_hours(row.name) == cadence_hours
                and backoff_elapsed(row.consecutive_failures, row.seconds_since_attempt)
            ]


async def _run_scope_impl(
    scope_id: str, claim_token=None, *, run_key=None, provider_override=None
) -> ScopeRunResult:
    from jobhunt_core import runs

    # Engine DESECHABLE por invocación (rev. 2ª #1): cada asyncio.run crea un
    # loop nuevo — el engine global quedaría ligado al primero y la segunda
    # tarea del proceso worker moriría ('Future attached to a different loop').
    async with task_session_factory() as session_factory:
        async with session_factory() as session:
            scope = (
                await session.execute(
                    sa.text(
                        "SELECT s.name,hs.enabled FROM harvest_scopes hs "
                        "JOIN sources s ON s.id = hs.source_id WHERE hs.id = :sid"
                    ),
                    {"sid": scope_id},
                )
            ).one_or_none()
        if scope is None:
            # Scope eliminado tras encolar la tarea: caso NORMAL y permanente
            # (rev. A-04 #5) — no es error de fuente y no debe consumir retry.
            return ScopeRunResult(
                scope_id=scope_id,
                status="not_found",
                detail={"reason": "scope inexistente"},
            )
        if not scope.enabled:
            return ScopeRunResult(scope_id=scope_id, status="skipped")
        if provider_override is not None and provider_override.name != scope.name:
            raise ProviderConfigError(
                f"provider override {provider_override.name!r} != source {scope.name!r}"
            )
        provider = provider_override or get_provider(scope.name)
        # run_all supplies and renews its token. Standalone/manual tasks need
        # the SAME scope-wide exclusion, not a second locking mechanism.
        owned_run = None
        if claim_token is None:
            async with session_factory() as session:
                owned_run = await runs.start_run(
                    session,
                    f"scope:{scope_id}:{run_key}"
                    if run_key is not None
                    else f"manual:{scope_id}:{uuid.uuid4()}",
                )
                await session.commit()
                claim_token = await runs.claim_scope_run(session, owned_run, scope_id)
                await session.commit()
                if claim_token is None:
                    await runs.finish_run(session, owned_run)
                    await session.commit()
                    return ScopeRunResult(
                        scope_id=scope_id,
                        status="skipped",
                        detail={"reason": "scope already claimed or removed"},
                    )
        heartbeat = (
            runs.scope_heartbeat(session_factory, owned_run, scope_id, claim_token)
            if owned_run is not None
            else nullcontext()
        )
        try:
            async with heartbeat:
                async with harvest_client() as http:
                    result = await run_scope(
                        scope_id,
                        provider,
                        RawListingSink(),
                        http,
                        session_factory=session_factory,
                        claim_token=claim_token,
                    )
        except Exception:
            if owned_run is not None:
                try:
                    async with session_factory() as session:
                        await runs.finish_scope_run(
                            session, owned_run, scope_id, "error", claim_token
                        )
                        await runs.finish_run(session, owned_run)
                        await session.commit()
                except Exception:
                    # Preserve the fetch/config error; an unavailable database
                    # leaves an expiring claim, never an unguarded retry.
                    logger.exception("could not close standalone harvest run")
            raise
        if owned_run is not None:
            async with session_factory() as session:
                closed = await runs.finish_scope_run(
                    session, owned_run, scope_id, result.status, claim_token
                )
                await runs.finish_run(session, owned_run)
                await session.commit()
            if not closed and result.status != "not_found":
                result.status = "stale"
        return result


@celery_app.task(name="jobhunt.credentials.check_health")
def check_credential_health_task() -> dict:
    """Solapes de rotación sin cerrar (T9, jobhunt_core/credentials.py).

    Va junto a la salud de la cosecha por ser la misma clase de vigilancia
    —lectura barata en el beat, sin retry, el siguiente tick vuelve a medir—
    pero es una tarea aparte: una credencial olvidada no es un scope rancio, y
    un informe que mezclara las dos cosas no se leería.
    """
    return asyncio.run(_check_credential_health_impl())


async def _check_credential_health_impl() -> dict:
    from jobhunt_core import credentials

    async with task_session_factory() as factory:
        async with factory() as session:
            alertas = await credentials.active_credential_alerts(session)
    for alerta in alertas:
        logger.error("credential_health: %s", alerta["msg"])
    return {"alertas": alertas}
