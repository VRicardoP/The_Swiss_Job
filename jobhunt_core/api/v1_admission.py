"""Lista compartida de filtros de admisión (#106-#107). Ver `admission_filters`.

La lista es GLOBAL: la comparten todos los perfiles de todos los consumidores,
porque actúa sobre el corpus común. Escribirla exige `profiles:write`.
"""

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator

from jobhunt_core import admission_filters
from jobhunt_core.api.deps import Principal, get_session, require_scope

router = APIRouter(prefix="/v1")


def _clean(pattern: str) -> str:
    pattern = pattern.strip()
    if len(pattern) < admission_filters.MIN_PATTERN_LENGTH:
        # Un patrón corto retira demasiado: «assistant» ya se llevaría
        # «Teaching Assistant»; «dev» o «ai», media base.
        raise ValueError(
            f"el patrón necesita al menos {admission_filters.MIN_PATTERN_LENGTH} caracteres"
        )
    return pattern


class PreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: str = Field(max_length=200)

    _check = field_validator("pattern")(_clean)


class FiltersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    patterns: list[str] = Field(max_length=admission_filters.MAX_FILTERS)

    @field_validator("patterns")
    @classmethod
    def _each(cls, patterns: list[str]) -> list[str]:
        cleaned = [_clean(p) for p in patterns]
        if any(len(p) > 200 for p in cleaned):
            raise ValueError("patrón de más de 200 caracteres")
        return cleaned


@router.get("/admission-filters")
async def get_admission_filters(
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("vacancies:read")),
):
    return {"filters": await admission_filters.list_filters(session)}


@router.post("/admission-filters/preview")
async def preview_admission_filter(
    body: PreviewIn,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """Qué retiraría el patrón. No cambia nada: es lo que la interfaz enseña
    antes de confirmar."""
    # Un patrón que casa media base recorre muchas filas; acotado como el
    # resto de lecturas pesadas manuales.
    await session.execute(sa.text("SET LOCAL statement_timeout='30s'"))
    return await admission_filters.preview(session, body.pattern)


@router.put("/admission-filters")
async def put_admission_filters(
    body: FiltersIn,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """Declara la lista ENTERA. Lo que retire o restaure sobre lo almacenado lo
    hace la tarea `jobhunt.admission.apply_filters`, que se encola al
    confirmar (y que no hace nada con el ajuste apagado)."""
    # Un PUT a la vez: dos declaraciones simultáneas se pisarían el diff.
    await session.execute(
        sa.text(
            "SELECT pg_advisory_xact_lock(hashtextextended('admission_filters', 0))"
        )
    )
    changes = await admission_filters.declare(session, body.patterns)
    await session.commit()
    # SIEMPRE, también sin cambios (R-10): la tarea es idempotente y repetir el
    # PUT es la única forma de recuperar un encolado perdido o agotado.
    from jobhunt_core.tasks.admission import apply_filters_task

    apply_filters_task.apply_async()
    return {**changes, "filters": await admission_filters.list_filters(session)}
