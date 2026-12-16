"""Traducción de títulos al inglés a petición del usuario (2026-12-16).

Es el ÚNICO camino que gasta cuota de Groq para títulos: nada traduce en
segundo plano. Ver `jobhunt_core.title_translation`.
"""

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from jobhunt_core import title_translation
from jobhunt_core.api.deps import Principal, get_session, require_scope

router = APIRouter(prefix="/v1")


class TranslateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vacancy_ids: list[uuid.UUID] = Field(
        min_length=1, max_length=title_translation.MAX_TITLES_PER_REQUEST
    )


@router.post("/title-translations")
async def translate_titles(
    body: TranslateIn,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("vacancies:read")),
):
    """Traduce los títulos de esas vacantes y devuelve `{vacancy_id: title_en}`.

    `title_en` es null cuando el título no necesita traducción (inglés o
    español) o no se pudo traducir; `stopped` dice por qué paró, si paró."""
    return await title_translation.translate_vacancies(
        session, [str(v) for v in dict.fromkeys(body.vacancy_ids)]
    )
