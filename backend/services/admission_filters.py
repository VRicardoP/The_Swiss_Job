"""Cliente de los filtros de admisión compartidos del core (#106-#107).

La lista es GLOBAL: la comparten todos los perfiles, también los de Portfolio,
y retira ofertas para todos. Por eso leerla, previsualizar un patrón y
declararla exigen vínculo a un perfil del core, que es un alta de operador
(`jobhunt_profile_map`): una cuenta sin él no llega a ninguna de las tres.
"""

import httpx
from fastapi import HTTPException, status

from config import settings
from services.matching.core_client import default_client_factory
from services.matching.identity import resolve_core_profile_id
from services.matching.port import CoreUnavailableError


class CoreAdmissionFilters:
    def __init__(self, db, client_factory=None):
        self._db = db
        self._client_factory = client_factory or default_client_factory

    async def _request(self, method, path, **kwargs):
        if (
            self._client_factory is default_client_factory
            and not settings.CORE_CONSUMER_KEY
        ):
            raise CoreUnavailableError("CORE_CONSUMER_KEY no configurada")
        try:
            async with self._client_factory() as client:
                response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise CoreUnavailableError("core inaccesible para filtros") from exc
        if response.status_code in (400, 422):
            # El core rechaza lo pedido (patrón corto, demasiados, retiraría
            # demasiadas ofertas): es un error del usuario y se le cuenta tal cual.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=response.json().get("message", "patrón no válido"),
            )
        if response.status_code != 200:
            raise CoreUnavailableError(
                f"core devolvió {response.status_code} para filtros"
            )
        return response.json()

    async def require_operator_link(self, user_id):
        profile_id = await resolve_core_profile_id(self._db, user_id)
        if profile_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Shared filters require an enrolled profile",
            )
        return profile_id

    async def current(self, user_id):
        await self.require_operator_link(user_id)
        return await self._request("GET", "/admission-filters")

    async def preview(self, user_id, pattern: str):
        await self.require_operator_link(user_id)
        return await self._request(
            "POST", "/admission-filters/preview", json={"pattern": pattern}
        )

    async def declare(self, user_id, patterns: list[str]):
        # El core guarda qué perfil añadió cada patrón.
        profile_id = await self.require_operator_link(user_id)
        return await self._request(
            "PUT",
            "/admission-filters",
            json={"patterns": patterns, "profile_id": str(profile_id)},
        )
