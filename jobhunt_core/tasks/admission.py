"""Aplica los filtros de admisión a lo YA almacenado (#106-#107).

La encola `PUT /v1/admission-filters` tras declarar la lista. Primero restaura
lo que archivaron filtros ya quitados y después archiva lo que casan los
vigentes: en ese orden, una vacante restaurada que case otro filtro vigente
vuelve a archivarse con el motivo correcto. Por lotes con commit entre ellos.

Con `CORE_ADMISSION_FILTERS_ENABLED` apagado no toca nada.

Convención del repo: `def` + asyncio.run(_impl()).
"""

import asyncio
import logging

from jobhunt_core import admission_filters
from jobhunt_core.celery_app import celery_app
from jobhunt_core.config import settings
from jobhunt_core.database import task_session_factory

logger = logging.getLogger(__name__)

# Techo de lotes por ejecución: con 2.000 por lote son 200.000 vacantes, más
# que el corpus entero. Si un día no basta, la siguiente ejecución sigue.
MAX_BATCHES = 100


@celery_app.task(name="jobhunt.admission.apply_filters", bind=True, max_retries=1)
def apply_filters_task(self) -> dict:
    try:
        return asyncio.run(_apply_impl())
    except Exception as exc:
        logger.error("admission.apply_filters falló: %s", exc)
        raise self.retry(exc=exc, countdown=300)


async def _apply_impl(session_factory=None) -> dict:
    if not settings.CORE_ADMISSION_FILTERS_ENABLED:
        return {"status": "disabled"}
    if session_factory is None:
        async with task_session_factory() as factory:
            return await _apply_with(factory)
    return await _apply_with(session_factory)


async def _drain(factory, step) -> int:
    total = 0
    for _ in range(MAX_BATCHES):
        async with factory() as session:
            done = await step(session)
            await session.commit()
        total += done
        if not done:
            break
    return total


async def _apply_with(factory) -> dict:
    restored = await _drain(factory, admission_filters.restore_unfiltered)
    archived = await _drain(factory, admission_filters.archive_filtered)
    result = {"status": "ok", "restored": restored, "archived": archived}
    logger.info("admission.apply_filters: %s", result)
    return result
