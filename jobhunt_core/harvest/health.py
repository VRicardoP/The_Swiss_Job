"""Vigilancia de la SALUD DE LA COSECHA por scope (auditoría G9 P2-C).

`source_scope_state` lleva desde A-03 las dos señales que dicen si una fuente
sigue ingiriendo —`consecutive_failures` y `last_complete_at`— y hasta ahora
NADIE las leía: ni una métrica, ni un gate, ni una alerta. Una fuente que
dejaba de cosechar (forma inválida persistente, credencial caducada, portal
caído) no producía más rastro que un `logger.warning` por run; el corpus se
quedaba quieto y, pasado `CORE_CORPUS_STALE_DAYS`, el barrido de archivado
(ADR-07) empezaba a archivar vacantes todavía publicadas. Es el MISMO desenlace
del falso verde que P1-1 cerró: solo cambia el color del semáforo interno.

Misma forma y misma disciplina que `shadow.gate.check_slot_health` (la otra
vigilancia del proyecto): función pura de lectura que devuelve la evidencia y
emite `logger.error` por alerta, cableada al beat del core-worker.

SILENCIO DELIBERADO en dos casos que NO son avería de cosecha:
- scope sin fila en `source_scope_state`: nunca se ha ejecutado (la cosecha del
  core se lanza a mano, sin beat propio) — no hay nada que se haya roto;
- scope deshabilitado: no se espera que coseche.

El silencio es POR SCOPE, no del conjunto: el CENSO (cuántos scopes hay, cuántos
se espera que cosechen y cuántos han escrito estado alguna vez) se publica y se
loguea SIEMPRE que falte alguien por observar — `alertas: []` sobre un parque
medio invisible se lee como «cosecha sana» y no lo es (G10 P3-4, G11 P3-2).
"""

import logging
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from jobhunt_core.config import settings
from jobhunt_core.harvest.admission import ADMISSION_CURSOR_KEY
from jobhunt_core.harvest.provider import URL_CONFLICTS_KEY

logger = logging.getLogger(__name__)

# Una fuente semanal cumple 7 días sin cosecha completa cada semana, por
# diseño: su umbral de «rancia» son dos pasadas perdidas más un día de margen.
STALE_DAYS_BY_SOURCE = {"jsearch": 15}


async def check_harvest_health(
    session: AsyncSession,
    now: datetime | None = None,
    max_consecutive_failures: int | None = None,
    stale_days: int | None = None,
    missing_date_ratio: float | None = None,
    invalid_ratio: float | None = None,
) -> dict:
    """ALERTA (logger.error) por cada scope HABILITADO y ya ejecutado que:

    - acumula `consecutive_failures >= CORE_HARVEST_MAX_CONSECUTIVE_FAILURES`, o
    - no confirma una cosecha COMPLETA desde hace más de
      `CORE_HARVEST_STALE_ALERT_DAYS` (o no la ha confirmado nunca), o
    - descarta por falta de fecha más de `CORE_HARVEST_MISSING_DATE_ALERT_RATIO`
      de sus altas, o no puede leer más de `CORE_HARVEST_INVALID_RATIO_MAX` de
      los items que ve (DT-148 E1: antes bastaba UN item ilegible para marcar
      el barrido incompleto, y eso congelaba `last_complete_at` para siempre), o
    - salta más de esa misma proporción porque su URL ya es de otra oferta de la
      fuente (R-08).

    Devuelve `{"alertas": [...], "scopes": n, "censo": {...}}` JSON-serializable (tarea
    Celery). El censo va SIEMPRE: `scopes` dice cuántos se están mirando, y solo el censo
    dice cuántos habría que mirar. Los umbrales son inyectables SOLO para tests.
    """
    moment = now or datetime.now(timezone.utc)
    max_failures = (
        max_consecutive_failures
        if max_consecutive_failures is not None
        else int(settings.CORE_HARVEST_MAX_CONSECUTIVE_FAILURES)
    )
    days = (
        stale_days
        if stale_days is not None
        else int(settings.CORE_HARVEST_STALE_ALERT_DAYS)
    )
    ratio_max = (
        missing_date_ratio
        if missing_date_ratio is not None
        else float(settings.CORE_HARVEST_MISSING_DATE_ALERT_RATIO)
    )
    invalid_ratio_max = (
        invalid_ratio
        if invalid_ratio is not None
        else float(settings.CORE_HARVEST_INVALID_RATIO_MAX)
    )
    rows = (
        await session.execute(
            sa.text(
                "SELECT hs.id AS scope_id, s.name AS source, "
                "  sss.consecutive_failures, sss.last_complete_at, sss.cursor "
                "FROM harvest_scopes hs "
                "JOIN sources s ON s.id = hs.source_id "
                "JOIN source_scope_state sss ON sss.scope_id = hs.id "
                "WHERE hs.enabled ORDER BY s.name, hs.id"
            )
        )
    ).all()
    censo = await _censo(session)
    _report_blind_spot(censo, len(rows))
    _report_blocked_off(censo)
    alertas: list[dict] = []
    for row in rows:
        alertas += _scope_alerts(
            row,
            moment,
            max_failures,
            max(days, STALE_DAYS_BY_SOURCE.get(row.source, 0)),
            ratio_max,
            invalid_ratio_max,
        )
    for alerta in alertas:
        logger.error("harvest_health: %s", alerta["msg"])
    return {"alertas": alertas, "scopes": len(rows), "censo": censo}


def _report_blocked_off(censo: dict) -> None:
    """Los scopes que el kill-switch apagó, dichos en cada pasada.

    No es un aviso de una vez: mientras sigan apagados, la cosecha de esas
    fuentes NO está ocurriendo y nadie más lo va a decir.
    """
    apagados = censo.get("apagados_por_bloqueo", 0)
    if apagados:
        logger.error(
            "harvest_health: %d scope(s) DESHABILITADOS por bloqueo del portal "
            "(kill-switch de DT-144). No cosechan y no aparecen en `alertas` "
            "porque la vigilancia sólo mira los habilitados: re-habilitarlos es "
            "una decisión manual",
            apagados,
        )


def _report_blind_spot(censo: dict, observados: int) -> None:
    """Lo que la vigilancia NO está mirando, dicho en voz alta (G10 P3-4 + G11 P3-2).

    Dos estados distintos, los dos ilegibles en `alertas: []`:
    - no se observa NADA (parque apagado o recién creado): la vigilancia mide el vacío;
    - se observa ALGO pero no todo: bastaba UN scope observable para que el censo
      desapareciera y el resto volviera a ser invisible. Y hay un modo de fallo que nunca
      llega a ser observable — `run_scope` re-lanza `ProviderConfigError` ANTES de
      `_record_failure_safe` (deliberado: no es fallo de la fuente), así que un scope
      habilitado con `params` inválidos jamás escribe fila en `source_scope_state` y el
      JOIN de arriba lo deja fuera PARA SIEMPRE. Reproducido: 3 scopes habilitados, uno
      roto de forma permanente, informe `{'alertas': [], 'scopes': 1}`.
    """
    if not observados:
        logger.warning(
            "harvest_health: la vigilancia no está midiendo nada — %d scopes, %d "
            "habilitados, %d de ellos ya ejecutados. `alertas: []` aquí NO significa "
            "cosecha sana: significa que no hay nada que observar",
            censo["scopes"],
            censo["habilitados"],
            censo["con_estado"],
        )
    elif censo["habilitados"] > observados:
        logger.warning(
            "harvest_health: %d scopes habilitados y solo %d se observan — los otros %d "
            "nunca han escrito estado (un scope que solo falla por configuración no lo "
            "escribe JAMÁS: revisar sus params antes de leer `alertas` como cosecha sana)",
            censo["habilitados"],
            observados,
            censo["habilitados"] - observados,
        )


async def _censo(session: AsyncSession) -> dict:
    """Cuántos scopes hay, cuántos se espera que cosechen y cuántos se han ejecutado."""
    censo = (
        await session.execute(
            sa.text(
                "SELECT count(*) AS scopes, "
                "  count(*) FILTER (WHERE hs.enabled) AS habilitados, "
                "  count(sss.scope_id) FILTER (WHERE hs.enabled) AS con_estado, "
                # Un scope apagado por el kill-switch de bloqueos sale de las
                # alertas (sólo miran habilitados): si no se cuenta aquí, el
                # apagado se lee como silencio sano.
                "  count(*) FILTER (WHERE NOT hs.enabled "
                "    AND sss.disabled_by_blocks_at IS NOT NULL) "
                "    AS apagados_por_bloqueo "
                "FROM harvest_scopes hs "
                "LEFT JOIN source_scope_state sss ON sss.scope_id = hs.id"
            )
        )
    ).one()
    return {
        "scopes": int(censo.scopes),
        "habilitados": int(censo.habilitados),
        "con_estado": int(censo.con_estado),
        "apagados_por_bloqueo": int(censo.apagados_por_bloqueo),
    }


def _scope_alerts(
    row,
    moment: datetime,
    max_failures: int,
    stale_days: int,
    ratio_max: float,
    invalid_ratio_max: float,
) -> list[dict]:
    """Alertas de UN scope (las dos señales son independientes: una fuente puede
    fallar sin llevar tiempo rancia, y quedarse rancia sin fallar — un barrido
    eternamente PARCIAL no incrementa el contador)."""
    alertas: list[dict] = []
    fallos = int(row.consecutive_failures or 0)
    if fallos >= max_failures:
        alertas.append(
            {
                "code": "cosecha_fallando",
                "scope_id": str(row.scope_id),
                "source": row.source,
                "consecutive_failures": fallos,
                "msg": (
                    f"scope {row.scope_id} ({row.source}): {fallos} fallos consecutivos "
                    f"(>= {max_failures}) — la fuente ha dejado de ingerir; revisar el "
                    "log del scope antes de que el corpus se quede rancio"
                ),
            }
        )
    edad_d = None
    if row.last_complete_at is not None:
        edad_d = (moment - row.last_complete_at).total_seconds() / 86400
    if edad_d is None or edad_d > stale_days:
        cuando = "NUNCA" if edad_d is None else f"hace {edad_d:.1f} d"
        alertas.append(
            {
                "code": "cosecha_sin_completar",
                "scope_id": str(row.scope_id),
                "source": row.source,
                "dias_sin_cosecha_completa": edad_d,
                "msg": (
                    f"scope {row.scope_id} ({row.source}): última cosecha COMPLETA "
                    f"{cuando} (> {stale_days} d) — el corpus de esta fuente deja de "
                    "refrescarse y el archivado ADR-07 acabará retirando vacantes vivas"
                ),
            }
        )
    alertas += _missing_date_alert(row, ratio_max)
    alertas += _invalid_items_alert(row, invalid_ratio_max)
    alertas += _url_conflicts_alert(row, invalid_ratio_max)
    return alertas


def _url_conflicts_alert(row, ratio_max: float) -> list[dict]:
    """Quinta señal: ofertas que el sink saltó por conflicto de URL (R-08).

    La UNIQUE por fuente impide un segundo slot con la misma URL, así que esas
    ofertas se pierden en CADA cosecha. Unas pocas son ruido conocido (5-13 por
    ventana en todo el parque, 2026-12-29); que pase de la proporción que ya se
    vigila para los ilegibles significa que la fuente ha dejado de dar una URL
    por oferta. El recuento exacto queda siempre en el cursor del scope.
    """
    conflictos = (row.cursor or {}).get(URL_CONFLICTS_KEY)
    if not conflictos:
        return []
    saltadas, lote = conflictos["skipped"], conflictos["batch"]
    ratio = saltadas / lote
    if ratio <= ratio_max:
        return []
    return [
        {
            "code": "cosecha_con_urls_repetidas",
            "scope_id": str(row.scope_id),
            "source": row.source,
            "skipped": saltadas,
            "batch": lote,
            "ratio": round(ratio, 3),
            "msg": (
                f"scope {row.scope_id} ({row.source}): {saltadas} de {lote} ofertas "
                f"saltadas porque su URL ya es de otra de la misma fuente "
                f"({ratio:.0%} > {ratio_max:.0%}) — se pierden en cada cosecha"
            ),
        }
    ]


def _invalid_items_alert(row, ratio_max: float) -> list[dict]:
    """Cuarta señal: items que el provider no pudo leer, por RATIO (DT-148 E1).

    Hasta ahora diecisiete providers marcaban `complete=False` en cuanto UN
    item salía ilegible. Parece prudente y era lo contrario: un
    anuncio-publicidad sin enlace —permanente en myscience— dejaba
    `last_complete_at` congelado PARA SIEMPRE, lo que (a) convertía
    `cosecha_sin_completar` en ruido permanente y (b) impedía que el
    kill-switch de bloqueos reseteara su contador, porque sólo una cosecha
    COMPLETA lo pone a cero: tres bloqueos aislados a lo largo de meses
    acababan apagando una fuente sana.

    La política que se queda es la que jobgether y tes ya habían elegido y
    documentado: el barrido es completo si se agotó el feed, el recuento de
    ilegibles viaja en el cursor, y lo que se vigila es la PROPORCIÓN. Una
    fuente que de pronto no entiende la mitad de su feed sí está rota.

    Sin cursor, sin contadores o sin items vistos no se alerta: un scope que
    aún no ha cosechado no es un scope roto.
    """
    cursor = getattr(row, "cursor", None)
    if not isinstance(cursor, dict):
        return []
    try:
        ilegibles = int(cursor.get("invalid") or 0)
        vistos = int(cursor.get("items_seen") or 0)
    except (TypeError, ValueError):
        return []
    if vistos <= 0 or ilegibles <= 0:
        return []
    ratio = ilegibles / vistos
    if ratio <= ratio_max:
        return []
    return [
        {
            "code": "cosecha_con_items_ilegibles",
            "scope_id": str(row.scope_id),
            "source": row.source,
            "invalid": ilegibles,
            "items_seen": vistos,
            "ratio": round(ratio, 3),
            "msg": (
                f"scope {row.scope_id} ({row.source}): {ilegibles} de {vistos} items "
                f"del feed son ilegibles para el provider ({ratio:.0%} > "
                f"{ratio_max:.0%}) — la fuente ha cambiado de forma y se está "
                "cosechando una fracción de lo que publica"
            ),
        }
    ]


def _missing_date_alert(row, ratio_max: float) -> list[dict]:
    """Tercera señal, INDEPENDIENTE de las dos de arriba (G-T11 §3).

    La admisión ADR-10 descarta las ofertas NUEVAS sin fecha de publicación:
    no se inventa una desde la hora de ingesta. Eso es correcto, pero era MUDO.
    `complete=False` sólo se marca cuando NO HAY NI UNA fecha en todo el lote
    (`not counts["date_present"]`), así que una fuente que degrada a la mitad
    —un cambio de campo en su payload, un proxy que recorta el JSON— seguía
    contando como cosecha completa mientras perdía la mitad de las altas, para
    siempre y en silencio. Aquí se lee el contador que la admisión ya escribe
    en el cursor y se dice en voz alta.

    Sin cursor, sin contadores o con un lote de cero decisiones no se alerta:
    un scope que aún no ha cosechado no es un scope roto.
    """
    cursor = getattr(row, "cursor", None)
    contadores = cursor.get(ADMISSION_CURSOR_KEY) if isinstance(cursor, dict) else None
    if not isinstance(contadores, dict):
        return []
    try:
        sin_fecha = int(contadores.get("missing_date") or 0)
        admitidas = int(contadores.get("accepted") or 0)
        refrescadas = int(contadores.get("refreshed") or 0)
    except (TypeError, ValueError):
        return []
    # Los refrescos cuentan en el denominador a propósito: son ofertas que la
    # fuente SÍ retuvo. Dejarlos fuera haría que una fuente madura —casi todo
    # conocido, pocas altas— disparara la alerta con dos altas sin fecha.
    decisiones = sin_fecha + admitidas + refrescadas
    if decisiones <= 0:
        return []
    ratio = sin_fecha / decisiones
    if ratio <= ratio_max:
        return []
    return [
        {
            "code": "cosecha_sin_fechas",
            "scope_id": str(row.scope_id),
            "source": row.source,
            "missing_date": sin_fecha,
            "accepted": admitidas,
            "refreshed": refrescadas,
            "ratio": round(ratio, 3),
            "msg": (
                f"scope {row.scope_id} ({row.source}): {sin_fecha} de {decisiones} "
                f"ofertas nuevas descartadas por no traer fecha ({ratio:.0%} > "
                f"{ratio_max:.0%}) — la fuente ha dejado de publicar el campo de "
                "fecha y esas altas se pierden sin que la cosecha se marque incompleta"
            ),
        }
    ]
