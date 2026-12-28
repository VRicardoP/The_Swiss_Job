"""Lista compartida de filtros de admisión (#106-#107). Ver `admission_filters`.

La lista es GLOBAL: la comparten todos los perfiles de todos los consumidores,
porque actúa sobre el corpus común. Escribirla exige `profiles:write`.
"""

import uuid

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator

from jobhunt_core import admission_filters
from jobhunt_core.api.deps import (
    ApiError,
    Principal,
    error_404,
    get_session,
    require_scope,
)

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
    # Quién declara. Opcional: un consumidor que aún no lo manda sigue valiendo.
    profile_id: uuid.UUID | None = None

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


async def _check_author(session, profile_id, consumer_id) -> None:
    """El autor tiene que ser del consumidor; 404 para no confirmar ajenos."""
    owner = await session.scalar(
        sa.text("SELECT consumer_id FROM profiles WHERE id = :pid"),
        {"pid": profile_id},
    )
    if owner is None or owner != consumer_id:
        raise error_404("perfil")


async def _check_share(session, patterns: list[str]) -> None:
    """422 si los patrones nuevos retirarían demasiado corpus de una vez."""
    hits, active = await admission_filters.added_impact(session, patterns)
    limit = admission_filters.MAX_ARCHIVE_SHARE
    if hits > active * limit:
        raise ApiError(
            422,
            "filter_too_broad",
            f"los filtros nuevos retirarían {hits} de las {active} ofertas activas "
            f"({hits / active:.0%}); el máximo por cambio es el {limit:.0%}. "
            "Usa un patrón más concreto",
            {"would_archive": hits, "active": active},
        )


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
    if body.profile_id is not None:
        await _check_author(session, body.profile_id, principal.consumer_id)
    await session.execute(sa.text("SET LOCAL statement_timeout='30s'"))
    await _check_share(session, body.patterns)
    changes = await admission_filters.declare(session, body.patterns, body.profile_id)
    await session.commit()
    # SIEMPRE, también sin cambios (R-10): la tarea es idempotente y repetir el
    # PUT es la única forma de recuperar un encolado perdido o agotado.
    from jobhunt_core.tasks.admission import apply_filters_task

    apply_filters_task.apply_async()
    return {**changes, "filters": await admission_filters.list_filters(session)}
