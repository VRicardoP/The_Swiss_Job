"""Persistencia compartida de idempotencia, independiente del adaptador HTTP."""

import sqlalchemy as sa

from jobhunt_core.config import settings


async def purge_expired(session) -> int:
    """Purga reservas caducadas mediante el índice de ``expires_at``.

    ACOTADA por pasada (A-42), como las de `retention.py`: la tabla está en el
    camino caliente de toda escritura del `/v1` y la purga corre cada hora; si
    un día sobra trabajo, el resto se lo lleva la pasada siguiente.
    """
    return (
        await session.execute(
            sa.text(
                "DELETE FROM idempotency_records WHERE ctid IN ("
                "  SELECT ctid FROM idempotency_records WHERE expires_at < now() "
                "  LIMIT :tope)"
            ),
            {"tope": int(settings.CORE_RETENTION_MAX_ROWS)},
        )
    ).rowcount
