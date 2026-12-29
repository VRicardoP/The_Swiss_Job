"""Filtros de admisión compartidos (#106-#107): lista, previsualización y
declaración. Ver `services/admission_filters.py`."""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from database import get_db
from models.user import User
from services.admission_filters import CoreAdmissionFilters
from services.matching import CoreUnavailableError

router = APIRouter(prefix="/api/v1/admission-filters", tags=["admission-filters"])

# Los mismos topes que el core: aquí sólo evitan el viaje si ya se sabe que
# no pasarán.
MAX_PATTERN_LENGTH = 200
MAX_FILTERS = 200


class PreviewRequest(BaseModel):
    pattern: str = Field(min_length=1, max_length=MAX_PATTERN_LENGTH)


class FiltersRequest(BaseModel):
    patterns: list[str] = Field(max_length=MAX_FILTERS)


def _unavailable(exc: CoreUnavailableError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Shared filters temporarily unavailable",
    )


@router.get("")
async def list_filters(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await CoreAdmissionFilters(db).current(current_user.id)
    except CoreUnavailableError as exc:
        raise _unavailable(exc) from exc


@router.post("/preview")
async def preview_filter(
    body: PreviewRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await CoreAdmissionFilters(db).preview(current_user.id, body.pattern)
    except CoreUnavailableError as exc:
        raise _unavailable(exc) from exc


@router.put("")
async def declare_filters(
    body: FiltersRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await CoreAdmissionFilters(db).declare(current_user.id, body.patterns)
    except CoreUnavailableError as exc:
        raise _unavailable(exc) from exc
