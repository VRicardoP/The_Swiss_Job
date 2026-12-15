"""Purga física de vacantes archivadas (#105, fase M2 de la gestión de ofertas).

Diseño en `PLAN_PENDIENTES` §6.2 y §6.3.5, decidido por el propietario el
26-11-2026. Hasta aquí el corpus sólo crecía: archivar es retirar del feed, no
borrar. Medido en producción el 2026-12-10: 143.757 vacantes archivadas junto a
135.863 activas, y `offer_revisions` + `source_listing_revisions` suman 5,9 GB.

CANDIDATAS (`_CANDIDATES`):

- archivadas por el ciclo normal de `archive.py` (`archived_reason IS NULL`),
  sin plazo: la protección frente a un portal que falla un día ya la dan la
  gracia y los tres barridos de ese ciclo, no un plazo aquí;
- archivadas por un filtro compartido hace más de 24 h, y sólo mientras ese
  filtro siga declarado: si se quitó, la tarea de filtros va a restaurarla.

NUNCA se borra:

- lo que alguien conserva: el predicado `user_state_sql` de
  `admission_filters` (candidatura, guardada, notas, feedback positivo o
  documento generado);
- lo vinculado a un colegio vigilado (`school_job_details`);
- nada que participe en una fusión: perdedora, ganadora o fila de
  `merge_log`. `vacancies.merged_into` es `ON DELETE SET NULL`: borrar una
  ganadora convertiría en silencio a sus perdedoras en ofertas sueltas;
- una vacante con encarnación activa (defensa: el archivado ya las cierra).

FUERA DE ALCANCE A PROPÓSITO: las vacantes ACTIVAS que los tres perfiles han
descartado (la tercera clase de §6.2). Siguen publicadas en su portal: la
siguiente cosecha volvería a crearlas como ofertas NUEVAS, sin el descarte, y
reaparecerían en los tres feeds. DESCARTADA del diseño el 2026-12-15: medido
en producción, de 121.632 activas sólo 7 tenían descarte de ALGÚN perfil, así
que esta clase no pasa de 7 filas. yagni: recordarlas exigiría una marca en
`source_listings` que el sumidero respete (migración + cambio en el sink); vía
de mejora si los descartes compartidos llegan a pesar.

ORDEN de borrado, por las claves foráneas (comprobado contra producción el
2026-12-10; todas NO ACTION salvo las tres SET NULL de `vacancies` y la de
`generated_documents`, que el predicado excluye). Todo en UNA transacción por
lote: o cae el lote entero o no cae nada, y la pasada siguiente lo reintenta.

Una oferta purgada que su portal vuelva a publicar entra como oferta nueva.
Borrar vacantes y embeddings dispara `bump_corpus_generation`: tras la purga
los perfiles se reevalúan. Es una vez al día y es aceptable.
"""

import logging

import sqlalchemy as sa

from jobhunt_core.admission_filters import school_sql, user_state_sql

logger = logging.getLogger(__name__)

# Lote por transacción. Tres de las tablas que se limpian no tienen índice por
# `vacancy_id` (incarnaciones 128 MB, candidatos de dedup 61 MB, observaciones
# de búsquedas): cada lote las recorre, así que conviene pocos lotes grandes.
# yagni: con el tope de 20.000 por pasada son 10 recorridos por noche; si una
# medición los muestra caros, la vía es un índice por `vacancy_id` en ellas.
PURGE_BATCH = 2000
FILTER_GRACE_HOURS = 24

_CANDIDATES = (
    "FROM vacancies v "
    "WHERE v.archived_at IS NOT NULL AND v.merged_into IS NULL "
    "AND (v.archived_reason IS NULL OR ("
    "  v.archived_reason LIKE 'filter:%' "
    "  AND v.archived_at < now() - make_interval(hours => :grace) "
    "  AND EXISTS (SELECT 1 FROM admission_filters f "
    "              WHERE 'filter:' || f.id = v.archived_reason))) "
    "AND NOT EXISTS (SELECT 1 FROM vacancies l WHERE l.merged_into = v.id) "
    "AND NOT EXISTS (SELECT 1 FROM merge_log m WHERE m.winner_id = v.id) "
    "AND NOT EXISTS (SELECT 1 FROM merge_log m WHERE m.loser_id = v.id) "
    "AND NOT EXISTS (SELECT 1 FROM source_listing_incarnations a "
    "                WHERE a.vacancy_id = v.id AND a.ended_at IS NULL) "
    f"AND NOT {school_sql('v.id')} "
    f"AND NOT {user_state_sql('v.id')} "
)


async def census(session) -> dict:
    """Lo que borraría la purga, sin borrar nada: el modo de ensayo."""
    params = {"grace": FILTER_GRACE_HOURS}
    totals = (
        await session.execute(
            sa.text(
                "SELECT count(*) AS archived, "
                f"count(*) FILTER (WHERE {user_state_sql('v.id')}) "
                "AS kept_by_user_state "
                "FROM vacancies v WHERE v.archived_at IS NOT NULL"
            )
        )
    ).one()
    purgeable = (
        await session.execute(
            sa.text(
                "SELECT count(*) FILTER (WHERE v.archived_reason IS NULL) AS closed, "
                "count(*) FILTER (WHERE v.archived_reason IS NOT NULL) AS filtered "
                + _CANDIDATES
            ),
            params,
        )
    ).one()
    return {
        "archived": int(totals.archived),
        "kept_by_user_state": int(totals.kept_by_user_state),
        "purgeable_closed": int(purgeable.closed),
        "purgeable_filtered": int(purgeable.filtered),
    }


def _ids(rows) -> list:
    return [r[0] for r in rows]


async def purge_batch(session, batch: int = PURGE_BATCH) -> dict:
    """Borra UN lote de candidatas con todo lo que cuelga de ellas.

    El llamador confirma. Devuelve las filas borradas por tabla; `vacancies`
    a 0 significa que no queda nada que purgar.
    """
    # Una espera de bloqueo larga aquí detendría la cosecha o el feed; mejor
    # abortar el lote y dejarlo para la pasada siguiente.
    await session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    ids = _ids(
        await session.execute(
            sa.text(
                f"SELECT v.id {_CANDIDATES}"
                "ORDER BY v.archived_at, v.id LIMIT :batch "
                "FOR UPDATE OF v SKIP LOCKED"
            ),
            {"grace": FILTER_GRACE_HOURS, "batch": batch},
        )
    )
    if not ids:
        return {"vacancies": 0}

    async def run(statement: str, **params):
        return await session.execute(sa.text(statement), {"ids": ids, **params})

    counts = {}

    async def delete(table: str, statement: str):
        counts[table] = (await run(statement)).rowcount

    # Sin clave foránea: si no se borran aquí, quedan huérfanas para siempre
    # (la retención de #57 las busca uniendo con `vacancies`). El
    # `saved_search_id IN` deja usar la clave primaria: hay pocas búsquedas.
    # La tabla se diseñó como lápidas que sobreviven al corpus, pero el id de
    # una vacante purgada no vuelve: su lápida ya no protege de nada.
    await delete(
        "saved_search_observations",
        "DELETE FROM saved_search_observations WHERE saved_search_id IN "
        "(SELECT saved_search_id FROM saved_search_execution) AND vacancy_id = ANY(:ids)",
    )
    await delete(
        "profile_vacancy_events",
        "DELETE FROM profile_vacancy_events WHERE vacancy_id = ANY(:ids)",
    )
    # Antes que las evaluaciones: `current_eval_id` es ON DELETE RESTRICT.
    await delete(
        "profile_vacancy_state",
        "DELETE FROM profile_vacancy_state WHERE vacancy_id = ANY(:ids)",
    )
    await delete(
        "match_evaluations",
        "DELETE FROM match_evaluations WHERE vacancy_id = ANY(:ids)",
    )
    await delete(
        "dedup_candidates",
        "DELETE FROM dedup_candidates "
        "WHERE vacancy_a = ANY(:ids) OR vacancy_b = ANY(:ids)",
    )
    evidence_listings = _ids(
        await run(
            "DELETE FROM link_evidence WHERE vacancy_id = ANY(:ids) "
            "RETURNING source_listing_id"
        )
    )
    await delete(
        "offer_revision_sources",
        "DELETE FROM offer_revision_sources WHERE offer_revision_id IN "
        "(SELECT id FROM offer_revisions WHERE vacancy_id = ANY(:ids))",
    )
    revision_hashes = _ids(
        await run(
            "DELETE FROM offer_revisions WHERE vacancy_id = ANY(:ids) "
            "RETURNING text_hash"
        )
    )
    counts["offer_revisions"] = len(revision_hashes)
    hashes = list({h for h in revision_hashes if h is not None})
    await delete(
        "source_listing_revisions",
        "DELETE FROM source_listing_revisions WHERE incarnation_id IN "
        "(SELECT id FROM source_listing_incarnations WHERE vacancy_id = ANY(:ids))",
    )
    listings = _ids(
        await run(
            "DELETE FROM source_listing_incarnations WHERE vacancy_id = ANY(:ids) "
            "RETURNING source_listing_id"
        )
    )
    counts["source_listing_incarnations"] = len(listings)
    await delete("vacancies", "DELETE FROM vacancies WHERE id = ANY(:ids)")
    # El slot se va sólo si nadie más lo usa: otra vacante puede tener una
    # encarnación anterior o posterior en el mismo listado.
    counts["source_listings"] = (
        await run(
            "DELETE FROM source_listings sl WHERE sl.id = ANY(:listings) "
            "AND NOT EXISTS (SELECT 1 FROM source_listing_incarnations i "
            "                WHERE i.source_listing_id = sl.id) "
            "AND NOT EXISTS (SELECT 1 FROM link_evidence e "
            "                WHERE e.source_listing_id = sl.id)",
            listings=list(set(listings) | set(evidence_listings)),
        )
    ).rowcount
    # El embedding va por texto, no por vacante: otra revisión puede
    # compartirlo.
    counts["offer_embeddings"] = (
        await run(
            "DELETE FROM offer_embeddings e WHERE e.text_hash = ANY(:hashes) "
            "AND NOT EXISTS (SELECT 1 FROM offer_revisions o "
            "                WHERE o.text_hash = e.text_hash)",
            hashes=hashes,
        )
    ).rowcount
    return counts
