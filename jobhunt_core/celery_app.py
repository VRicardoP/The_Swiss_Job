"""Celery del core — broker en redis-core (DEDICADO), colas core.* (§15bis).

Aislamiento estructural, no por convención: el worker legacy escucha
default/scraping/ai en el Redis de caché; este app usa OTRO broker y OTRO
namespace de colas. Aunque un worker legacy apuntara por error al broker del
core, ninguna cola coincide.
"""

import logging

from celery import Celery
from celery.schedules import crontab
from celery.signals import after_setup_logger, after_setup_task_logger

from jobhunt_core.config import settings


def protect_http_logs(*_args, **_kwargs) -> None:
    """Never log complete outbound URLs from HTTP clients at request volume.

    Adzuna authenticates through query parameters, so httpx's INFO request log
    would disclose its credentials.  Providers already record their own
    credential-free outcome; the library-level URL adds noise and secret risk.
    """
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


# Import-time covers eager/unit execution.  Celery may rebuild its handlers and
# levels during worker startup, so re-apply after both logger setup signals.
protect_http_logs()
after_setup_logger.connect(protect_http_logs, weak=False)
after_setup_task_logger.connect(protect_http_logs, weak=False)

celery_app = Celery(
    "jobhunt_core",
    broker=settings.CORE_BROKER_URL,
    backend=settings.CORE_RESULT_BACKEND,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Zurich",
    enable_utc=True,
    # TODAS las colas del core viven en el namespace core.* (plan §15bis).
    task_default_queue="core.default",
    task_routes={
        "jobhunt.harvest.*": {"queue": "core.harvest"},
        # Dispatch is lightweight; each fetch has its own task/time budget.
        # Exact route precedes wildcard at routing resolution (as check_health).
        "jobhunt.harvest.dispatch_native": {"queue": "core.default"},
        "jobhunt.embedding.*": {"queue": "core.embedding"},
        "jobhunt.matching.*": {"queue": "core.matching"},
        "jobhunt.searches.*": {"queue": "core.notifications"},
        "jobhunt.searches.run_due": {"queue": "core.notifications"},
        # P7-b: entrada por nombre EXACTO además del comodín — va en el beat
        # y el invariante «todo lo del beat rutea a core.*» se verifica por
        # nombre (mismo patrón que dispatch_outbox).
        "jobhunt.matching.materialize_all": {"queue": "core.matching"},
        "jobhunt.notifications.*": {"queue": "core.notifications"},
        # Despacho del outbox (A-10): cola general del core. La entrada
        # EXPLÍCITA de dispatch_outbox existe porque la tarea va en el beat
        # (P1-1) y el invariante "todo lo del beat rutea a core.*" se
        # verifica por nombre exacto.
        "jobhunt.delivery.*": {"queue": "core.default"},
        "jobhunt.delivery.dispatch_outbox": {"queue": "core.default"},
        # Barrido de archivado (F-2/ADR-07): mantenimiento ligero del corpus.
        # Entrada por nombre EXACTO además del comodín: va en el beat y el
        # invariante "todo lo del beat rutea a core.*" se verifica así.
        "jobhunt.maintenance.*": {"queue": "core.default"},
        "jobhunt.maintenance.archive_sweep": {"queue": "core.default"},
        "jobhunt.maintenance.dedup_scan": {"queue": "core.default"},
        "jobhunt.maintenance.dedup_nightly": {"queue": "core.default"},
        "jobhunt.maintenance.dedup_merge": {"queue": "core.default"},
        "jobhunt.maintenance.dedup_lex_backfill": {"queue": "core.default"},
        "jobhunt.maintenance.dedup_revalidate_by_rule": {"queue": "core.default"},
        "jobhunt.maintenance.purge_retention": {"queue": "core.default"},
        "jobhunt.maintenance.purge_vacancies": {"queue": "core.default"},
        "jobhunt.maintenance.translate_titles": {"queue": "core.default"},
        # La recuperación nativa drena embeddings y ejecuta matching. La
        # misma cola garantiza que sólo el worker de modelo
        # carga el bi-encoder; en core.default bloqueaba durante minutos la
        # salud, el outbox y el beat cuando la concurrencia bajó a uno.
        "jobhunt.matching.recover": {"queue": "core.matching"},
        "jobhunt.delivery.check_health": {"queue": "core.default"},
        "jobhunt.idempotency.purge_expired": {"queue": "core.default"},
        "jobhunt.admission.apply_filters": {"queue": "core.default"},
        # Salud de la COSECHA (G9 P2-C): observabilidad de solo lectura — misma
        # cola core.default para no quedar
        # detrás de un lote de cosecha en core.harvest (donde la enviaría el
        # comodín "jobhunt.harvest.*").
        "jobhunt.harvest.check_health": {"queue": "core.default"},
        "jobhunt.credentials.check_health": {"queue": "core.default"},
    },
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    # LÍMITE DE TIEMPO (auditoría G11 P1-1). No había ninguno: una tarea dormida —el
    # barrido obedecía `Retry-After` sin techo— no podía ser interrumpida y agotaba
    # indefinidamente el único proceso de su cola. La topología de producción separa
    # matching, harvest y operaciones en workers de concurrencia 1, pero cada cola sigue
    # necesitando una cota. El soft manda SoftTimeLimit (la tarea puede cerrar), el hard
    # mata el proceso hijo. Los dos quedan POR DEBAJO del
    # `visibility_timeout` de 3600 s del canal Redis de kombu: por encima, el mensaje de
    # una tarea VIVA vuelve a la cola y se ejecuta dos veces contra la misma fuente. El
    # presupuesto del barrido (SWEEP_BUDGET_S=1500 + 184 s de peor caso) cabe debajo.
    #
    # CONSECUENCIA ASUMIDA: una tarea que necesite más de 30 min muere con
    # `SoftTimeLimitExceeded` en vez de terminar. Es la dirección correcta, porque por
    # encima de los 3600 s del `visibility_timeout` esa tarea YA estaba rota —se
    # ejecutaba dos veces en silencio— y aquí al menos se entera alguien. Quien de verdad
    # crezca con el parque es `run_all`, que barre los scopes en serie: está construido
    # justo para esto (claim idempotente por scope + `skipped` de los ya cerrados), así
    # que el reintento sigue por donde se quedó. Lo demás va por lotes (`limit`/
    # `batch_size`) y hoy no se acerca: lo medido en el worker vivo es de décimas de
    # segundo. Si algún día una tarea necesita más, se trocea; no se sube esto por encima
    # del visibility_timeout.
    task_soft_time_limit=1800,
    task_time_limit=2100,
    # El beat va embebido en core-ops-worker para sobrevivir a recreates.
    beat_schedule={
        "harvest-dispatch-native-6h": {
            "task": "jobhunt.harvest.dispatch_native",
            "schedule": crontab(hour="1,7,13,19", minute=30),
            "kwargs": {"cadence_hours": 6},
        },
        "harvest-dispatch-native-12h": {
            "task": "jobhunt.harvest.dispatch_native",
            "schedule": crontab(hour="9,21", minute=30),
            "kwargs": {"cadence_hours": 12},
        },
        "harvest-dispatch-native-24h": {
            "task": "jobhunt.harvest.dispatch_native",
            "schedule": crontab(hour=23, minute=30),
            "kwargs": {"cadence_hours": 24},
        },
        # Lunes, tras la pasada diaria de las 23:30: solo fuentes de cuota de pago.
        "harvest-dispatch-native-weekly": {
            "task": "jobhunt.harvest.dispatch_native",
            "schedule": crontab(day_of_week=1, hour=23, minute=45),
            "kwargs": {"cadence_hours": 168},
        },
        "delivery-check-health": {
            "task": "jobhunt.delivery.check_health",
            "schedule": float(settings.CORE_DELIVERY_HEALTH_EVERY_S),
        },
        # G9 P2-C: nadie leía consecutive_failures/last_complete_at — una fuente
        # que dejaba de cosechar no producía alerta alguna hasta que el archivado
        # ADR-07 empezaba a retirar vacantes vivas (120 d después).
        "harvest-check-health": {
            "task": "jobhunt.harvest.check_health",
            "schedule": float(settings.CORE_HARVEST_HEALTH_EVERY_S),
        },
        "credentials-check-health": {
            "task": "jobhunt.credentials.check_health",
            "schedule": float(settings.CORE_HARVEST_HEALTH_EVERY_S),
        },
        # Una evaluación puede durar más que la cadencia con el único proceso
        # del bi-encoder. Los ticks obsoletos caducan para no acumular trabajo.
        "matching-recovery": {
            "task": "jobhunt.matching.recover",
            "schedule": float(settings.CORE_MATCHING_RECOVERY_EVERY_S),
            "options": {
                "expires": float(settings.CORE_MATCHING_RECOVERY_EVERY_S),
            },
        },
        "delivery-dispatch-outbox": {
            "task": "jobhunt.delivery.dispatch_outbox",
            "schedule": float(settings.CORE_DELIVERY_DISPATCH_EVERY_S),
        },
        # C-API-W 2º análisis: la purga de idempotency_records vive AQUÍ (beat
        # del core-worker), no en C-2 (cuyo DoD son arpones del piloto).
        "idempotency-purge-expired": {
            "task": "jobhunt.idempotency.purge_expired",
            "schedule": float(settings.CORE_IDEMPOTENCY_PURGE_EVERY_S),
        },
        # F-2 (ADR-07): la salida del corpus. ANTES del cierre de ciclo de
        # las 06:05, para que las métricas del gate midan el corpus podado.
        "maintenance-archive-sweep": {
            "task": "jobhunt.maintenance.archive_sweep",
            "schedule": crontab(hour=5, minute=35),
        },
        # D2 (2026-11-26): escaneo de candidatos + fusión, DESPUÉS de la última
        # cosecha del día (23:30; lunes también 23:45). Sustituye a la cita de
        # las 05:20: espera a que la cosecha termine y acaba antes de las 01:30.
        "maintenance-dedup-nightly": {
            "task": "jobhunt.maintenance.dedup_nightly",
            "schedule": crontab(hour=0, minute=30),
        },
        # #105: purga física de archivadas, DESPUÉS del archive-sweep (05:35)
        # para recoger lo que acaba de archivarse y ANTES de la materialización
        # (06:15) para no puntuar lo que se va a borrar. En `dry_run` (por
        # defecto) sólo cuenta. Ver jobhunt_core/vacancy_purge.py.
        "maintenance-purge-vacancies": {
            "task": "jobhunt.maintenance.purge_vacancies",
            "schedule": crontab(hour=5, minute=50),
        },
        # O-4: retención de outbox/entregas/inbox sombra/evaluaciones. DESPUÉS
        # del cierre de ciclo de las 06:05 — el ciclo cuenta evaluaciones y
        # dead-letters de la ventana que acaba de cerrar, y purgar antes le
        # cambiaría los números por debajo de los pies.
        "maintenance-purge-retention": {
            "task": "jobhunt.maintenance.purge_retention",
            "schedule": crontab(hour=6, minute=40),
        },
        # P7-b: materialización incremental por watermark de las políticas CE
        # ACTIVAS (post-promoción; sin CE activas es no-op). A las 06:15 —
        # tras el archive-sweep (05:35) para no puntuar ofertas a punto de
        # retirarse, y con el presupuesto (≤60 min) terminando antes de la
        # purga sin conflicto (la purga no toca evaluaciones vigentes).
        "matching-materialize-ce": {
            "task": "jobhunt.matching.materialize_all",
            "schedule": crontab(hour=6, minute=15),
        },
    },
)

if settings.CORE_SAVED_SEARCH_EXECUTION_ENABLED:
    celery_app.conf.beat_schedule["saved-searches-run-due"] = {
        "task": "jobhunt.searches.run_due",
        "schedule": 300.0,
    }

# D10: sin clave de Groq no hay quien traduzca; la entrada ni existe.
if settings.CORE_GROQ_API_KEY:
    celery_app.conf.beat_schedule["maintenance-translate-titles"] = {
        "task": "jobhunt.maintenance.translate_titles",
        "schedule": float(settings.CORE_TITLE_TRANSLATION_EVERY_S),
        "options": {"expires": float(settings.CORE_TITLE_TRANSLATION_EVERY_S)},
    }

celery_app.conf.include = [
    "jobhunt_core.tasks.maintenance",
    "jobhunt_core.tasks.ping",
    "jobhunt_core.tasks.harvest",
    "jobhunt_core.tasks.embedding",
    "jobhunt_core.tasks.matching",
    "jobhunt_core.tasks.materialize",
    "jobhunt_core.tasks.delivery",
    "jobhunt_core.tasks.searches",
    "jobhunt_core.tasks.idempotency",
    "jobhunt_core.tasks.admission",
]
