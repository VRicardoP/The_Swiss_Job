"""Endpoints de negocio /v1 (A-09, read-only multi-tenant — CONTRATOS §2).

Matriz ruta→scope→ownership del contrato:
- GET /v1/vacancies/{id}        vacancies:read   GLOBAL (corpus compartido)
- POST /v1/profiles             profiles:write   tenant (alta idempotente)
- GET /v1/profiles/{pid}        profiles:read    tenant (404 cross)
- GET /v1/profiles/{pid}/matches matches:read    tenant (404 cross)

ETag = hash de la REPRESENTACIÓN (versión optimista): If-None-Match → 304.
Cursor del feed = keyset OPACO base64(score_final|vacancy_id).
Todas las lecturas de página son por LOTES (queries O(1) por página).
"""

import base64
import hashlib
import json
import re
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Request, Response

from jobhunt_core import matching, profiles
from jobhunt_core.api import schemas
from jobhunt_core.api.deps import (
    ApiError,
    Principal,
    ensure_json_storable,
    ensure_text_storable,
    error_404,
    get_session,
    require_scope,
)
from jobhunt_core.api.http_contract import (
    etag_of as _etag_of,
    if_match_matches as _if_match_matches,
    with_etag as _with_etag,
)
from jobhunt_core.api.idempotency import run_idempotent
from jobhunt_core.erasure import ProfileErasedError
from jobhunt_core.match_categories import content_search_text_sql, sql_case
from jobhunt_core.title_translation import TITLE_KEY_SQL

# Los errores del contrato quedan DOCUMENTADOS en OpenAPI (auditoría A-09:
# ErrorDTO debe aparecer en components, no ser código muerto).
router = APIRouter(
    prefix="/v1",
    responses={
        400: {"model": schemas.ErrorDTO},
        401: {"model": schemas.ErrorDTO},
        403: {"model": schemas.ErrorDTO},
        404: {"model": schemas.ErrorDTO},
    },
)

# Punto 5: el tope sube de 100 a 500, y es ADITIVO — quien siga pidiendo <=100
# no nota nada. Motivo medido, no estimado: servir el feed entero (1.800
# ofertas) costaba 18 idas y vueltas, y en el NAS cada petición paga ~0,29 s de
# coste FIJO antes de tocar un solo elemento (medido con limit=1). Eso son 5,3 s
# de puro ir y venir sobre un total de ~11 s. Con 500 son 4 peticiones.
# El coste escala LINEAL con el tamaño de página hasta 1.800 ítems, sin
# acantilado (medido en copia: 100→28 ms, 500→109 ms, 1800→416 ms), así que el
# tope acota el tamaño de respuesta, no protege de un coste no lineal.
MAX_PAGE_LIMIT = 500
# Cota de MAGNITUD del score del cursor (auditoría final A-09→GATE): score_final
# es NUMERIC(6,2) — nada legítimo se acerca a 1E6. Sin cota, un exponente
# gigante desborda el NUMERIC en el driver (DataError → 500) o, peor, se
# codifica en silencio como 0 y corrompe la paginación.
CURSOR_SCORE_BOUND = Decimal("1E6")


def encode_cursor(score_final, vacancy_id) -> str:
    raw = f"{score_final}|{vacancy_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str) -> tuple[Decimal, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        score, _, vid = raw.partition("|")
        score_dec = Decimal(score)
        if not score_dec.is_finite() or abs(score_dec) > CURSOR_SCORE_BOUND:
            # Auditoría A-09: NaN/±Infinity/sNaN son Decimals VÁLIDOS que no
            # lanzan — en el keyset NaN es el mayor numeric de Postgres
            # (primera página en bucle) y -Infinity vacía la paginación.
            raise InvalidOperation("cursor fuera de dominio")
        return score_dec, uuid.UUID(vid)
    except (ValueError, InvalidOperation, UnicodeDecodeError) as exc:
        raise ApiError(
            400, "invalid_cursor", "cursor ilegible", {"cursor": cursor[:64]}
        ) from exc


def encode_vacancy_cursor(created_at: datetime, vacancy_id) -> str:
    raw = f"{created_at.isoformat()}|{vacancy_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_vacancy_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Keyset del feed de catálogo = (created_at, vacancy_id). Cota PROPIA
    (análoga a CURSOR_SCORE_BOUND del feed de matches): se exige timestamp CON
    zona horaria — uno naive compararía ambiguamente contra timestamptz en el
    driver; y datetime.fromisoformat ya acota el año a <= 9999, dentro del
    rango de Postgres timestamptz (sin DataError→500 por año desbordado)."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts, _, vid = raw.partition("|")
        created = datetime.fromisoformat(ts)
        if created.tzinfo is None:
            raise ValueError("cursor sin zona horaria")
        return created, uuid.UUID(vid)
    except (ValueError, InvalidOperation, UnicodeDecodeError) as exc:
        raise ApiError(
            400, "invalid_cursor", "cursor ilegible", {"cursor": cursor[:64]}
        ) from exc


def _category_join() -> str:
    """LATERAL que calcula UNA vez por fila el texto que clasifica el CASE.

    `OFFSET 0` es una BARRERA de optimización, no paginación: sin ella el
    planificador sube la subconsulta y evalúa el texto una vez por CADA
    predicado del CASE (13 categorías × decenas de palabras cada una). Medido
    sobre 19.575 activas, ventana de 120 días y página de 21: **25,861 s** sin
    barrera frente a **0,020 s** con ella. Quitarla no rompe nada visible —
    sólo multiplica el coste por mil trescientos (DT-148 A1).
    """
    return (
        "CROSS JOIN LATERAL (SELECT "
        + content_search_text_sql()
        + " AS search_text OFFSET 0) cat "
    )


def _catalog_filter_sql(
    q: str | None,
    source: str | None,
    remote: bool | None,
    country: str | None,
    city: str | None,
    category: str | None = None,
    since: datetime | None = None,
) -> tuple[str, list[str], dict]:
    """(join_sql, condiciones WHERE, params) de los filtros del feed de
    catálogo (cierre de cota C-API-R: el BFF dejaba de servir — 501 en
    core_primary — cualquier búsqueda con filtro estructurado).

    Semántica HONESTA — solo lo que el content canónico y las columnas
    existentes modelan de verdad (nunca una respuesta silenciosamente mal):
    - `q`: substring ci sobre title/company (sin cambios).
    - `source`: CSV de nombres de fuente, igualdad ci contra la fuente del
      PRIMARY listing (la misma que expone el DTO como `source`); una vacante
      sin primary no casa ningún filtro de fuente.
    - `remote`: igualdad contra el booleano canónico; remote NULL (desconocido)
      no casa ni true ni false — un filtro estructurado no adivina.
    - `country`/`city`: substring ci sobre `location` (texto libre). El content
      NO modela country estructurado; el motor local del BFF ya cae a esta
      misma semántica de substring sobre location, así que es equivalente.
    COTA que PERMANECE (documentada): salary_min/max y employment_type — el
    content solo tiene `salary` texto libre y no modela employment_type;
    filtrar números contra texto libre sería inventarse el resultado.

    - `category`: la taxonomía de `match_categories` aplicada al título y los
      tags de la canónica — la MISMA regla que las facetas del feed, que ahora
      comparten la expresión del texto clasificado. Se evalúa en un LATERAL
      (una vez por fila): inlinearla en el CASE la ejecutaría una vez por
      palabra clave.
    - `since`: `created_at >= :since` sobre la vacante, apoyado en el keyset
      core0012.
    COTA de `category`, medida: no hay índice por categoría y no se promete
    que lo haya. Con la barrera del LATERAL, clasificar sale barato por fila
    (página de 21 en 0,015-0,057 s sobre 19.575 activas), pero el RECUENTO
    clasifica todas las filas que casan (1,6 s) y crece con el corpus: por eso
    `category` + `offset` se rechaza en el endpoint. Existe porque el aviso de
    profesor de primaria del BFF necesita «la docencia nueva» y la tabla
    legacy de la que la leía dejó de tener escritores (DT-148 A1).

    Remote=true usa el índice parcial core0044; título/empresa, los trigram
    core0045; `location` por `ix_offer_revisions_catalog_location` (core0057)."""
    join = ""
    where: list[str] = []
    params: dict = {}
    if q is not None and q.strip():
        # LIKE is indexable by pg_trgm; escape its metacharacters to retain
        # the existing literal substring contract. Lowering stays in Postgres.
        where.append(
            "(lower(coalesce(o.content->>'title', '')) LIKE lower(:q_pattern) "
            "OR lower(coalesce(o.content->>'company', '')) LIKE lower(:q_pattern))"
        )
        literal = (
            q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        params["q_pattern"] = "%" + literal + "%"
    names = [s.strip().lower() for s in (source or "").split(",") if s.strip()]
    if names:
        # El keyset global es óptimo sin filtro, pero con una fuente escasa hacía
        # un lookup aleatorio por cada vacante reciente hasta encontrarla
        # (71.748 encarnaciones para 11 filas en producción). Materializar primero
        # las encarnaciones de las fuentes pedidas permite usar sus índices y el
        # índice parcial de vacancies por primary; ordenar el subconjunto es barato.
        join = (
            "JOIN (WITH source_primary AS MATERIALIZED ("
            "  SELECT pi.id FROM sources ps "
            "  JOIN source_listings psl ON psl.source_id=ps.id "
            "  JOIN source_listing_incarnations pi ON pi.source_listing_id=psl.id "
            "  WHERE ps.name = ANY(:sources)"
            ") SELECT id FROM source_primary) matched_primary "
            "ON matched_primary.id=v.primary_incarnation_id "
        )
        params["sources"] = names
    if remote is not None:
        # ->> da 'true'/'false' o NULL; el cast a boolean respeta la igualdad
        # estricta (NULL jamás casa — tres estados honestos, no dos).
        # Literales de un bool ya validado, nunca texto del usuario. Así el
        # plan genérico también puede probar el predicado del índice parcial.
        where.append(
            "(o.content->>'remote')::boolean = " + ("true" if remote else "false")
        )
    _location_conditions(where, params, country=country, city=city)
    join += _classified_conditions(where, params, category=category, since=since)
    return join, where, params


def _classified_conditions(
    where: list[str], params: dict, *, category: str | None, since: datetime | None
) -> str:
    """Filtros derivados de la canónica: categoría y alta. Muta where/params.

    Devuelve el JOIN que la categoría necesita (vacío si no se pidió), con el
    mismo estilo mutador que `_location_conditions`.
    """
    join = ""
    if category is not None:
        # El texto clasificado se calcula UNA vez por fila; el CASE sólo lee su
        # alias (misma estructura que el `raw`/`feed` de las facetas).
        join = _category_join()
        category_case, category_params = sql_case("cat.search_text")
        where.append("(" + category_case + ") = :category")
        params.update(category_params)
        params["category"] = category
    if since is not None:
        where.append("v.created_at >= :since")
        params["since"] = since
    return join


def _like_literal(value: str) -> str:
    """Patrón LIKE que casa el valor como SUBCADENA LITERAL.

    `%`, `_` y `\\` del usuario se escapan: el contrato de estos filtros es
    «contiene este texto», no «este patrón». Mismo escapado que `q`.
    """
    literal = (
        value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return "%" + literal + "%"


def _location_conditions(where: list[str], params: dict, **values: str | None) -> None:
    """Condiciones substring ci sobre `location` (country y city comparten
    campo: el content no modela country estructurado). Muta where/params.

    DT-148 A18-01 (2026-10-21): esto era `position(lower(:x) in lower(...)) > 0`
    y el docstring de arriba decía, con razón, que «location conserva su coste
    por fila». Era tolerable mientras NADIE lo usaba: el BFF no exponía el
    filtro. Al sustituir el desplegable de cantones —que siempre acababa en
    501— por un campo de ubicación, pasó a ser alcanzable desde la interfaz, y
    medido en producción costaba **45-86 s** con doble Seq Scan sobre 227.053
    revisiones. `position()` NO lo puede servir un índice trgm; `LIKE` sí, que
    es justo por lo que `q` se escribió así (core0045). Con `core0057` el
    filtro usa el índice.
    """
    for pname, value in values.items():
        if value is not None and value.strip():
            where.append(
                f"lower(coalesce(o.content->>'location', '')) LIKE lower(:{pname})"
            )
            params[pname] = _like_literal(value)


_CODIGO_DE_IDIOMA = re.compile(r"[a-z]{2}(-[a-z]{2})?")


def _canonical_language(value) -> str | None:
    """`language` de la canónica, sólo si es utilizable.

    La canónica es JSONB escrito por productores heterogéneos: un valor que no
    sea una cadena NO puede tumbar la página entera del feed con un error de
    validación — el idioma es un indicador, no la identidad de la oferta. Un
    tipo inválido se sirve como ausente y el consumidor cae en su detección,
    que es exactamente el estado anterior a este campo."""
    if not isinstance(value, str):
        return None
    candidato = value.strip().lower()
    # M14/T11: además de ser cadena, tiene que PARECER un código de idioma.
    # La canónica la escriben productores heterogéneos y aquí llegaba tal cual:
    # una frase entera, un HTML o un `unknown` viajaban al consumidor como si
    # fueran el idioma de la oferta. Lo que no encaja se sirve como ausente,
    # que es el estado anterior a este campo y el consumidor ya sabe tratar.
    if not _CODIGO_DE_IDIOMA.fullmatch(candidato):
        return None
    return candidato


def _served_title_en(title_en: str | None, title: str) -> str | None:
    """Sólo una traducción que DICE algo: si el LLM devolvió el título tal
    cual (ya estaba en inglés), servirla haría que el consumidor la pintara
    como «traducido»."""
    if title_en and title_en != title.strip():
        return title_en
    return None


async def _vacancy_dtos(session, vacancy_ids) -> dict:
    """{vacancy_id: VacancyDTO} de vacantes ACTIVAS y presentables (con
    canónica vigente). Tres queries por LOTE, sea cual sea la página."""
    if not vacancy_ids:
        return {}
    ids = sorted(set(vacancy_ids), key=str)
    contents = (
        await session.execute(
            sa.text(
                # D10: la traducción viaja en el MISMO JOIN del contenido —
                # cero consultas extra por página— con la misma expresión de
                # clave que usa el descubrimiento (title_translation).
                "SELECT v.id, o.content, tt.title_en FROM vacancies v "
                "JOIN offer_revisions o ON o.id = v.current_offer_revision_id "
                "LEFT JOIN title_translations tt "
                f"  ON tt.title_key = {TITLE_KEY_SQL} "
                "WHERE v.id = ANY(:ids) "
                "AND v.archived_at IS NULL AND v.merged_into IS NULL"
            ),
            {"ids": ids},
        )
    ).all()
    primaries = {
        r.vid: r
        for r in (
            await session.execute(
                sa.text(
                    "SELECT v.id AS vid, s.name AS source, sl.external_id, "
                    "i.url, i.apply_url, i.first_seen_at, i.last_seen_at "
                    "FROM vacancies v "
                    "JOIN source_listing_incarnations i ON i.id = v.primary_incarnation_id "
                    "JOIN source_listings sl ON sl.id = i.source_listing_id "
                    "JOIN sources s ON s.id = sl.source_id "
                    "WHERE v.id = ANY(:ids)"
                ),
                {"ids": ids},
            )
        ).all()
    }
    listings: dict = {}
    for r in (
        await session.execute(
            sa.text(
                # external_id en TODOS los listings (P2 rev. externa): los
                # alias legacy no-primary tambien portan su MD5 accionable.
                "SELECT i.vacancy_id, s.name AS source, sl.external_id, "
                "i.url, i.apply_url "
                "FROM source_listing_incarnations i "
                "JOIN source_listings sl ON sl.id = i.source_listing_id "
                "JOIN sources s ON s.id = sl.source_id "
                "WHERE i.vacancy_id = ANY(:ids) AND i.ended_at IS NULL "
                "ORDER BY s.name, i.url"
            ),
            {"ids": ids},
        )
    ).all():
        listings.setdefault(r.vacancy_id, []).append(
            schemas.ListingDTO(
                source=r.source,
                external_id=r.external_id,
                url=r.url,
                apply_url=r.apply_url,
            )
        )
    from jobhunt_core.match_categories import classify

    out = {}
    for row in contents:
        c = row.content
        primary = primaries.get(row.id)
        title = c.get("title") or ""
        out[row.id] = schemas.VacancyDTO(
            id=row.id,
            title=title,
            title_en=_served_title_en(row.title_en, title),
            company=c.get("company"),
            description=c.get("description"),
            salary=c.get("salary"),
            tags=c.get("tags") or [],
            location=c.get("location"),
            remote=c.get("remote"),
            language=_canonical_language(c.get("language")),
            job_category=classify(c.get("title"), c.get("tags")),
            primary_listing=(
                schemas.PrimaryListingDTO(
                    source=primary.source,
                    external_id=primary.external_id,
                    url=primary.url,
                    apply_url=primary.apply_url,
                    first_seen_at=primary.first_seen_at,
                    last_seen_at=primary.last_seen_at,
                )
                if primary is not None
                else None
            ),
            listings=listings.get(row.id, []),
        )
    return out


@router.get(
    "/vacancies",
    response_model=schemas.VacanciesPageDTO,
    responses={304: {"description": "Not Modified"}},
)
async def list_vacancies(
    request: Request,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("vacancies:read")),
    limit: int = Query(20, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(None),
    offset: int | None = Query(None, ge=0, le=9223372036854775807),
    q: str | None = Query(None, max_length=200),
    source: str | None = Query(None, max_length=200),
    remote: bool | None = Query(None),
    country: str | None = Query(None, max_length=200),
    city: str | None = Query(None, max_length=200),
    category: str | None = Query(None, pattern=r"^(?:[A-M]|otros)$"),
    since: datetime | None = Query(None),
    exclude_dismissed_for: uuid.UUID | None = Query(None),
):
    """Feed/búsqueda de catálogo (C-API-R): corpus GLOBAL (cualquier credencial
    con vacancies:read; sin ownership) — solo vacantes ACTIVAS y presentables
    (archived_at IS NULL, merged_into IS NULL, con offer_revision canónica
    vigente). Orden DETERMINISTA (created_at DESC, id DESC) para keyset opaco
    base64(created_at|vacancy_id), apoyado en ix_vacancies_feed_keyset
    (core0012). ETag de la página; los límites de `limit` los declara Query
    (ge/le → OpenAPI). Con offset explícito se devuelve también total:
    página de IDs y recuento usan la misma sentencia; solo la página se hidrata.
    Cursor y offset son excluyentes. Sin offset se conserva el keyset anterior.

    `q` = búsqueda MÍNIMA y HONESTA: substring case-insensitive sobre
    title/company del content canónico; %/_/barra son literales, no comodines.
    yagni: el ranking SEMÁNTICO no entra aquí — vive en /profiles/{id}/matches
    (cota registrada en CONTRATOS_FASE_C C-API-R).

    COTA de `q`: core0045 indexa title/company mediante pg_trgm, sin incluir
    descripciones ni alterar la búsqueda literal. Consultas muy cortas o muy
    frecuentes pueden seguir requiriendo un barrido: no se promete coste
    constante ni ranking semántico. El plan de la consulta manda.

    FILTROS ESTRUCTURADOS (cierre de cota C-API-R — semántica y cotas
    restantes en `_catalog_filter_sql`): `source` (CSV ci, primary listing),
    `remote` (igualdad, NULL no casa), `country`/`city` (substring ci sobre
    location), `category` (taxonomía de match_categories, la misma de las
    facetas) y `since` (alta de la vacante, para pedir sólo lo nuevo). El keyset (created_at, id) es independiente de los filtros: el
    WHERE solo estrecha filas y el orden no cambia, así que el cursor sigue
    siendo estable bajo el MISMO juego de filtros página a página."""
    if offset is not None and cursor is not None:
        raise ApiError(400, "invalid_pagination", "offset y cursor son excluyentes")
    if category is not None and offset is not None:
        # El recuento de un feed CLASIFICADO tiene que clasificar todas las
        # filas que casan, así que crece con el corpus; el keyset para al
        # llenar la página. Medido sobre 19.575 activas: página de 21 en
        # 0,015-0,057 s y de 101 en 0,39-0,42 s, frente a 1,56-1,60 s para el
        # recuento. No se promete un total que no está indexado (DT-148 A1).
        raise ApiError(
            400,
            "invalid_pagination",
            "category no admite offset: usa cursor (el total de un feed "
            "clasificado no está indexado)",
        )
    cur = decode_vacancy_cursor(cursor) if cursor else None
    join_sql, where, params = _catalog_filter_sql(
        q, source, remote, country, city, category, since
    )
    where = ["v.archived_at IS NULL", "v.merged_into IS NULL"] + where
    if exclude_dismissed_for is not None:
        # El catálogo es global y no sabe de perfiles; sin esto, una oferta que
        # el usuario descartó seguiría en sus ventanas de bolsas y búsqueda
        # (#102). El perfil tiene que ser del consumidor: 404 si no, como en
        # el feed, para no confirmar perfiles ajenos.
        owner = await session.scalar(
            sa.text("SELECT consumer_id FROM profiles WHERE id = :pid"),
            {"pid": exclude_dismissed_for},
        )
        if owner is None or owner != principal.consumer_id:
            raise error_404("perfil")
        where.append(
            "NOT EXISTS (SELECT 1 FROM profile_vacancy_state ds "
            "WHERE ds.profile_id = :dismissed_for AND ds.vacancy_id = v.id "
            "AND ds.dismissed_at IS NOT NULL)"
        )
        params["dismissed_for"] = exclude_dismissed_for
    # Se pide UNA fila de más (limit+1) SOLO para saber si hay página siguiente
    # (P2 rev. externa C-API-R): emitir cursor cuando len(rows)==limit mentía en
    # el múltiplo exacto (justo `limit` filas ⇒ cursor pero la página siguiente
    # está vacía). La fila extra se descarta de `items`; solo decide has_more.
    params["lim"] = limit + 1
    if cur is not None:
        where.append("(v.created_at < :cts OR (v.created_at = :cts AND v.id < :cid))")
        params["cts"], params["cid"] = cur
    filtered_sql = (
        "SELECT v.id, v.created_at FROM vacancies v "
        "JOIN offer_revisions o ON o.id = v.current_offer_revision_id "
        + join_sql
        + "WHERE "
        + " AND ".join(where)
    )
    total = None
    if offset is not None:
        # El BFF ya exige total + offset. IDs y recuento comparten UNA sentencia
        # (mismo snapshot); no descargar/hidratar el corpus para contarlo.
        # LEFT JOIN conserva total incluso si offset >= total o no hay resultados.
        params["off"] = offset
        rows = (
            await session.execute(
                sa.text(
                    "WITH filtered AS MATERIALIZED (" + filtered_sql + "), "
                    "page AS (SELECT id, created_at FROM filtered "
                    "ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off) "
                    "SELECT page.id, page.created_at, totals.total "
                    "FROM (SELECT count(*) AS total FROM filtered) totals "
                    "LEFT JOIN page ON true ORDER BY page.created_at DESC, page.id DESC"
                ),
                params,
            )
        ).all()
        total = rows[0].total
        rows = [row for row in rows if row.id is not None]
    else:
        rows = (
            await session.execute(
                sa.text(
                    filtered_sql + " ORDER BY v.created_at DESC, v.id DESC LIMIT :lim"
                ),
                params,
            )
        ).all()
    # Solo las primeras `limit` filas son la página; la (limit+1)-ésima —si
    # existe— únicamente prueba que hay más, y NO se serializa.
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    # _vacancy_dtos re-filtra por presentabilidad: el JOIN de arriba ya lo
    # garantiza, pero el guard `if r.id in dtos` tolera un archivado a mitad de
    # request (rarísimo) — misma disciplina que el feed de matches.
    dtos = await _vacancy_dtos(session, [r.id for r in page_rows])
    items = [dtos[r.id] for r in page_rows if r.id in dtos]
    # El cursor apunta a la ÚLTIMA fila devuelta (keyset), y solo si hay una
    # fila más allá de ella (has_more) — nunca en el múltiplo exacto.
    next_cur = (
        (page_rows[-1].created_at, page_rows[-1].id) if has_more and page_rows else None
    )
    page = schemas.VacanciesPageDTO(
        items=items,
        next_cursor=encode_vacancy_cursor(*next_cur) if next_cur else None,
        total=total,
    )
    # El keyset conserva su representación anterior para clientes ya desplegados.
    body = page.model_dump(mode="json")
    if offset is None:
        body.pop("total")
    return _with_etag(request, body)


@router.get(
    "/vacancies/{vacancy_id}",
    response_model=schemas.VacancyDTO,
    responses={304: {"description": "Not Modified"}},
)
async def get_vacancy(
    vacancy_id: uuid.UUID,
    request: Request,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("vacancies:read")),
):
    """Corpus GLOBAL (§2): cualquier credencial con vacancies:read; sin
    ownership por consumidor. Solo vacantes ACTIVAS y presentables."""
    dtos = await _vacancy_dtos(session, [vacancy_id])
    dto = dtos.get(vacancy_id)
    if dto is None:
        raise error_404("vacante")
    return _with_etag(request, dto.model_dump(mode="json"))


# OWNERSHIP EN SQL y en UNA sola sentencia (rev. A-09 #1): el filtro por
# consumer_id va en la query (§2) y la identidad + revisión vigente salen del
# MISMO snapshot — sin ventana TOCTOU entre comprobación y contenido.
# Cross-tenant y ausente son INDISTINGUIBLES: None → 404 (no revelar).
_PROFILE_SELECT = (
    "SELECT p.id, p.external_ref, p.created_at, "
    "pr.content, pr.content_hash, pr.text_hash "
    "FROM profiles p "
    "LEFT JOIN (SELECT DISTINCT ON (a.profile_id) a.profile_id, "
    "           r.content, r.content_hash, r.text_hash "
    "           FROM profile_revision_activations a "
    "           JOIN profile_revisions r ON r.id = a.revision_id "
    "           WHERE a.profile_id = :pid "
    "           ORDER BY a.profile_id, a.seq DESC) pr "
    "  ON pr.profile_id = p.id "
    "WHERE p.id = :pid AND p.consumer_id = :cid"
)


async def _profile_dto(session, profile_id, consumer_id) -> schemas.ProfileDTO | None:
    """Identidad + revisión VIGENTE del perfil PROPIO del tenant, en UNA
    sentencia. None si cross-tenant o ausente. Compartido por el GET y por el
    PUT (la representación cuyo ETag firma la precondición If-Match)."""
    row = (
        await session.execute(
            sa.text(_PROFILE_SELECT), {"pid": profile_id, "cid": consumer_id}
        )
    ).one_or_none()
    if row is None:
        return None
    return schemas.ProfileDTO(
        id=row.id,
        external_ref=row.external_ref,
        created_at=row.created_at,
        current_revision=(
            schemas.ProfileRevisionDTO(
                content=row.content,
                content_hash=row.content_hash,
                text_hash=row.text_hash,
            )
            if row.content_hash is not None
            else None
        ),
    )


@router.post(
    "/profiles",
    response_model=schemas.ProfileEnrollmentDTO,
    responses={409: {"model": schemas.ErrorDTO}},
)
async def enroll_profile(
    body: schemas.ProfileEnrollmentWriteDTO,
    request: Request,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """Ensure one tenant-owned profile identity for native snapshot delivery."""
    idem_key = request.headers.get("idempotency-key")
    if idem_key is None:
        raise ApiError(
            400,
            "idempotency_key_required",
            "la provisión exige Idempotency-Key",
        )
    ensure_text_storable(body.external_ref, "external_ref", code="invalid_request")
    values = body.model_dump(mode="json")
    req_hash = hashlib.sha256(
        json.dumps(values, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()

    async def handler():
        try:
            profile_id = await profiles.upsert_profile(
                session, principal.consumer_id, body.external_ref
            )
        except ProfileErasedError as exc:
            raise ApiError(
                409,
                "profile_erased",
                "la identidad fue borrada y no puede recrearse",
            ) from exc
        return 200, {
            "profile_id": str(profile_id),
            "external_ref": body.external_ref,
        }

    status, payload = await run_idempotent(
        session, principal, "POST /v1/profiles", req_hash, idem_key, handler
    )
    return Response(
        content=json.dumps(payload, sort_keys=True, ensure_ascii=False),
        media_type="application/json",
        status_code=status,
    )


@router.get(
    "/profiles/{profile_id}",
    response_model=schemas.ProfileDTO,
    responses={304: {"description": "Not Modified"}},
)
async def get_profile(
    profile_id: uuid.UUID,
    request: Request,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:read")),
):
    dto = await _profile_dto(session, profile_id, principal.consumer_id)
    if dto is None:
        raise error_404("perfil")
    return _with_etag(request, dto.model_dump(mode="json"))


@router.put(
    "/profiles/{profile_id}",
    response_model=schemas.ProfileDTO,
    responses={409: {"model": schemas.ErrorDTO}, 412: {"model": schemas.ErrorDTO}},
)
async def put_profile(
    profile_id: uuid.UUID,
    request: Request,
    body: schemas.ProfileWriteDTO,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """CV push del portfolio (C-3, C-API-W): escritura MÍNIMA del perfil PROPIO
    del tenant.

    - Ownership por tenant: cross-tenant/ausente → 404 (como el GET; no revela
      existencia). El chequeo va bajo el LOCK del perfil (FOR UPDATE) para
      cerrar el TOCTOU entre la precondición y la escritura.
    - Precondición optimista If-Match → 412 si el ETag no coincide con la
      representación ACTUAL (ausencia del header ⇒ sin precondición).
    - Idempotencia por header Idempotency-Key (api/idempotency): reintento con
      MISMA key y MISMO cuerpo devuelve la respuesta guardada sin re-ejecutar;
      misma key con cuerpo distinto → 409.
    - Reutiliza profiles.save_profile_revision (revisión INMUTABLE + activación,
      idempotente por content_hash: re-PUT del mismo CV no crea revisión nueva).
      Devuelve la representación nueva con su ETag."""
    idem_key = request.headers.get("idempotency-key")
    route = f"PUT {request.url.path}"
    # G7-P3-1: frontera ANTES de reservar la idempotencia — el CV entero va a
    # un CAST(:content AS jsonb) en `profiles.save_profile_revision`. Se mira
    # el volcado PYTHON, no el de mode="json": pydantic serializa los floats
    # no finitos a `null` y el guard no llegaría a verlos.
    ensure_json_storable(body.model_dump())
    req_hash = hashlib.sha256(
        json.dumps(
            body.model_dump(mode="json"), sort_keys=True, ensure_ascii=False
        ).encode()
    ).hexdigest()

    async def handler():
        # Lock + ownership en la MISMA sentencia (disciplina de A-07:
        # perfil→estado). save_profile_revision re-toma este mismo FOR UPDATE
        # (re-entrante en la transacción): sin carrera con otro escritor.
        owner = (
            await session.execute(
                sa.text("SELECT consumer_id FROM profiles WHERE id = :pid FOR UPDATE"),
                {"pid": profile_id},
            )
        ).scalar_one_or_none()
        if owner is None or owner != principal.consumer_id:
            raise error_404("perfil")
        current = await _profile_dto(session, profile_id, principal.consumer_id)
        if await session.scalar(
            sa.text("SELECT projection_version FROM profiles WHERE id=:p"),
            {"p": profile_id},
        ):
            # A delayed legacy API writer cannot replace the versioned source.
            raise ApiError(
                409,
                "profile_source_authority",
                "perfil gestionado por snapshots versionados",
            )
        if_match = request.headers.get("if-match")
        if if_match is not None and not _if_match_matches(
            if_match, _etag_of(current.model_dump(mode="json"))
        ):
            # If-Match (RFC 9110 §13.1.1): comparación FUERTE con el ETag
            # ACTUAL (1ª rev.); `*` exige existencia (ya garantizada). Un
            # validador débil (W/) nunca satisface la precondición.
            raise ApiError(
                412,
                "precondition_failed",
                "If-Match no coincide con el ETag actual del perfil",
            )
        # Preservar-si-omitido (Fase 2, mismo invariante que la defensa
        # TOAST del proyector): los campos que el cliente NO envió se
        # completan desde la revisión vigente en vez de degradar a su
        # default — un PUT parcial jamás vacía una preferencia conocida.
        # Bajo el MISMO FOR UPDATE de arriba: sin carrera con otro escritor.
        contenido = body.model_dump()
        vigente = await profiles.current_revision(session, profile_id)
        if vigente is not None:
            for campo in profiles.CONTENT_FIELDS:
                if campo not in body.model_fields_set:
                    contenido[campo] = vigente.content.get(campo)
        # P2 revisión 2026-09-03: el rango salarial se valida sobre el
        # contenido FINAL COMBINADO — un PUT parcial que solo trae salary_max
        # puede formar un rango inválido con el salary_min preservado.
        smin, smax = contenido.get("salary_min"), contenido.get("salary_max")
        if smin is not None and smax is not None and smin > smax:
            raise ApiError(
                400,
                "invalid_salary_range",
                f"salary_min ({smin}) > salary_max ({smax}) en el contenido resultante",
            )
        rid = await profiles.save_profile_revision(session, profile_id, contenido)
        if rid is None:
            raise ApiError(
                400,
                "empty_profile",
                "el CV no tiene texto embebible (title/cv_text/skills)",
            )
        new = await _profile_dto(session, profile_id, principal.consumer_id)
        return 200, new.model_dump(mode="json")

    status, payload = await run_idempotent(
        session, principal, route, req_hash, idem_key, handler, profile_id=profile_id
    )
    return Response(
        # G7-P3-2: `sort_keys` — era el ÚNICO endpoint que no canonicalizaba.
        # En la 1ª ejecución `payload` es el dict de `ProfileDTO.model_dump()`
        # (orden de declaración); en el REPLAY es `row.response["body"]` leído
        # de una columna JSONB, que NO conserva el orden de claves (las
        # reordena por longitud y bytes). Misma Idempotency-Key, mismo
        # request_hash, cuerpos DISTINTOS — y el ETag no cambia (`_etag_of` sí
        # ordena), así que un cliente que valide el cuerpo contra el ETag, o
        # que cachee por hash del cuerpo, veía una incoherencia. El replay
        # idempotente es byte a byte por contrato (Decisión 1), como en los
        # cuatro endpoints de C-4 (`json_response`, v1_applications.py).
        content=json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str),
        media_type="application/json",
        status_code=status,
        headers={"ETag": _etag_of(payload)},
    )


# COTA C-API-W (registrada): NO se implementa `POST /v1/applications` ni la
# transición de estado de candidatura. El DoD sólo exige el PUT perfil (CV push
# de C-3); C-4 migra los durables de candidaturas por MIGRACIÓN directa
# (ensayada sobre copia del NAS), no vía este /v1. Si C-4 decidiera necesitar la
# escritura HTTP de candidaturas, se añade aquí reutilizando run_idempotent
# (mismo candado) + scope nuevo `applications:write`. Diferido a C-4.
@router.delete("/profile-erasures/by-user/{user_id}")
async def erase_unlinked_swissjob_user(
    user_id: uuid.UUID,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    # This external-reference convention belongs ONLY to SwissJob, not Portfolio.
    consumer = await session.scalar(
        sa.text("SELECT name FROM consumers WHERE id=:cid"),
        {"cid": principal.consumer_id},
    )
    if consumer != "swissjob-shadow":
        raise error_404("perfil")
    from jobhunt_core.erasure import erase_external_identity

    receipt = await erase_external_identity(
        session, principal.consumer_id, str(user_id)
    )
    await session.commit()
    return {
        **receipt,
        "status": "erased",
        "scope": "core_live_database",
        "backup_erasure": "not_confirmed",
    }


@router.get("/profile-erasures")
async def list_profile_erasures(
    after: uuid.UUID | None = None,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """Owned minimal receipts for BFF copies and restore reconciliation."""
    rows = (
        (
            await session.execute(
                sa.text(
                    "SELECT profile_id, external_ref, erased_at FROM profile_erasure_receipts "
                    "WHERE consumer_id=:cid AND (CAST(:after AS uuid) IS NULL OR profile_id>CAST(:after AS uuid)) "
                    "ORDER BY profile_id LIMIT 100"
                ),
                {"cid": principal.consumer_id, "after": after},
            )
        )
        .mappings()
        .all()
    )
    consumer = await session.scalar(
        sa.text("SELECT name FROM consumers WHERE id=:cid"),
        {"cid": principal.consumer_id},
    )
    return {
        "consumer": consumer,
        "items": [dict(r) for r in rows],
        "next_cursor": str(rows[-1]["profile_id"]) if len(rows) == 100 else None,
    }


@router.post("/profile-erasures/{profile_id}/acks/{replica_id}", status_code=204)
async def acknowledge_profile_erasure(
    profile_id: uuid.UUID,
    replica_id: str,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    # D3 (2026-11-26): `swissjob-cdc` era la copia de la CDC sombra y se retiró
    # con ella. Su ack histórico sigue en la tabla (el CHECK de core0046 lo
    # admite); uno nuevo es una réplica que ya no existe.
    if replica_id != "swissjob-live":
        raise ApiError(400, "invalid_replica", "réplica desconocida")
    receipt = await session.scalar(
        sa.text(
            "SELECT 1 FROM profile_erasure_receipts r JOIN consumers c ON c.id=r.consumer_id "
            "WHERE r.consumer_id=:cid AND r.profile_id=:pid AND c.name='swissjob-shadow'"
        ),
        {"cid": principal.consumer_id, "pid": profile_id},
    )
    if not receipt:
        raise error_404("recibo")
    await session.execute(
        sa.text(
            "INSERT INTO profile_erasure_acks(profile_id,replica_id) VALUES(:pid,:replica) "
            "ON CONFLICT DO NOTHING"
        ),
        {"pid": profile_id, "replica": replica_id},
    )
    await session.commit()
    return Response(status_code=204)


@router.delete("/profiles/{profile_id}")
async def erase_profile(
    profile_id: uuid.UUID,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """Idempotent live erasure; only a durable owned receipt confirms it."""
    from jobhunt_core.erasure import erase_owned_profile

    receipt = await erase_owned_profile(session, principal.consumer_id, profile_id)
    if receipt is None:
        raise error_404("perfil")
    await session.commit()
    return {
        **receipt,
        "status": "erased",
        "scope": "core_live_database",
        "backup_erasure": "not_confirmed",
    }


@router.put("/profiles/{profile_id}/exclusions", response_model=schemas.ExclusionsDTO)
async def put_profile_exclusions(
    profile_id: uuid.UUID,
    body: schemas.ExclusionsWriteDTO,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("profiles:write")),
):
    """Versioned full snapshot: stale delivery cannot restore an older rule.

    Profile lock covers ownership, version check, rules and ACK snapshot.
    Duplicate versions must describe exactly the same normalized rules.
    """
    owner = (
        await session.execute(
            sa.text(
                "SELECT consumer_id, exclusions_version FROM profiles "
                "WHERE id = :pid FOR UPDATE"
            ),
            {"pid": profile_id},
        )
    ).one_or_none()
    if owner is None or str(owner.consumer_id) != str(principal.consumer_id):
        raise ApiError(404, "not_found", "perfil no encontrado")
    version = owner.exclusions_version
    if body.version >= version:
        requested = sorted(set((e.kind, e.pattern.strip()) for e in body.exclusions))
        if body.version == version:
            current = (
                await session.execute(
                    sa.text(
                        "SELECT kind, pattern FROM profile_exclusions "
                        "WHERE profile_id = :p ORDER BY kind, pattern"
                    ),
                    {"p": profile_id},
                )
            ).all()
            # Database collation need not match Python ordering: rules form a set.
            if set(requested) != {(r.kind, r.pattern) for r in current}:
                raise ApiError(
                    409,
                    "exclusion_version_conflict",
                    "misma version con contenido diferente",
                )
        else:
            try:
                await matching.declare_profile_exclusions(
                    session,
                    profile_id,
                    [{"kind": k, "pattern": p} for k, p in requested],
                )
            except ValueError as exc:
                raise ApiError(400, "invalid_exclusion", str(exc)) from exc
            await session.execute(
                sa.text("UPDATE profiles SET exclusions_version = :v WHERE id = :p"),
                {"v": body.version, "p": profile_id},
            )
            version = body.version
    rows = (
        await session.execute(
            sa.text(
                "SELECT kind, pattern FROM profile_exclusions "
                "WHERE profile_id = :p ORDER BY kind, pattern"
            ),
            {"p": profile_id},
        )
    ).all()
    result = schemas.ExclusionsDTO(
        version=version,
        exclusions=[schemas.ExclusionDTO(kind=r.kind, pattern=r.pattern) for r in rows],
    )
    await session.commit()
    return result


@router.get(
    "/profiles/{profile_id}/matches/version", response_model=schemas.MatchesVersionDTO
)
async def get_matches_version(
    profile_id: uuid.UUID,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("matches:read")),
):
    """Versión del feed SIN servirlo. Ver `matching.feed_version_sql`.

    Misma regla de tenencia que el feed: 404 indistinguible para ausente y
    cross-tenant, y el filtro por consumer va TAMBIÉN en el SQL."""
    owner = (
        await session.execute(
            sa.text("SELECT consumer_id FROM profiles WHERE id = :pid"),
            {"pid": profile_id},
        )
    ).scalar_one_or_none()
    if owner is None or owner != principal.consumer_id:
        raise error_404("perfil")
    version, total = await matching.feed_version(
        session, profile_id, consumer_id=principal.consumer_id
    )
    return schemas.MatchesVersionDTO(version=version, total=total)


@router.get(
    "/profiles/{profile_id}/matches/facets",
    response_model=schemas.MatchFacetsDTO,
)
async def get_match_facets(
    profile_id: uuid.UUID,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("matches:read")),
    q: str | None = Query(None, max_length=200),
):
    owner = (
        await session.execute(
            sa.text("SELECT consumer_id FROM profiles WHERE id = :pid"),
            {"pid": profile_id},
        )
    ).scalar_one_or_none()
    if owner is None or owner != principal.consumer_id:
        raise error_404("perfil")
    aggregate = await matching.feed_facets(
        session, profile_id, consumer_id=principal.consumer_id, q=q
    )
    return schemas.MatchFacetsDTO(**aggregate)


@router.get(
    "/profiles/{profile_id}/matches",
    response_model=schemas.MatchesPageDTO,
    responses={304: {"description": "Not Modified"}},
)
async def get_matches(
    profile_id: uuid.UUID,
    request: Request,
    session=Depends(get_session),
    principal: Principal = Depends(require_scope("matches:read")),
    limit: int = Query(20, ge=1, le=MAX_PAGE_LIMIT),
    cursor: str | None = Query(None),
    category: str | None = Query(None, pattern=r"^(?:[A-M]|otros|__watchlist)$"),
    q: str | None = Query(None, max_length=200),
):
    """Feed del perfil (§2/A-08): excluye dismissed y no-activas; orden
    score_final DESC; keyset opaco base64(score_final|vacancy_id). ETag de la
    página (rev. A-09 #2). Los límites del `limit` los declara Query (ge/le →
    OpenAPI) y el sobre lo pone el handler de validación.

    `q` (#101): subcadena sobre título y empresa, como en el catálogo. Con
    búsqueda la página sale del camino de las facetas (`feed_category`), que
    trae su propio total; sin ella, nada cambia."""
    # 404 para cross-tenant/ausente (indistinguibles); además el feed filtra
    # el tenant EN SQL (rev. A-09 #1) — una reasignación entre esta lectura y
    # la página jamás filtra filas ajenas (solo degradaría a página vacía).
    owner = (
        await session.execute(
            sa.text("SELECT consumer_id FROM profiles WHERE id = :pid"),
            {"pid": profile_id},
        )
    ).scalar_one_or_none()
    if owner is None or owner != principal.consumer_id:
        raise error_404("perfil")

    cur = decode_cursor(cursor) if cursor else None
    category_total = None
    searching = q is not None and q.strip() != ""
    if category is None and not searching:
        rows, next_cur = await matching.feed(
            session,
            profile_id,
            limit=limit,
            cursor=cur,
            consumer_id=principal.consumer_id,
        )
    else:
        rows, next_cur, category_total = await matching.feed_category(
            session,
            profile_id,
            category,
            limit=limit,
            cursor=cur,
            consumer_id=principal.consumer_id,
            q=q if searching else None,
        )
    eval_ids = [r.eval_id for r in rows]
    evals = (
        {
            e.id: e
            for e in (
                await session.execute(
                    sa.text(
                        "SELECT e.id, e.eval_key, e.explanation, "
                        "m.name AS model_name, m.version AS model_version, "
                        "p.name AS policy_name, p.prompt_version "
                        "FROM match_evaluations e "
                        "JOIN embedding_models m ON m.id = e.model_id "
                        "JOIN scoring_policies p ON p.id = e.scoring_policy_id "
                        "WHERE e.id = ANY(:ids) AND e.profile_id = :pid"
                    ),
                    {"ids": eval_ids, "pid": profile_id},
                )
            ).all()
        }
        if eval_ids
        else {}
    )
    vacancies = await _vacancy_dtos(session, [r.vacancy_id for r in rows])

    items = []
    for r in rows:
        vac = vacancies.get(r.vacancy_id)
        ev = evals.get(r.eval_id)
        if vac is None or ev is None:
            continue  # despresentable a mitad de página (rarísimo): se omite
        items.append(
            schemas.MatchDTO(
                vacancy=vac,
                evaluation=schemas.EvaluationDTO(
                    eval_key=ev.eval_key,
                    model=schemas.ModelRefDTO(
                        name=ev.model_name, version=ev.model_version
                    ),
                    policy=schemas.PolicyRefDTO(
                        name=ev.policy_name, prompt_version=ev.prompt_version
                    ),
                    score_final=float(r.score_final),
                    scores=r.scores,
                    explanation=ev.explanation,
                ),
                state=schemas.MatchStateDTO(
                    saved=r.saved_at is not None,
                    dismissed=False,  # el feed EXCLUYE dismissed por contrato
                    feedback=r.feedback,
                    notes=r.notes,
                ),
            )
        )
    page = schemas.MatchesPageDTO(
        items=items,
        next_cursor=encode_cursor(*next_cur) if next_cur else None,
        # Sólo en la PRIMERA página: es lo que el consumidor necesita para
        # paginar, y contar en cada página pagaría el recuento N veces sin
        # que nadie lo lea. El tenant se filtra también aquí, en SQL.
        total=(
            (
                category_total
                if category is not None or searching
                else await matching.feed_total(
                    session, profile_id, consumer_id=principal.consumer_id
                )
            )
            if cur is None
            else None
        ),
    )
    # ETag también en el feed (rev. A-09 #2): la página es una representación.
    return _with_etag(request, page.model_dump(mode="json"))
