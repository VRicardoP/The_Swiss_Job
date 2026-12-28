"""Filtros de admisión compartidos (#106-#107): lo que no quiere nadie.

Diseño en `PLAN_PENDIENTES` §6.2-§6.3, estudiado por Fable y decidido por el
propietario el 26-11-2026. La lista es UNA para todos los perfiles (no por
perfil, como `profile_exclusions`): lo que excluye un filtro no lo quiere
nadie, así que se puede dejar de almacenar.

Actúa en dos sitios, con la MISMA regla de casado:

- al DESCARGAR (`filter_listings`, desde el runner tras `admit_listings`): el
  listado que casa no se persiste;
- sobre lo YA ALMACENADO (`archive_filtered`): la vacante activa que casa se
  archiva con `archived_reason = 'filter:<id>'`, cerrando antes sus
  encarnaciones (invariante de `archive.py`: archivada ⇒ sin encarnación
  activa). Quitar el filtro la restaura (`restore_unfiltered`).

Nunca se tocan:

- las ofertas de colegios vigilados (decisión M2 del 26-11): fuentes
  `swiss_schools_*` y vacantes con `school_job_details`;
- las vacantes con estado de usuario: candidatura, guardada, con notas, con
  feedback positivo o con un documento generado. Un filtro amplio no puede
  llevarse algo que alguien conserva a propósito. La purga física
  (`vacancy_purge`) usa el MISMO predicado.

Casado: subcadena LITERAL del título sin distinguir mayúsculas, la misma
semántica que `title_contains` de `profile_exclusions` (`matching.py`).
"""

import logging

import sqlalchemy as sa

logger = logging.getLogger(__name__)

MIN_PATTERN_LENGTH = 4
MAX_FILTERS = 200
SCHOOL_SOURCE_PREFIX = "swiss_schools_"
# Lotes del archivado y la restauración: cada uno confirma y suelta sus
# bloqueos, como el cierre D7 de `archive.py`.
APPLY_BATCH = 2000
PREVIEW_SAMPLES = 20
# Tope de lo que una declaración puede retirar, como proporción de las activas:
# un patrón demasiado amplio es casi siempre un error al escribirlo. Referencia
# del 2026-12-28: las cinco reglas vigentes suman el 3,5 %.
MAX_ARCHIVE_SHARE = 0.10


def title_matches(title: str | None, patterns: list[str]) -> bool:
    """La regla de casado en Python, para el camino de descarga."""
    text = (title or "").lower()
    return any(p.lower() in text for p in patterns)


def _ilike(title_sql: str, pattern_sql: str) -> str:
    """El mismo casado en SQL: ILIKE con los comodines del patrón escapados."""
    return (
        f"COALESCE({title_sql},'') ILIKE '%' || replace(replace(replace("
        f"{pattern_sql}, '\\', '\\\\'), '%', '\\%'), '_', '\\_') || '%' ESCAPE '\\'"
    )


# Las vacantes que alguien conserva, como CONJUNTO no correlacionado: Postgres
# lo calcula una vez y lo consulta por hash. La forma anterior (EXISTS
# correlacionados unidos por OR) no se puede convertir en join y recorría
# `profile_vacancy_state`, sin índice por `vacancy_id` solo, UNA VEZ POR FILA:
# con las 143.757 archivadas de producción, miles de millones de comprobaciones.
_KEPT_VACANCIES = (
    "SELECT ap.vacancy_id FROM applications ap "
    "UNION ALL SELECT us.vacancy_id FROM profile_vacancy_state us "
    "WHERE us.saved_at IS NOT NULL OR us.notes IS NOT NULL "
    "OR us.feedback IN ('thumbs_up','applied') "
    # El documento cuelga de la REVISIÓN con `ON DELETE SET NULL`: borrar la
    # vacante no fallaría, dejaría la carta huérfana de su oferta.
    "UNION ALL SELECT dr.vacancy_id FROM generated_documents gd "
    "JOIN offer_revisions dr ON dr.id = gd.offer_revision_id"
)


def user_state_sql(vacancy: str) -> str:
    """¿Alguien conserva esta vacante a propósito? `vacancy` es SQL interno.

    Con `NOT` delante, un NULL en el conjunto da NULL y la fila se CONSERVA:
    el fallo cae del lado seguro.
    """
    return f"({vacancy} IN ({_KEPT_VACANCIES}))"


def school_sql(vacancy: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM school_job_details sj WHERE sj.vacancy_id = {vacancy})"
    )


# Vacantes activas que un filtro puede retirar. `{match}` es el predicado de
# título; las exclusiones son las mismas en la previsualización y al aplicar.
_ELIGIBLE = (
    "FROM vacancies v "
    "JOIN offer_revisions o ON o.id = v.current_offer_revision_id "
    "WHERE v.archived_at IS NULL AND v.merged_into IS NULL "
    "AND {match} "
    "AND NOT " + school_sql("v.id") + " "
)


async def load_patterns(session) -> list[str]:
    return list(
        (
            await session.execute(
                sa.text(
                    "SELECT pattern FROM admission_filters "
                    "WHERE kind = 'title_contains' ORDER BY created_at, id"
                )
            )
        ).scalars()
    )


async def list_filters(session) -> list[dict]:
    rows = await session.execute(
        sa.text(
            "SELECT id, kind, pattern, created_at FROM admission_filters "
            "ORDER BY created_at, id"
        )
    )
    return [
        {
            "id": str(r.id),
            "kind": r.kind,
            "pattern": r.pattern,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


async def preview(session, pattern: str) -> dict:
    """Qué retiraría un patrón, SIN cambiar nada (#106: enseñar antes)."""
    match = _ilike("o.content->>'title'", ":pattern")
    eligible = _ELIGIBLE.format(match=match)
    row = (
        await session.execute(
            sa.text(
                "WITH hits AS MATERIALIZED (SELECT v.id, v.primary_incarnation_id, "
                "o.content->>'title' AS title, o.content->>'company' AS company, "
                f"{user_state_sql('v.id')} AS kept "
                f"{eligible}) "
                "SELECT (SELECT count(*) FROM hits WHERE NOT kept) AS would_archive, "
                "(SELECT count(*) FROM hits WHERE kept) AS kept_by_user_state, "
                "(SELECT COALESCE(jsonb_object_agg(source, n), '{}'::jsonb) FROM ("
                " SELECT COALESCE(src.name, '?') AS source, count(*) AS n FROM hits h "
                " LEFT JOIN source_listing_incarnations i ON i.id = h.primary_incarnation_id "
                " LEFT JOIN source_listings sl ON sl.id = i.source_listing_id "
                " LEFT JOIN sources src ON src.id = sl.source_id "
                " WHERE NOT h.kept GROUP BY 1) per_source) AS by_source, "
                "(SELECT COALESCE(jsonb_agg(jsonb_build_object("
                " 'title', title, 'company', company) ORDER BY title), '[]'::jsonb) "
                " FROM (SELECT title, company FROM hits WHERE NOT kept "
                " ORDER BY title LIMIT :samples) s) AS samples"
            ),
            {"pattern": pattern.strip(), "samples": PREVIEW_SAMPLES},
        )
    ).one()
    return {
        "pattern": pattern.strip(),
        "would_archive": int(row.would_archive),
        "kept_by_user_state": int(row.kept_by_user_state),
        "by_source": row.by_source,
        "samples": row.samples,
    }


async def added_impact(session, patterns: list[str]) -> tuple[int, int]:
    """(vacantes que retirarían los patrones NUEVOS, vacantes activas).

    Los ya declarados no cuentan: lo suyo está archivado, y sumarlos impediría
    quitar uno de una lista que ya pasó el tope.
    """
    current = {p.lower() for p in await load_patterns(session)}
    new = [p.strip() for p in patterns if p.strip().lower() not in current]
    if not new:
        return 0, 0
    match = (
        "EXISTS (SELECT 1 FROM unnest(CAST(:patterns AS text[])) AS n(pattern) WHERE "
        + _ilike("o.content->>'title'", "n.pattern")
        + ")"
    )
    row = (
        await session.execute(
            sa.text(
                "SELECT (SELECT count(*) "
                + _ELIGIBLE.format(match=match)
                + f"AND NOT {user_state_sql('v.id')}) AS would_archive, "
                "(SELECT count(*) FROM vacancies a "
                " WHERE a.archived_at IS NULL AND a.merged_into IS NULL) AS active"
            ),
            {"patterns": new},
        )
    ).one()
    return int(row.would_archive), int(row.active)


async def declare(session, patterns: list[str], profile_id=None) -> dict:
    """La lista entera, como `PUT …/exclusions`: añade y quita en bloque.
    `profile_id` queda como autor de los que añade.

    El llamador hace commit y encola `archive_filtered`/`restore_unfiltered`.
    Lo archivado por un filtro quitado NO se restaura aquí: va por lotes en
    la tarea, porque puede ser mucho.
    """
    wanted = {p.strip().lower(): p.strip() for p in patterns}
    current = {
        r.pattern.lower(): r.id
        for r in await session.execute(
            sa.text(
                "SELECT id, pattern FROM admission_filters WHERE kind = 'title_contains'"
            )
        )
    }
    removed = [fid for key, fid in current.items() if key not in wanted]
    added = [p for key, p in wanted.items() if key not in current]
    if removed:
        await session.execute(
            sa.text("DELETE FROM admission_filters WHERE id = ANY(:ids)"),
            {"ids": removed},
        )
    for pattern in added:
        await session.execute(
            sa.text(
                "INSERT INTO admission_filters (kind, pattern, declared_by) "
                "VALUES ('title_contains', :p, :by)"
            ),
            {"p": pattern, "by": profile_id},
        )
    return {"added": len(added), "removed": len(removed)}


async def archive_filtered(session, batch: int = APPLY_BATCH) -> int:
    """Archiva UN lote de vacantes activas que casan algún filtro.

    Devuelve cuántas archivó; el llamador repite hasta 0, confirmando entre
    lotes. Cada vacante queda marcada con el PRIMER filtro que la casa (por
    antigüedad), que es el que la restaurará si se quita.
    """
    match = (
        "EXISTS (SELECT 1 FROM admission_filters f WHERE "
        + _ilike("o.content->>'title'", "f.pattern")
        + ")"
    )
    first_filter = (
        "(SELECT f.id FROM admission_filters f WHERE "
        + _ilike("o.content->>'title'", "f.pattern")
        + " ORDER BY f.created_at, f.id LIMIT 1)"
    )
    rows = (
        await session.execute(
            sa.text(
                f"SELECT v.id, {first_filter} AS filter_id "
                + _ELIGIBLE.format(match=match)
                + "AND NOT "
                + user_state_sql("v.id")
                + " ORDER BY v.id LIMIT :batch FOR UPDATE OF v SKIP LOCKED"
            ),
            {"batch": batch},
        )
    ).all()
    if not rows:
        return 0
    ids = [r.id for r in rows]
    # Invariante de archive.py: archivada ⇒ sin encarnación activa. El MISMO
    # `now()` de la transacción en las dos tablas es lo que deja a
    # `restore_unfiltered` reabrir exactamente las que cerró el filtro.
    await session.execute(
        sa.text(
            "UPDATE source_listing_incarnations SET ended_at = now() "
            "WHERE vacancy_id = ANY(:ids) AND ended_at IS NULL"
        ),
        {"ids": ids},
    )
    await session.execute(
        sa.text(
            "UPDATE vacancies v SET archived_at = now(), "
            "archived_reason = 'filter:' || x.filter_id "
            "FROM unnest(CAST(:ids AS uuid[]), CAST(:fids AS uuid[])) AS x(id, filter_id) "
            "WHERE v.id = x.id"
        ),
        {"ids": [str(i) for i in ids], "fids": [str(r.filter_id) for r in rows]},
    )
    return len(ids)


async def restore_unfiltered(session, batch: int = APPLY_BATCH) -> int:
    """Devuelve a activas UN lote de lo que archivó un filtro ya quitado.

    Reabre las encarnaciones que cerró ese archivado (las de `ended_at`
    igual a su `archived_at`), salvo que su slot tenga ya otra activa: una
    sola activa por slot (`uq_incarnation_active`).

    Las sella como vistas AHORA (R-11): mientras estuvo filtrada nadie la
    refrescó, y con el sello viejo el cierre por ausencia de la noche la daría
    por retirada antes de que la cosecha pudiera volver a verla.
    """
    rows = (
        await session.execute(
            sa.text(
                "SELECT v.id, v.archived_at FROM vacancies v "
                "WHERE v.archived_reason LIKE 'filter:%' AND v.merged_into IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM admission_filters f "
                "  WHERE 'filter:' || f.id = v.archived_reason) "
                "ORDER BY v.id LIMIT :batch FOR UPDATE OF v SKIP LOCKED"
            ),
            {"batch": batch},
        )
    ).all()
    if not rows:
        return 0
    ids = [r.id for r in rows]
    await session.execute(
        sa.text(
            "UPDATE source_listing_incarnations i "
            "SET ended_at = NULL, last_seen_at = clock_timestamp() "
            "FROM vacancies v WHERE v.id = i.vacancy_id AND v.id = ANY(:ids) "
            "AND i.ended_at = v.archived_at "
            "AND NOT EXISTS (SELECT 1 FROM source_listing_incarnations other "
            "  WHERE other.source_listing_id = i.source_listing_id "
            "  AND other.ended_at IS NULL)"
        ),
        {"ids": ids},
    )
    await session.execute(
        sa.text(
            "UPDATE vacancies SET archived_at = NULL, archived_reason = NULL "
            "WHERE id = ANY(:ids)"
        ),
        {"ids": ids},
    )
    return len(ids)


async def kept_listing_ids(session, source: str, external_ids: list[str]) -> set[str]:
    """external_id de los listados de `source` cuya vacante no se filtra: la
    conserva un usuario o es de un colegio vigilado (llega también por fuentes
    generales, sin el prefijo `swiss_schools_`).

    Un listado así pasa aunque case un filtro: si no se viera, D7 acabaría
    cerrando por ausencia una vacante que `archive_filtered` respeta.
    """
    if not external_ids:
        return set()
    rows = await session.execute(
        sa.text(
            "SELECT sl.external_id FROM sources s "
            "JOIN source_listings sl ON sl.source_id = s.id "
            "JOIN source_listing_incarnations i ON i.source_listing_id = sl.id "
            "  AND i.ended_at IS NULL "
            "WHERE s.name = :source AND sl.external_id = ANY(:ext) "
            f"AND ({user_state_sql('i.vacancy_id')} "
            f"     OR {school_sql('i.vacancy_id')})"
        ),
        {"source": source, "ext": external_ids},
    )
    return set(rows.scalars())
