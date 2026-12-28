"""Runner de ingesta por scope (A-03) — disciplina ADR-05 + concurrencia.

Orden inviolable: fetch → sink (persistencia, A-04) → COMMIT DEL CURSOR AL
FINAL, en la MISMA transacción que la persistencia. Además (revisión externa):
- La transacción de persistencia BLOQUEA la fila del scope (`FOR UPDATE` sobre
  harvest_scopes, fila permanente) y RE-LEE el cursor: si otro run del mismo
  scope avanzó entre el fetch y el commit, este run aborta como `stale` sin
  pisar nada (lost-update imposible).
- El cursor guarda un FINGERPRINT de los parámetros semánticos del scope: si
  cambian (p.ej. la keyword), el cursor se reinicia — un watermark heredado
  enterraría ofertas que el filtro nuevo sí quiere.
- Si el sink falla: rollback conjunto, el cursor NO avanza y se registra el
  fallo (consecutive_failures) sin enmascarar jamás el error original.
- Un barrido que el provider corta por forma inválida a MITAD (FetchResult.error)
  se persiste como `partial` —lo cosechado antes del fallo es válido— pero
  INCREMENTA consecutive_failures en la misma transacción: preservarlo sin contar
  el fallo dejaría la avería sin ningún rastro en el estado (auditoría G9 P2-C).
- Y si ese corte fue un BLOQUEO del portal (FetchResult.blocked_with: 403/429/503),
  cuenta además como bloqueo y puede disparar el kill-switch, igual que si la
  excepción hubiera llegado hasta aquí (DT-148 A2).
- Un barrido que el provider declara EXHAUSTIVO (recorrió el listado entero,
  `FetchResult.exhaustive`) deja además su sello en `exhaustive_sweep_at`: es la
  prueba que `archive.close_disappeared` necesita para cerrar lo que el portal
  ya no publica (D7).
"""

import json
import logging

import httpx
import sqlalchemy as sa

from jobhunt_core.config import settings
from jobhunt_core.database import SessionLocal
from jobhunt_core.harvest.admission import (
    ADMISSION_CURSOR_KEY,
    admission_window,
    admit_listings,
    filter_listings,
)
from jobhunt_core.harvest.admission import title_filter_enabled
from jobhunt_core.harvest.provider import (
    ADMISSION_WINDOW_PARAM,
    LEGACY_TITLE_FILTER_PARAM,
    BaseProvider,
    ListingSink,
    ProviderConfigError,
    URL_CONFLICTS_KEY,
    blocking_status,
)
from jobhunt_core.harvest.types import ScopeRunResult

logger = logging.getLogger(__name__)

# Clave interna (no del provider) con el fingerprint semántico dentro del cursor.
FINGERPRINT_KEY = "_params_fp"

# D7: barridos EXHAUSTIVOS seguidos sin ver una oferta antes de darla por
# retirada del portal. Uno no basta: una paginación por offset que se mueve
# mientras se recorre (arbeitnow) omite filas de forma TEMPORAL, y el
# siguiente barrido las vuelve a ver. Tres cubren dos omisiones seguidas y,
# a la cadencia de 6 h, cierran en ~18 h lo que el portal retiró, frente a
# los 120 días del barrido de rancias. Se guardan sólo los N últimos sellos.
EXHAUSTIVE_SWEEPS = 3


async def _still_claim_owner(session, scope_id: str, token) -> bool:
    """True si el scope sigue reclamado por ESTE `token` y en 'running'. Un worker cuyo lease venció
    y fue RE-ARMADO por otro (claim_token sobrescrito en claim_scope_run) ya NO es dueño: no debe
    mutar `source_scope_state` (cursor / consecutive_failures) porque pisaría el estado del worker
    VIGENTE (P1 rev. externa integral ronda 2). El llamador ya bloquea harvest_scopes, igual que
    claim_scope_run: ningún re-arm puede pasar hasta el commit. No bloquear aquí la fila del claim:
    el heartbeat la renueva en otra sesión durante la persistencia. `token` None (llamada
    directa/legacy) preserva el comportamiento previo (sin fencing)."""
    if token is None:
        return True
    row = (
        await session.execute(
            sa.text(
                "SELECT 1 FROM source_harvest_runs WHERE scope_id = :sid "
                "AND claim_token = :tok AND status = 'running'"
            ),
            {"sid": scope_id, "tok": token},
        )
    ).first()
    return row is not None


async def run_scope(
    scope_id: str,
    provider: BaseProvider,
    sink: ListingSink,
    http: httpx.AsyncClient,
    session_factory=SessionLocal,
    claim_token=None,
) -> ScopeRunResult:
    async with session_factory() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT hs.params, hs.enabled, s.name AS source_name, sss.cursor, "
                    "  sss.last_complete_at "
                    "FROM harvest_scopes hs "
                    "JOIN sources s ON s.id = hs.source_id "
                    "LEFT JOIN source_scope_state sss ON sss.scope_id = hs.id "
                    "WHERE hs.id = :sid"
                ),
                {"sid": scope_id},
            )
        ).one_or_none()
        if row is None:
            # Scope eliminado tras encolar: caso NORMAL permanente (rev. 2ª
            # #3) — no es fallo de fuente y la tarea no debe reintentar.
            return ScopeRunResult(
                scope_id=scope_id,
                status="not_found",
                detail={"reason": "scope inexistente"},
            )
        if not row.enabled:
            return ScopeRunResult(scope_id=scope_id, status="skipped")
        if row.source_name != provider.name:
            return ScopeRunResult(
                scope_id=scope_id,
                status="error",
                error=f"provider {provider.name!r} != source {row.source_name!r}",
            )

        params = row.params or {}
        snapshot = row.cursor  # tal cual en BD: base del check de concurrencia
        # (cursor, last_complete_at) = ESTADO pre-fetch para la autoritatividad del run sin token.
        # Clave: `last_complete_at` recibe un now() FRESCO (≠ el previo) en CADA cosecha COMPLETA,
        # que es EXACTAMENTE cuando run_all resetea consecutive_failures=0 → "failures reseteado"
        # ⟺ "last_complete_at cambió". El VALOR del cursor NO basta: un feed estacionario re-escribe
        # el MISMO valor (P2 rev. externa integral ronda 3). Un reloj hacia atrás solo da falsos
        # NEGATIVOS (dirección segura), jamás un clobber.
        state_snapshot = (row.cursor, row.last_complete_at)
        fingerprint = provider.params_fingerprint(params)
        provider_cursor = _provider_cursor(snapshot, fingerprint, scope_id)
        await session.rollback()  # cierra la tx de lectura: el fetch va fuera de tx

        window = admission_window(provider.name, params)
        filter_titles = title_filter_enabled(provider.name, params)
        fetch_params = {
            k: v
            for k, v in params.items()
            if k not in (ADMISSION_WINDOW_PARAM, LEGACY_TITLE_FILTER_PARAM)
        }
        try:
            result = await provider.fetch_new(fetch_params, provider_cursor, http)
        except ProviderConfigError:
            # Config PERMANENTE inválida (rev. 2ª #3): NO es fallo de la
            # fuente (sin backoff) — sube a la tarea, que falla sin retry.
            raise
        except Exception as exc:
            blocked_with = blocking_status(exc)
            await _record_failure_safe(
                session,
                scope_id,
                claim_token,
                state_snapshot=state_snapshot,
                blocked_with=blocked_with,
            )
            logger.warning("scope %s: fetch falló: %s", scope_id, exc)
            return ScopeRunResult(
                scope_id=scope_id,
                status="error",
                error=str(exc)[:200],
                blocked_with=blocked_with,
            )

        try:
            # Persistencia + cursor en UNA transacción, con la fila del scope
            # BLOQUEADA: ningún otro run del mismo scope puede colarse. Se
            # re-valida TODA la configuración (no solo el cursor): enabled,
            # params y fuente pueden cambiar durante el fetch (rev. A-03 #3).
            locked = (
                await session.execute(
                    sa.text(
                        "SELECT hs.enabled, hs.params, s.name AS source_name, sss.cursor "
                        "FROM harvest_scopes hs "
                        "JOIN sources s ON s.id = hs.source_id "
                        "LEFT JOIN source_scope_state sss ON sss.scope_id = hs.id "
                        "WHERE hs.id = :sid FOR UPDATE OF hs"
                    ),
                    {"sid": scope_id},
                )
            ).one_or_none()
            if locked is None:
                # Borrado DURANTE el fetch (rev. 2ª #3): también not_found —
                # sin registrar fallo (el INSERT del contador violaría la FK).
                await session.rollback()
                logger.info("scope %s: eliminado durante el run, not_found", scope_id)
                return ScopeRunResult(
                    scope_id=scope_id,
                    status="not_found",
                    detail={"reason": "scope eliminado durante el run"},
                )
            if not locked.enabled:
                await session.rollback()
                logger.info("scope %s: deshabilitado durante el run, skipped", scope_id)
                return ScopeRunResult(scope_id=scope_id, status="skipped")
            stale_reason = _stale_reason(locked, snapshot, provider, fingerprint)
            if stale_reason:
                # Abortar SIN pisar (no es fallo de la fuente: no cuenta backoff).
                await session.rollback()
                logger.info("scope %s: %s, stale", scope_id, stale_reason)
                return ScopeRunResult(scope_id=scope_id, status="stale")
            # FENCING: si el lease venció y otro worker re-armó el scope, este run YA NO es dueño —
            # NO debe escribir cursor/consecutive_failures pisando al vigente (P1 rev. externa
            # integral ronda 2). El lock del scope se mantiene en la MISMA tx que la persistencia.
            if not await _still_claim_owner(session, scope_id, claim_token):
                await session.rollback()
                logger.info(
                    "scope %s: lease vencido y re-armado por otro worker, stale",
                    scope_id,
                )
                return ScopeRunResult(scope_id=scope_id, status="stale")

            result = await admit_listings(
                session, provider.name, result, window, filter_titles=filter_titles
            )
            if settings.CORE_ADMISSION_FILTERS_ENABLED:
                result = await filter_listings(session, provider.name, result)
            url_conflicts = await sink.handle(session, scope_id, result.listings)
            if provider.name.startswith("swiss_schools_"):
                from jobhunt_core.school_ingest import project_native_listings

                await project_native_listings(session, provider.name, result.listings)
            new_cursor = {**result.next_cursor, FINGERPRINT_KEY: fingerprint}
            if url_conflicts:
                new_cursor[URL_CONFLICTS_KEY] = {
                    "skipped": url_conflicts,
                    "batch": len(result.listings),
                }
            # Un barrido INCOMPLETO se persiste (sus listings son válidos) pero
            # NO cuenta como cosecha completa: last_complete_at intacto y los
            # fallos no se resetean (rev. 4ª #1).
            # Y si fue incompleto POR FALLO (result.error: sobre inválido a mitad de
            # barrido), el fallo se CUENTA aquí — dentro de la misma transacción que ya
            # tiene el scope bloqueado y la autoritatividad verificada. Sin esto,
            # preservar lo cosechado dejaba `consecutive_failures` quieto en 0 y la
            # avería no tenía ningún rastro en el estado (auditoría G9 P2-C).
            failed = result.error is not None
            # Un barrido PARCIAL que el portal cortó con un 403/429/503 también
            # es un bloqueo (DT-148 A2): antes sólo contaba el que LANZABA, así
            # que un portal que limita a partir de la página 2 no subía nunca
            # `consecutive_blocks` y seguía recibiendo las cuatro peticiones
            # diarias para siempre. El provider lo informa en `blocked_with`.
            blocked = result.blocked_with is not None
            # D7: el sello de barrido exhaustivo es el `now()` de ESTA
            # transacción — el mismo que el sink acaba de escribir en
            # `last_seen_at` de todo lo visto —, así que «no vista en los N
            # últimos» es exactamente `last_seen_at < sello[N]`. Un barrido
            # exhaustivo VACÍO no sella: un portal sin ofertas y uno roto que
            # contesta `[]` son indistinguibles, y sellarlo cerraría la fuente
            # entera.
            exhaustive = result.complete and result.exhaustive and bool(result.listings)
            blocks = await _upsert_scope_state(
                session,
                scope_id,
                new_cursor,
                complete=result.complete,
                failed=failed,
                blocked=blocked,
                exhaustive=exhaustive,
            )
            if blocked and blocks >= int(settings.CORE_HARVEST_BLOCK_THRESHOLD):
                # Mismo portero que en el camino que lanza, y en la MISMA
                # transacción que ya tiene el scope bloqueado y la
                # autoritatividad verificada.
                await _disable_for_blocks(
                    session, scope_id, result.blocked_with, blocks
                )
            await session.commit()
        except Exception as exc:
            await session.rollback()  # ni listings a medias ni cursor avanzado
            await _record_failure_safe(
                session, scope_id, claim_token, state_snapshot=state_snapshot
            )
            logger.warning(
                "scope %s: persistencia falló, cursor intacto: %s", scope_id, exc
            )
            return ScopeRunResult(
                scope_id=scope_id, status="error", error=str(exc)[:200]
            )

        status = "ok" if result.complete else "partial"
        log = logger.info if result.complete else logger.warning
        log(
            "scope %s: %d listings, %d páginas, cursor commiteado (%s)%s",
            scope_id,
            len(result.listings),
            result.pages_fetched,
            status,
            f" — fallo contabilizado: {result.error}" if failed else "",
        )
        return ScopeRunResult(
            scope_id=scope_id,
            status=status,
            listings=len(result.listings),
            pages=result.pages_fetched,
            error=result.error[:200] if result.error else None,
            blocked_with=result.blocked_with,
            detail=result.next_cursor.get(ADMISSION_CURSOR_KEY, {}),
        )


def _stale_reason(locked, snapshot, provider: BaseProvider, fingerprint) -> str | None:
    """Por qué la fila bloqueada ya no es la que se leyó antes del fetch, o None."""
    if locked.cursor != snapshot:
        return "cursor avanzado por otro run"
    if locked.source_name != provider.name:
        return f"fuente re-apuntada a {locked.source_name!r}"
    if provider.params_fingerprint(locked.params or {}) != fingerprint:
        return "parámetros semánticos cambiados durante el fetch"
    return None


async def _upsert_scope_state(
    session,
    scope_id: str,
    cursor: dict,
    *,
    complete: bool,
    failed: bool,
    blocked: bool,
    exhaustive: bool,
) -> int:
    """Persiste cursor y contadores del scope; devuelve `consecutive_blocks`."""
    return (
        await session.execute(
            sa.text(
                "INSERT INTO source_scope_state "
                "(scope_id, cursor, last_complete_at, consecutive_failures, "
                " consecutive_blocks, last_blocked_at, exhaustive_sweep_at) "
                "VALUES (:sid, CAST(:cur AS jsonb), "
                "CASE WHEN :complete THEN now() END, "
                "CASE WHEN :failed THEN 1 ELSE 0 END, "
                "CASE WHEN :blocked THEN 1 ELSE 0 END, "
                "CASE WHEN :blocked THEN now() END, "
                "CASE WHEN :exhaustive THEN ARRAY[now()] "
                "ELSE '{}'::timestamptz[] END) "
                "ON CONFLICT (scope_id) DO UPDATE SET "
                "cursor = EXCLUDED.cursor, "
                "exhaustive_sweep_at = CASE WHEN :exhaustive THEN "
                "  (ARRAY[now()] || source_scope_state.exhaustive_sweep_at)"
                "  [1:CAST(:keep AS int)] "
                "ELSE source_scope_state.exhaustive_sweep_at END, "
                "last_complete_at = CASE WHEN :complete THEN now() "
                "ELSE source_scope_state.last_complete_at END, "
                "consecutive_failures = CASE WHEN :complete THEN 0 "
                "WHEN :failed THEN source_scope_state.consecutive_failures + 1 "
                "ELSE source_scope_state.consecutive_failures END, "
                # Una cosecha COMPLETA es la prueba de que el portal ya no
                # nos bloquea: el contador de bloqueos vuelve a cero aquí
                # (un barrido parcial no lo demuestra) y un parcial
                # BLOQUEADO lo incrementa.
                "consecutive_blocks = CASE WHEN :complete THEN 0 "
                "WHEN :blocked THEN source_scope_state.consecutive_blocks + 1 "
                "ELSE source_scope_state.consecutive_blocks END, "
                "last_blocked_at = CASE WHEN :blocked THEN now() "
                "ELSE source_scope_state.last_blocked_at END "
                "RETURNING consecutive_blocks"
            ),
            {
                "sid": scope_id,
                "cur": json.dumps(cursor),
                "complete": complete,
                "failed": failed,
                "blocked": blocked,
                "exhaustive": exhaustive,
                "keep": EXHAUSTIVE_SWEEPS,
            },
        )
    ).scalar_one()


def _provider_cursor(
    stored: dict | None, fingerprint: str, scope_id: str
) -> dict | None:
    """Cursor a entregar al provider; None si los params semánticos cambiaron."""
    if not stored:
        return None
    stored_fp = stored.get(FINGERPRINT_KEY)
    if stored_fp is not None and stored_fp != fingerprint:
        logger.warning(
            "scope %s: parámetros semánticos cambiaron, cursor reiniciado", scope_id
        )
        return None
    cursor = {
        k: v
        for k, v in stored.items()
        if k not in {FINGERPRINT_KEY, ADMISSION_CURSOR_KEY, URL_CONFLICTS_KEY}
    }
    return cursor or None


_NO_SNAPSHOT = (
    object()
)  # centinela: distingue "sin snapshot" (legacy) de "snapshot=None" (sin estado)


async def _still_authoritative(session, scope_id: str, token, state_snapshot) -> bool:
    """True si este run sigue siendo AUTORITATIVO sobre el scope para mutar su estado:
    - CON token (vía run_all): el claim sigue vigente (_still_claim_owner, bajo el lock del scope).
    - SIN token pero CON state_snapshot=(cursor, last_complete_at) (llamadas directas al runner;
      la tarea individual YA reclama): el ESTADO no cambió desde el fetch. La clave es
      `last_complete_at`: recibe un now() FRESCO (≠ el previo) en cada cosecha COMPLETA — que es
      EXACTAMENTE cuando run_all resetea consecutive_failures=0; si cambió, otro run cosechó y este
      quedó OBSOLETO → no debe pisar su estado. El VALOR del cursor NO basta (un feed estacionario
      re-escribe el mismo valor y daría falso-autoritativo — P2 rev. externa integral ronda 3).
      INVARIANTE del que depende: `runner.py` es el ÚNICO escritor de source_scope_state; si un
      futuro endpoint reseteara consecutive_failures sin tocar last_complete_at, el clobber volvería.
    - Sin ninguno (llamada directa legacy): autoritativo (comportamiento previo)."""
    if token is None and state_snapshot is _NO_SNAPSHOT:
        return True
    # Se BLOQUEA primero la fila PERMANENTE del scope (harvest_scopes), NO la de source_scope_state:
    # en el PRIMER run esa fila AÚN NO EXISTE y FOR UPDATE no bloquea el "hueco" de una fila
    # inexistente → otro run podría INSERTarla entre esta comprobación y el upsert (P2 rev. externa
    # integral ronda 4). El lock de hs coincide con el orden del camino de ÉXITO (FOR UPDATE OF hs →
    # source_scope_state): serializa ambos (si este run gana, registra y el vigente resetea después;
    # si gana el vigente, este observa el estado nuevo y descarta) y no abre deadlock.
    exists = await session.scalar(
        sa.text("SELECT 1 FROM harvest_scopes WHERE id = :sid FOR UPDATE"),
        {"sid": scope_id},
    )
    if exists is None:
        return False
    if token is not None:
        return await _still_claim_owner(session, scope_id, token)
    row = (
        await session.execute(
            sa.text(
                "SELECT cursor, last_complete_at FROM source_scope_state WHERE scope_id = :sid"
            ),
            {"sid": scope_id},
        )
    ).one_or_none()
    current = (row.cursor, row.last_complete_at) if row is not None else (None, None)
    return current == state_snapshot


async def _record_failure_safe(
    session,
    scope_id: str,
    token=None,
    state_snapshot=_NO_SNAPSHOT,
    blocked_with: int | None = None,
) -> None:
    """Cuenta el fallo SIN tocar el cursor (insumo del backoff, ADR-05).

    FENCING (P1/P2 rev. externa integral ronda 2/3): solo cuenta el fallo si este run sigue siendo
    AUTORITATIVO sobre el scope (_still_authoritative) — por claim vigente (run_all) o por estado
    (cursor, last_complete_at) inalterado (runner directo sin claim). Un run obsoleto (lease vencido
    y re-armado, o superado por otro que ya cosechó con consecutive_failures=0) NO debe incrementar
    el contador ni disparar un backoff espurio sobre el estado del vigente.

    NUNCA propaga: si la propia contabilización falla (p.ej. BD caída — la
    causa probable del fallo original), se loguea y el runner devuelve igual
    su ScopeRunResult con el error ORIGINAL.
    """
    try:
        await session.rollback()  # asegura sesión utilizable tras el fallo previo
        if not await _still_authoritative(session, scope_id, token, state_snapshot):
            await session.rollback()
            logger.info(
                "scope %s: run OBSOLETO (otro run avanzó/reclama el scope) — fallo NO contabilizado",
                scope_id,
            )
            return
        blocks = (
            await session.execute(
                sa.text(
                    "INSERT INTO source_scope_state "
                    "(scope_id, consecutive_failures, consecutive_blocks, "
                    " last_blocked_at) "
                    "VALUES (:sid, 1, CASE WHEN :blocked THEN 1 ELSE 0 END, "
                    "        CASE WHEN :blocked THEN now() END) "
                    "ON CONFLICT (scope_id) DO UPDATE SET "
                    "consecutive_failures = source_scope_state.consecutive_failures + 1, "
                    "consecutive_blocks = source_scope_state.consecutive_blocks "
                    "  + CASE WHEN :blocked THEN 1 ELSE 0 END, "
                    "last_blocked_at = CASE WHEN :blocked THEN now() "
                    "  ELSE source_scope_state.last_blocked_at END "
                    "RETURNING consecutive_blocks"
                ),
                {"sid": scope_id, "blocked": blocked_with is not None},
            )
        ).scalar_one()
        if blocked_with is not None and blocks >= int(
            settings.CORE_HARVEST_BLOCK_THRESHOLD
        ):
            await _disable_for_blocks(session, scope_id, blocked_with, blocks)
        await session.commit()
    except Exception:
        logger.exception("scope %s: no se pudo registrar el fallo", scope_id)


async def _disable_for_blocks(session, scope_id: str, status: int, blocks: int) -> None:
    """Apaga el scope que el portal lleva bloqueando y lo DICE en voz alta.

    El portero que el motor legacy tenía: tres bloqueos seguidos y se deja de
    pedir. Se grita al apagarlo porque la vigilancia de salud sólo mira scopes
    HABILITADOS — sin este `logger.error` y sin el sello `disabled_by_blocks_at`
    que lee el censo, el apagado se leería como silencio sano.

    Volver a encenderlo es decisión de un operador: sondear sola a una fuente
    que nos está bloqueando es justo lo que no se debe automatizar.
    """
    disabled = (
        await session.execute(
            sa.text(
                "UPDATE harvest_scopes SET enabled = false "
                "WHERE id = :sid AND enabled RETURNING id"
            ),
            {"sid": scope_id},
        )
    ).scalar_one_or_none()
    if disabled is None:
        return
    await session.execute(
        sa.text(
            "UPDATE source_scope_state SET disabled_by_blocks_at = now() "
            "WHERE scope_id = :sid"
        ),
        {"sid": scope_id},
    )
    logger.error(
        "harvest_block_killswitch: scope %s DESHABILITADO tras %d bloqueos "
        "seguidos del portal (último HTTP %d). Core deja de pedirle. "
        "Re-habilitarlo es una decisión manual: comprueba el portal antes.",
        scope_id,
        blocks,
        status,
    )
