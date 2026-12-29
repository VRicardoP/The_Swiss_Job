"""Matching determinista por embeddings (A-08, ADR-03 + CONTRATOS §1).

- `match_evaluations` = APPEND-ONLY con los componentes como COLUMNAS y
  `eval_key` DETERMINISTA (hash de offer_revision + profile_revision + model +
  policy): re-evaluar los MISMOS componentes no duplica —
  UNIQUE(profile_id, vacancy_id, eval_key) + DO NOTHING ("reintento no
  duplica"). Sin feedback aquí (ADR-03).
- `profile_vacancy_state` = estado ESTABLE por (perfil, vacante): el matching
  solo mueve `current_eval_id` (FK compuesta, RESTRICT) y `updated_at` —
  JAMÁS pisa feedback/dismissed_at/saved_at/notes.
- Feed (DoD): evaluación VIGENTE (current_eval_id) + no-dismissed + vacante
  ACTIVA, keyset por (score_final DESC, vacancy_id ASC).
- score_final en Fase A: similitud coseno (pgvector `<=>`, HNSW del modelo)
  escalada a 0..100 con 2 decimales (NUMERIC(6,2) del contrato). Otra forma de
  puntuar sería otra POLÍTICA VERSIONADA (`weights` en scoring_policies).
"""

import hashlib
import json
import logging
import uuid

import sqlalchemy as sa

logger = logging.getLogger(__name__)


# Único tamaño del conjunto canónico. El feed no puede depender de si la
# evaluación la inició Celery o la recuperación del proyector.
CANONICAL_EVAL_LIMIT = 1800


# Tope de tuplas del scan ITERATIVO del HNSW (rev. A-08 #2): strict_order
# sigue escaneando hasta llenar el LIMIT tras el filtro, acotado por esto.
MAX_SCAN_TUPLES = 20000

# Namespace DETERMINISTA de los eventos de integración (ADR-05: event_id =
# uuid5(ns, type || ':' || clave-natural); para match.evaluated → eval_key).
EVENTS_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "jobhunt-core/integration-events")


def event_id_for(event_type: str, natural_key: str) -> uuid.UUID:
    return uuid.uuid5(EVENTS_NAMESPACE, f"{event_type}:{natural_key}")


# SQL de candidatos (module-level: los tests lo EXPLAINean tal cual).
CANDIDATES_SQL = (
    "SELECT v.id AS vacancy_id, "
    "v.current_offer_revision_id AS offer_revision_id, "
    "1 - (oe.vector <=> CAST(:vec AS vector)) AS sim "
    "FROM vacancies v "
    "JOIN offer_revisions orv ON orv.id = v.current_offer_revision_id "
    "JOIN offer_embeddings oe "
    "  ON oe.text_hash = orv.text_hash AND oe.model_id = :mid "
    "WHERE v.archived_at IS NULL AND v.merged_into IS NULL "
    "ORDER BY oe.vector <=> CAST(:vec AS vector) "
    "LIMIT :k"
)


def eval_key(offer_revision_id, profile_revision_id, model_id, policy_id) -> str:
    """Clave DETERMINISTA de la evaluación: mismos componentes ⇒ misma clave
    ⇒ una sola fila append-only (idempotencia por contrato)."""
    raw = f"{offer_revision_id}|{profile_revision_id}|{model_id}|{policy_id}"
    return hashlib.sha256(raw.encode()).hexdigest()


async def ensure_policy(
    session,
    name: str,
    prompt_version: str,
    weights: dict | None = None,
    active: bool | None = True,
) -> uuid.UUID:
    """Alta idempotente de la política (UNIQUE(name, prompt_version)). Como
    register_model: la fila existente se relee bajo lock y `active` se
    ACTUALIZA al re-declarar (declaración operativa); weights solo al crear
    (una política versionada no muta — otra versión = otra fila).

    `active=None` (P1-D): asegura la FILA sin tocar la activación — si se
    crea, nace inactiva. Es el modo del bootstrap de despliegue: un redeploy
    no puede cambiar la canonicidad en silencio; la activación solo la mueve
    declare_active_policies, explícita y atómicamente."""
    await session.execute(
        sa.text(
            "INSERT INTO scoring_policies (id, name, prompt_version, weights, active) "
            "VALUES (:id, :name, :ver, CAST(:w AS jsonb), :active) "
            "ON CONFLICT (name, prompt_version) DO NOTHING"
        ),
        {
            "id": uuid.uuid4(),
            "name": name,
            "ver": prompt_version,
            "w": json.dumps(weights or {}),
            "active": bool(active),
        },
    )
    row = (
        await session.execute(
            sa.text(
                "SELECT id, active, weights FROM scoring_policies "
                "WHERE name = :name AND prompt_version = :ver FOR UPDATE"
            ),
            {"name": name, "ver": prompt_version},
        )
    ).one()
    requested_weights = weights or {}
    if row.weights != requested_weights:
        raise ValueError(
            f"policy {name}@{prompt_version}: weights distintos para la misma versión"
        )
    if active is not None and row.active != active:
        await session.execute(
            sa.text("UPDATE scoring_policies SET active = :a WHERE id = :id"),
            {"a": active, "id": row.id},
        )
    return row.id


# Algoritmos que esta versión sabe evaluar. Las filas históricas de las políticas
# retiradas (híbridas RRF, rerank y cross-encoder; DT-151 R-15) siguen en
# `scoring_policies` con sus evaluaciones, pero ni se evalúan ni se activan.
#
# Quien añada uno: su score debe ser ABSOLUTO POR PAREJA, es decir, depender
# sólo de (revisión de perfil, revisión de oferta, modelo, receta). `eval_key` no
# lleva la generación del corpus, así que un score relativo al lote dejaría en el
# feed una mezcla de generaciones que ninguna ejecución produjo.
SUPPORTED_ALGORITHMS = frozenset({"cosine"})


def _algorithm_of(policy_weights: dict) -> str:
    return policy_weights.get("algorithm", "cosine")


# Catálogo de políticas conocidas (P1-D): las FILAS que todo entorno debe
# tener, con sus recetas canónicas. El bootstrap las asegura sin tocar la
# activación; qué está activo lo decide SOLO declare_active_policies.
POLICY_CATALOG = (("cosine-baseline", "v1", {}),)


async def bootstrap_policy_catalog(session) -> dict:
    """Asegura las filas del catálogo SIN tocar la activación (P1-D).

    Es lo único que un despliegue normal puede hacer con las políticas:
    re-ejecutarlo N veces preserva el conjunto activo que hubiera (pre o post
    promoción, o tras rollback). Devuelve {(name, version): id}."""
    ids = {}
    for name, ver, w in POLICY_CATALOG:
        ids[(name, ver)] = await ensure_policy(
            session, name, ver, weights=w, active=None
        )
    return ids


async def declare_active_policies(session, policy_ids) -> None:
    """Declara el conjunto EXACTO de políticas activas (P1-D, revisión externa
    2026-09-02): autoridad ÚNICA sobre la canonicidad.

    El bootstrap define filas inmutables; ESTA función —y solo esta— cambia la
    activación. Un despliegue normal no la invoca y por tanto no puede cambiar
    la canonicidad en silencio; promoción y rollback la invocan explícitamente
    con el conjunto completo deseado.

    Un solo UPDATE sobre TODAS las filas: (a) el flip es atómico — no existe
    ningún estado intermedio con el conjunto a medias; (b) toma lock de fila
    sobre la canónica saliente, con lo que se serializa contra la valla
    FOR SHARE de evaluate_profile (P1-C): o el movimiento de feed en vuelo
    termina antes del flip, o ve el canónico nuevo y se aborta.

    Declarar un id inexistente es error (y aborta la transacción): un conjunto
    activo que no coincide EXACTAMENTE con lo declarado no debe cometerse.
    """
    ids = sorted({str(x) for x in policy_ids})
    if not ids:
        raise ValueError("el conjunto activo declarado no puede ser vacío")
    filas = (
        await session.execute(
            sa.text(
                "UPDATE scoring_policies "
                "SET active = (id = ANY(CAST(:ids AS uuid[]))) "
                "RETURNING id, active"
            ),
            {"ids": ids},
        )
    ).all()
    activas = sorted(str(r.id) for r in filas if r.active)
    if activas != ids:
        raise ValueError(
            "declaración de políticas activas no satisfecha: "
            f"pedidas {ids}, activas {activas} — ids inexistentes o duplicados"
        )
    # Una fila activa que el binario no sabe evaluar haría fallar cada ciclo de
    # matching; y si fuera la canónica, dejaría el feed sin quien lo mueva.
    unsupported = [
        f"{r.name}:{r.prompt_version} (algorithm={_algorithm_of(r.weights)!r})"
        for r in (
            await session.execute(
                sa.text(
                    "SELECT name, prompt_version, weights FROM scoring_policies "
                    "WHERE active ORDER BY name, prompt_version"
                )
            )
        ).all()
        if _algorithm_of(r.weights) not in SUPPORTED_ALGORITHMS
    ]
    if unsupported:
        raise ValueError(f"algoritmo de matching no soportado: {unsupported}")


# Corpus ELEGIBLE de un modelo: vacantes vivas cuya revisión canónica está embebida para él. El
# fragmento es la fuente ÚNICA que comparten la evaluación y la señal de recuperación del proyector.
ELIGIBLE_CORPUS_FROM = (
    "FROM vacancies v "
    "JOIN offer_revisions orv ON orv.id = v.current_offer_revision_id "
    "JOIN offer_embeddings oe ON oe.text_hash = orv.text_hash AND oe.model_id = {model} "
    "WHERE v.archived_at IS NULL AND v.merged_into IS NULL"
)
# VERSIÓN del corpus: contador monotónico global que los triggers de core0022 incrementan en cada
# transición de elegibilidad. Sustituye a la huella hash (colisionable, cara y dependiente del
# snapshot). Lectura O(1) por PK; se compara por DESIGUALDAD.
_CANDIDATE_ELIGIBILITY = "WHERE v.archived_at IS NULL AND v.merged_into IS NULL"


def _with_candidate_exclusions(
    sql: str,
    *,
    exclude_dismissed: bool,
    exclude_ids: bool,
    apply_profile_exclusions: bool = True,
) -> str:
    """Frontera ÚNICA de exclusión de candidatos (revisión externa
    2026-09-07): los predicados se inyectan en el WHERE de elegibilidad, ANTES
    del LIMIT.

    Por qué en SQL y no después: filtrando DESPUÉS de recuperar, el excluido
    consume una plaza del top-K y un candidato elegible NUNCA se recupera; el
    universo medido deja de ser el declarado. Ese fue el defecto del examen
    del 2026-09-06.

    Se cuenta el ancla antes de tocarla: una derivación que deja de casar no
    puede fallar en silencio."""
    extra = ""
    if exclude_dismissed:
        from jobhunt_core.feedback import effective_feedback_sql

        extra += (
            " AND COALESCE(("
            + effective_feedback_sql("v.id", ":pid")
            + "),'') NOT IN ('thumbs_down','dismissed')"
        )
    if exclude_ids:
        extra += " AND NOT (v.id = ANY(CAST(:excl_ids AS uuid[])))"
    if apply_profile_exclusions:
        # Exclusiones del PERFIL (core0041). Semántica idéntica a la del
        # legacy: título = subcadena LITERAL case-insensitive (los comodines
        # del patrón se escapan); tag = igualdad case-insensitive con algún
        # elemento del array (sin tags NO excluye).
        extra += (
            " AND NOT EXISTS (SELECT 1 FROM profile_exclusions pex "
            "WHERE pex.profile_id = :pid AND ("
            "  (pex.kind = 'title_contains' AND COALESCE(orv.content->>'title','') "
            "     ILIKE '%' || replace(replace(replace(pex.pattern, '\\', '\\\\'),"
            "                                  '%', '\\%'), '_', '\\_') || '%' "
            "     ESCAPE '\\')"
            "  OR (pex.kind = 'tag_contains' AND EXISTS ("
            "        SELECT 1 FROM jsonb_array_elements_text("
            "          CASE WHEN jsonb_typeof(orv.content->'tags') = 'array' "
            "               THEN orv.content->'tags' ELSE '[]'::jsonb END) tg "
            "        WHERE lower(tg) = lower(pex.pattern)))"
            "))"
        )
    if not extra:
        return sql
    if sql.count(_CANDIDATE_ELIGIBILITY) == 0:
        raise RuntimeError(
            "SQL de candidatos sin ancla de elegibilidad: la exclusión NO se "
            "aplicaría y el universo recuperado sería otro"
        )
    return sql.replace(_CANDIDATE_ELIGIBILITY, _CANDIDATE_ELIGIBILITY + extra)


CORPUS_GENERATION_SQL = "SELECT generation FROM corpus_generation WHERE id = 1"

# Seam de tests para interleavings de publicación (None en producción):
# corrutina invocada en F2 entre la revalidación (locks tomados) y la
# escritura. Se inyecta con set_after_revalidation_hook.
_after_revalidation = None


def set_after_revalidation_hook(hook) -> None:
    global _after_revalidation
    _after_revalidation = hook


VALID_EXCLUSION_KINDS = ("title_contains", "tag_contains")


async def declare_profile_exclusions(session, profile_id, reglas) -> dict:
    """Declara el conjunto EXACTO de exclusiones de un perfil: autoridad
    ÚNICA de esa configuración (revisión externa 2026-09-07, hallazgo B).

    Declarativa como `declare_active_policies`: recibe el conjunto completo,
    de modo que ALTAS y BAJAS viajan por el mismo camino — un importador que
    solo inserta jamás puede proyectar una baja. Idempotente y atómica: el
    borrado y la inserción van en la misma transacción del llamador.

    `reglas`: iterable de {kind, pattern}. kind fuera del contrato o patrón
    vacío ⇒ error (falla cerrado: una regla malformada silenciada dejaría de
    excluir sin que nadie se entere).
    """
    normalizadas = []
    for r in reglas or []:
        kind = (r or {}).get("kind")
        patron = ((r or {}).get("pattern") or "").strip()
        if kind not in VALID_EXCLUSION_KINDS or not patron:
            raise ValueError(
                f"exclusión inválida {r!r}: kind ∈ {VALID_EXCLUSION_KINDS} y "
                "pattern no vacío"
            )
        normalizadas.append({"kind": kind, "pattern": patron})
    # Same lock order as publication: profile -> generation -> writes.
    owner = (
        await session.execute(
            sa.text("SELECT id FROM profiles WHERE id = :p FOR UPDATE"),
            {"p": profile_id},
        )
    ).scalar_one_or_none()
    if owner is None:
        raise ValueError("perfil no encontrado")
    actuales = (
        await session.execute(
            sa.text(
                "SELECT kind, pattern FROM profile_exclusions WHERE profile_id = :p"
            ),
            {"p": profile_id},
        )
    ).all()
    if {(r.kind, r.pattern) for r in actuales} == {
        (r["kind"], r["pattern"]) for r in normalizadas
    }:
        return {"declaradas": len(normalizadas)}
    await session.execute(
        sa.text("DELETE FROM profile_exclusions WHERE profile_id = :p"),
        {"p": profile_id},
    )
    if normalizadas:
        await session.execute(
            sa.text(
                "INSERT INTO profile_exclusions (profile_id, kind, pattern) "
                "VALUES (:p, :k, :pat) ON CONFLICT DO NOTHING"
            ),
            [
                {"p": profile_id, "k": r["kind"], "pat": r["pattern"]}
                for r in normalizadas
            ],
        )
    # A user's change, unlike corpus drift, must not wait for the recovery
    # cooldown: forget the previous attempts, as the profile snapshot does.
    await session.execute(
        sa.text("DELETE FROM profile_recovery_state WHERE profile_id = :p"),
        {"p": profile_id},
    )
    return {"declaradas": len(normalizadas)}


async def canonical_model_id(session, profile_id):
    """Definición ÚNICA del modelo CANÓNICO efectivo para publicar el feed de
    un perfil (revisión 2026-09-04 1B): el primer modelo ACTIVO en el orden
    productivo determinista (active_models) con dimensión compatible, la
    revisión VIGENTE del perfil embebida y corpus elegible no vacío. La tarea
    decide con esta función quién publica y la valla final de
    evaluate_profile la recomputa bajo el lock y compara el id EXACTO — «el
    modelo sigue activo» no basta: activar uno anterior en el orden cambia el
    canónico aunque el usado siga activo."""
    from jobhunt_core import embeddings as _emb

    rev = (
        await session.execute(
            sa.text(
                "SELECT revision_id FROM profile_revision_activations "
                "WHERE profile_id = :pid ORDER BY seq DESC LIMIT 1"
            ),
            {"pid": profile_id},
        )
    ).scalar_one_or_none()
    if rev is None:
        return None
    for m in await _emb.active_models(session):
        if m.dim != _emb.EMBED_DIM:
            continue
        # Corpus ELEGIBLE de verdad (revisión externa 2026-09-07, P2): un
        # `EXISTS` sobre offer_embeddings contaba embeddings de vacantes
        # archivadas o fusionadas — podía elegir un modelo sin corpus servible
        # y dejar en sombra al que sí lo tiene. Se reutiliza la fuente única.
        elegible = (
            await session.execute(
                sa.text(
                    "SELECT EXISTS (SELECT 1 FROM profile_embeddings "
                    " WHERE model_id = :m AND profile_revision_id = :r) "
                    "AND EXISTS (SELECT 1 "
                    + ELIGIBLE_CORPUS_FROM.format(model=":m")
                    + ")"
                ),
                {"m": m.id, "r": rev},
            )
        ).scalar_one()
        if elegible:
            return m.id
    return None


async def _active_profile(session, profile_id, model_id):
    """Revisión vigente del perfil con su vector para este modelo, o None."""
    return (
        await session.execute(
            sa.text(
                "SELECT cur.revision_id, pr.content, pe.vector::text AS vec "
                "FROM (SELECT DISTINCT ON (profile_id) profile_id, revision_id "
                "      FROM profile_revision_activations WHERE profile_id = :pid "
                "      ORDER BY profile_id, seq DESC) cur "
                "JOIN profile_revisions pr ON pr.id = cur.revision_id "
                "  AND pr.profile_id = cur.profile_id "
                "JOIN profile_embeddings pe "
                "  ON pe.profile_revision_id = cur.revision_id AND pe.model_id = :mid"
            ),
            {"pid": profile_id, "mid": model_id},
        )
    ).one_or_none()


async def _eligible_target(session, model_id, limit):
    """Objetivo REAL del scan: conteo acotado de elegibles (rev. 2ª P2#2)."""
    eligible = (
        await session.execute(
            # MISMO fragmento que usa la señal de recuperación del proyector: duplicarlo permitiría
            # que "corpus elegible" significara cosas distintas en cada sitio.
            sa.text(
                "SELECT count(*) FROM (SELECT 1 "
                + ELIGIBLE_CORPUS_FROM.format(model=":mid")
                + " LIMIT :k) t"
            ),
            {"mid": model_id, "k": limit},
        )
    ).scalar_one()
    return min(limit, int(eligible))


async def _fetch_candidates(session, candidate_sql, params, limit, target):
    """Scan ANN robusto con fallback exacto sólo ante inanición REAL."""
    ef_search = min(max(limit, 40), 1000)
    await session.execute(sa.text(f"SET LOCAL hnsw.ef_search = {int(ef_search)}"))
    await session.execute(sa.text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
    await session.execute(
        sa.text(f"SET LOCAL hnsw.max_scan_tuples = {int(MAX_SCAN_TUPLES)}")
    )
    candidates = (await session.execute(sa.text(candidate_sql), params)).all()

    if len(candidates) < target:
        # Inanición REAL del scan acotado: el exacto responde siempre bien.
        logger.warning(
            "matching: respaldo exacto profile=%s rows=%d target=%d",
            params.get("pid"),
            len(candidates),
            target,
        )
        await session.execute(sa.text("SET LOCAL enable_indexscan = off"))
        await session.execute(sa.text("SET LOCAL enable_bitmapscan = off"))
        candidates = (await session.execute(sa.text(candidate_sql), params)).all()
        await session.execute(sa.text("SET LOCAL enable_indexscan = on"))
        await session.execute(sa.text("SET LOCAL enable_bitmapscan = on"))
    return candidates


def _candidate_rows(candidates):
    return [
        {
            "vacancy_id": c.vacancy_id,
            "offer_revision_id": c.offer_revision_id,
            "score": round(max(0.0, float(c.sim)) * 100, 2),
            "score_parts": {"similarity": round(float(c.sim), 6)},
        }
        for c in candidates
    ]


async def compute_policy_feed(
    session,
    profile_id,
    model_id,
    policy_id,
    limit: int = CANONICAL_EVAL_LIMIT,
    exclude_dismissed: bool = False,
    with_corpus_generation: bool = False,
    exclude_vacancy_ids: list | None = None,
) -> dict:
    """Feed ACTUAL de una política: el ranking que produciría una ejecución
    completa AHORA, calculado y devuelto SIN persistir nada ni mover estado.

    P1 de la revisión externa 2026-09-03: eval_key no lleva generación del
    corpus, así que tras una cosecha el almacén append-only es la UNIÓN de
    varias ejecuciones, un ranking que ninguna produjo (feed 1800→1814
    observado). Este cálculo es la ÚNICA
    fuente de verdad del feed de una política: la evaluación productiva
    persiste su resultado y la medición de desarrollo lo mide directamente.

    - `exclude_dismissed`: aplica la MISMA semántica que el feed canónico
      (una vacante con dismissed_at no cuenta; una sin fila de estado sí).
    - Orden devuelto = el del feed: (score DESC, vacancy_id ASC) sobre el
      score final REDONDEADO — no el orden bruto del SQL.
    Devuelve {"status", "rows", "profile_revision_id", "corpus_generation"}.
    """
    policy_weights = (
        await session.execute(
            sa.text("SELECT weights FROM scoring_policies WHERE id = :id"),
            {"id": policy_id},
        )
    ).scalar_one_or_none()
    if not isinstance(policy_weights, dict):
        raise ValueError(f"política inexistente o weights inválidos: {policy_id}")
    algorithm = _algorithm_of(policy_weights)
    if algorithm not in SUPPORTED_ALGORITHMS:
        raise ValueError(f"algoritmo de matching no soportado: {algorithm}")

    prof = await _active_profile(session, profile_id, model_id)
    if prof is None:
        # Sin revisión vigente o sin vector para este modelo: nada que evaluar
        # (el worker de embeddings aún no pasó) — no es un error.
        return {
            "status": "sin_vector",
            "rows": [],
            "profile_revision_id": None,
            "corpus_generation": None,
        }

    # ANN ROBUSTO (auditoría + rev. A-08 #2 + 2ª P2s): el filtro posterior
    # (revisión vigente + vacante activa) puede dejar el scan HNSW SIN
    # candidatos si los embeddings HISTÓRICOS/huérfanos más cercanos lo
    # consumen. Capas: ef_search en [40..1000] (rango válido del GUC; para
    # limit > 1000 cubre el fallback), iterative_scan strict_order (pgvector
    # >= 0.8: sigue escaneando hasta llenar el LIMIT tras el filtro, acotado
    # por MAX_SCAN_TUPLES) y FALLBACK EXACTO solo si el ANN devuelve menos
    # que el OBJETIVO REAL (conteo acotado de elegibles: un corpus menor que
    # limit NO dispara la segunda búsqueda en cada run — rev. 2ª P2#2).
    # Enteros validados (SET no admite binds).
    if limit < 1:
        raise ValueError(f"limit={limit}: el top-K debe ser >= 1")
    # ANTES de mirar el corpus: si algo cambia después, se registra la generación VIEJA y el
    # siguiente ciclo vuelve a coger el perfil. Al revés (registrar una posterior a lo evaluado)
    # se perdería trabajo en silencio.
    corpus_gen = (
        (await session.execute(sa.text(CORPUS_GENERATION_SQL))).scalar()
        if with_corpus_generation
        else None
    )
    target = await _eligible_target(session, model_id, limit)
    if target == 0:
        return {
            "status": "ok",
            "rows": [],
            "profile_revision_id": prof.revision_id,
            "corpus_generation": None,
        }
    # Frontera ÚNICA: la exclusión entra en el SQL, antes del LIMIT.
    excl_ids = [str(x) for x in (exclude_vacancy_ids or [])]
    candidate_sql = _with_candidate_exclusions(
        CANDIDATES_SQL,
        exclude_dismissed=exclude_dismissed,
        exclude_ids=bool(excl_ids),
    )
    params = {
        "vec": prof.vec,
        "mid": model_id,
        "k": limit,
        "pid": profile_id,
        "excl_ids": excl_ids,
    }
    candidates = await _fetch_candidates(session, candidate_sql, params, limit, target)
    rows = _candidate_rows(candidates)
    # Orden del FEED (no el bruto del SQL): score final redondeado DESC,
    # vacante ASC — la misma clave con la que sirve el feed canónico.
    rows.sort(key=lambda r: (-r["score"], str(r["vacancy_id"])))
    return {
        "status": "ok",
        "rows": rows,
        "profile_revision_id": prof.revision_id,
        "corpus_generation": corpus_gen,
    }


async def _persist_eval_rows(
    session,
    profile_id,
    rows,
    prid,
    model_id,
    policy_id,
    consumer_name,
):
    """Persistencia CANÓNICA de evaluaciones (única frontera): filas
    idempotentes por eval_key + outbox de match.evaluated para las frescas,
    en la MISMA transacción del llamador. Devuelve (eval_rows, winners, new_evals)."""
    eval_rows = [
        {
            "id": uuid.uuid4(),
            "pid": profile_id,
            "vid": r["vacancy_id"],
            "orid": r["offer_revision_id"],
            "prid": prid,
            "mid": model_id,
            "spid": policy_id,
            "key": eval_key(r["offer_revision_id"], prid, model_id, policy_id),
            "score": r["score"],
            "scores": json.dumps(r["score_parts"]),
        }
        for r in rows
    ]
    eval_rows.sort(key=lambda r: str(r["vid"]))  # orden determinista
    if not eval_rows:
        # Fotografía VACÍA legítima (revisión externa 2026-09-07, B): no hay
        # nada que insertar ni ningún evento que emitir; el llamador retira
        # los punteros del feed bajo la misma valla.
        return [], {}, 0
    await session.execute(
        sa.text(
            "INSERT INTO match_evaluations "
            "(id, profile_id, vacancy_id, offer_revision_id, profile_revision_id, "
            " model_id, scoring_policy_id, eval_key, score_final, scores) "
            "VALUES (:id, :pid, :vid, :orid, :prid, :mid, :spid, :key, :score, "
            "CAST(:scores AS jsonb)) "
            "ON CONFLICT (profile_id, vacancy_id, eval_key) DO NOTHING"
        ),
        eval_rows,
    )
    # Ganadores REALES (idempotencia/carreras: la fila puede ser previa).
    winners = {
        (r.vacancy_id, r.eval_key): r.id
        for r in (
            await session.execute(
                sa.text(
                    "SELECT e.id, e.vacancy_id, e.eval_key FROM match_evaluations e "
                    "JOIN unnest(CAST(:vids AS uuid[]), CAST(:keys AS text[])) "
                    "  AS t(vid, k) ON e.vacancy_id = t.vid AND e.eval_key = t.k "
                    "WHERE e.profile_id = :pid"
                ),
                {
                    "pid": profile_id,
                    "vids": [str(r["vid"]) for r in eval_rows],
                    "keys": [r["key"] for r in eval_rows],
                },
            )
        ).all()
    }
    fresh = [r for r in eval_rows if winners.get((r["vid"], r["key"])) == r["id"]]
    new_evals = len(fresh)
    from jobhunt_core.delivery import consumes

    # D5: un destino que no consume `match.evaluated` no recibe ni el evento.
    if fresh and consumes(consumer_name, "match.evaluated"):
        # OUTBOX en la MISMA transacción que la escritura (A-10, ADR-05):
        # event_id determinista por eval_key + DO NOTHING = re-emisión
        # imposible; el estado de entrega va POR destino (ADR-06) — el BFF del
        # consumidor del perfil (§3). Payload = SOLO IDs (el consumidor
        # resuelve por /v1).
        events = sorted(
            (
                {
                    "eid": event_id_for("match.evaluated", r["key"]),
                    "agg": r["key"],
                    "pid": profile_id,
                    "payload": json.dumps(
                        {
                            "eval_key": r["key"],
                            "profile_id": str(profile_id),
                            "vacancy_id": str(r["vid"]),
                        }
                    ),
                }
                for r in fresh
            ),
            key=lambda e: str(e["eid"]),
        )
        await session.execute(
            sa.text(
                "INSERT INTO integration_outbox "
                "(event_id, aggregate, aggregate_id, subject_profile_id, "
                " version, type, payload) "
                "VALUES (:eid, 'match_evaluation', :agg, :pid, 1, "
                "'match.evaluated', CAST(:payload AS jsonb)) "
                "ON CONFLICT (event_id) DO NOTHING"
            ),
            events,
        )
        await session.execute(
            sa.text(
                "INSERT INTO integration_outbox_deliveries "
                "(event_id, destination, next_attempt_at) "
                "VALUES (:eid, :dest, clock_timestamp()) "
                "ON CONFLICT (event_id, destination) DO NOTHING"
            ),
            [{"eid": e["eid"], "dest": consumer_name} for e in events],
        )
    return eval_rows, winners, new_evals


async def evaluate_profile(
    session_factory,
    profile_id,
    model_id,
    policy_id,
    limit: int = 100,
    move_current: bool = True,
    on_evaluated=None,
) -> dict:
    """Evalúa el perfil vigente contra el corpus embebido en DOS transacciones
    (P1-3 revisión 2026-09-03): la recuperación puede tardar minutos en el NAS y
    no debe retener el FOR UPDATE del perfil.

    - FASE 1 (SIN lock): snapshot de identidades y TODAS las lecturas.
    - FASE 2 (transacción corta): FOR UPDATE del perfil, REVALIDACIÓN de
      identidades (revisión vigente y receta de la política); si derivaron,
      se DESCARTA sin publicar nada («descartado_por_deriva» — el ciclo
      siguiente reevalúa); si no, inserción idempotente, outbox, valla
      canónica y movimiento del feed. `on_evaluated` corre DENTRO de esta
      transacción (atómico con la persistencia). El commit es propio.
    """
    # ---------- FASE 1: preparación en transacción corta, sin lock
    async with session_factory() as session:
        existe = (
            await session.execute(
                sa.text("SELECT 1 FROM profiles WHERE id = :pid AND projection_active"),
                {"pid": profile_id},
            )
        ).scalar_one_or_none()
        if existe is None:
            return {
                "status": "not_found",
                "evaluated": 0,
                "new_evals": 0,
                "moved_current": False,
            }
        pesos_snapshot = (
            await session.execute(
                sa.text("SELECT weights FROM scoring_policies WHERE id = :id"),
                {"id": policy_id},
            )
        ).scalar_one_or_none()
        # Generación ANTES de leer candidatos (revisión 2026-09-04 P1): si el
        # corpus muta entre esta lectura y la de candidatos, la generación
        # fotografiada queda POR DEBAJO y la revalidación final descarta —
        # falso positivo inocuo; el orden inverso permitiría publicar
        # candidatos viejos bajo una generación nueva.
        gen_snapshot = (
            await session.execute(sa.text(CORPUS_GENERATION_SQL))
        ).scalar_one()
        computed = await compute_policy_feed(
            session,
            profile_id,
            model_id,
            policy_id,
            limit=limit,
            exclude_dismissed=False,
        )
    # DT-148 B4: `with_corpus_generation` sólo elegía entre DOS lecturas de
    # `CORPUS_GENERATION_SQL` hechas en la MISMA transacción —el mismo número—,
    # y con `target == 0` la de `compute_policy_feed` volvía None mientras
    # `gen_snapshot` traía el valor real. Se queda la que siempre lo tiene.
    corpus_gen = gen_snapshot
    if computed["status"] == "sin_vector":
        return {
            "status": "sin_vector",
            "evaluated": 0,
            "new_evals": 0,
            "moved_current": False,
        }
    prid = computed["profile_revision_id"]

    # Un conjunto elegible legítimamente VACÍO (p. ej. tras añadir exclusiones
    # que descartan todo) es una FOTOGRAFÍA PUBLICABLE, no un no-op: si se
    # retornara aquí, el feed seguiría sirviendo los punteros anteriores —
    # ofertas que el usuario acaba de excluir (revisión externa 2026-09-07,
    # hallazgo B). Sigue a la fase 2, pasa la MISMA valla y limpia punteros.
    # Los caminos de error no llegan hasta aquí: `sin_vector` retorna antes y
    # un fallo de BD propaga sin publicar nada.

    # ---------- FASE 2: lock corto, revalidación y persistencia atómica
    async with session_factory() as session:
        locked = (
            await session.execute(
                sa.text(
                    "SELECT p.id, p.projection_active, c.name AS consumer_name FROM profiles p "
                    "JOIN consumers c ON c.id = p.consumer_id "
                    "WHERE p.id = :pid FOR UPDATE OF p"
                ),
                {"pid": profile_id},
            )
        ).one_or_none()
        if locked is None:
            return {
                "status": "not_found",
                "evaluated": 0,
                "new_evals": 0,
                "moved_current": False,
            }
        # REVALIDACIÓN ATÓMICA de la tupla completa (P1-3 + revisión
        # 2026-09-04): revisión del perfil + generación del corpus + (si
        # publica) modelo canónico + política canónica, TODO bajo el mismo
        # lock y en la misma transacción que la escritura. Cualquier deriva ⇒
        # descartar SIN escribir nada ni mover el feed («descartado_por_
        # deriva»); quien encoló reintenta desde la fase 1 con lo vigente.
        # Los scores por pareja siguen siendo hechos válidos (absolutos),
        # pero un conjunto preparado sobre una generación anterior NO puede
        # retirar punteros de un feed más nuevo.
        vigente = (
            await session.execute(
                sa.text(
                    "SELECT revision_id FROM profile_revision_activations "
                    "WHERE profile_id = :pid ORDER BY seq DESC LIMIT 1"
                ),
                {"pid": profile_id},
            )
        ).scalar_one_or_none()
        pesos_ahora = (
            await session.execute(
                sa.text("SELECT weights FROM scoring_policies WHERE id = :id"),
                {"id": policy_id},
            )
        ).scalar_one_or_none()
        # FOR SHARE mantenido hasta el commit (revisión 2026-09-04 1A): el
        # trigger bump_corpus_generation() hace UPDATE de ESTA fila única en
        # cada camino que cambia elegibilidad (embeddings y vacancies, por
        # sentencia), así que cualquier mutación concurrente ESPERA a que
        # esta publicación cometa — jamás puede quedar corpus G2 + feed G1
        # sin señal pendiente. Orden de locks: perfil (FOR UPDATE) →
        # generación (FOR SHARE) → modelo (FOR SHARE) → política (FOR SHARE)
        # → escrituras; ningún camino de cosecha/archivo/embedding toma locks
        # de perfil ni de políticas antes de tocar la generación, y
        # declare_active_policies no toca la generación: no existe orden
        # inverso que pueda producir deadlock.
        gen_ahora = (
            await session.execute(sa.text(CORPUS_GENERATION_SQL + " FOR SHARE"))
        ).scalar_one()
        deriva = (
            not locked.projection_active
            or str(vigente) != str(prid)
            or pesos_ahora != pesos_snapshot
            or int(gen_ahora) != int(gen_snapshot)
        )
        if not deriva and move_current:
            # Modelo aún ACTIVO (FOR SHARE sobre SU fila) y además CANÓNICO
            # EXACTO (revisión 2026-09-04 1B): canonical_model_id recomputada
            # bajo el lock — activar un modelo ANTERIOR en el orden cambia el
            # canónico aunque el usado siga activo. Todo cambio de activación
            # (declare_active_models o register_model declarativo) toca TODAS
            # las filas, así que conflicta con este FOR SHARE y se serializa:
            # también cubre alta+activación de OTRA fila. Política canónica
            # con FOR SHARE: el flip (declare_active_policies) actualiza
            # TODAS las filas y se serializa con esta lectura.
            modelo_activo = (
                await session.execute(
                    sa.text(
                        "SELECT active FROM embedding_models WHERE id = :m FOR SHARE"
                    ),
                    {"m": model_id},
                )
            ).scalar_one_or_none()
            canon_modelo = await canonical_model_id(session, profile_id)
            canonica = (
                await session.execute(
                    sa.text(
                        "SELECT id FROM scoring_policies WHERE active "
                        "ORDER BY name, prompt_version LIMIT 1 FOR SHARE"
                    )
                )
            ).scalar_one_or_none()
            deriva = (
                not modelo_activo
                or str(canon_modelo) != str(model_id)
                or canonica is None
                or str(canonica) != str(policy_id)
            )
        if _after_revalidation is not None:
            # Seam SOLO para tests (como set_engine_factory): permite colocar
            # una barrera EXACTAMENTE entre la revalidación (locks tomados) y
            # la escritura, para reproducir interleavings de publicación.
            await _after_revalidation()
        if deriva:
            logger.warning(
                "matching: la tupla revalidada derivó durante la evaluación "
                "de %s (revisión %s→%s, generación %s→%s) — resultado "
                "descartado sin publicar",
                profile_id,
                prid,
                vigente,
                gen_snapshot,
                gen_ahora,
            )
            return {
                "status": "descartado_por_deriva",
                "evaluated": 0,
                "new_evals": 0,
                "moved_current": False,
                "profile_revision_id": prid,
                "corpus_generation": corpus_gen,
            }
        eval_rows, winners, new_evals = await _persist_eval_rows(
            session,
            profile_id,
            computed["rows"],
            prid,
            model_id,
            policy_id,
            locked.consumer_name,
        )
        moved = False
        # La valla de canonicidad P1-C (revisión 2026-09-02) vive ahora DENTRO
        # de la revalidación atómica de arriba (revisión 2026-09-04): política
        # y modelo canónicos se comprueban con FOR SHARE ANTES de escribir
        # nada, y su deriva descarta el resultado completo en vez de degradar
        # a «registrada sin mover».
        if move_current:
            state_rows = [
                {
                    "pid": profile_id,
                    "vid": r["vid"],
                    "eid": winners[(r["vid"], r["key"])],
                }
                for r in eval_rows
                if (r["vid"], r["key"]) in winners
            ]
            if not eval_rows:
                # Fotografía vacía: se retiran TODOS los punteros del feed. El
                # estado estable (feedback/dismissed/saved/notes) se conserva
                # — solo se suelta la evaluación vigente.
                await session.execute(
                    sa.text(
                        "UPDATE profile_vacancy_state "
                        "SET current_eval_id = NULL, "
                        "updated_at = GREATEST(updated_at, clock_timestamp()) "
                        "WHERE profile_id = :pid AND current_eval_id IS NOT NULL"
                    ),
                    {"pid": profile_id},
                )
                moved = True
            if state_rows:
                # El feed representa el conjunto CANÓNICO de esta ejecución, no
                # la unión histórica de antiguos top-K. La interacción estable se
                # conserva en su fila; solo se retira el puntero de evaluación.
                await session.execute(
                    sa.text(
                        "UPDATE profile_vacancy_state "
                        "SET current_eval_id = NULL, "
                        "updated_at = GREATEST(updated_at, clock_timestamp()) "
                        "WHERE profile_id = :pid AND current_eval_id IS NOT NULL "
                        "AND NOT (vacancy_id = ANY(CAST(:vids AS uuid[])))"
                    ),
                    {
                        "pid": profile_id,
                        "vids": [str(row["vid"]) for row in state_rows],
                    },
                )
                # Estado: SOLO current_eval_id/updated_at — feedback/dismissed/
                # saved/notes se preservan SIEMPRE (ADR-03: estado estable).
                # clock_timestamp() + GREATEST (rev. A-08 #3): now() es la HORA DE
                # INICIO de la transacción — una tx vieja que escribe tarde jamás
                # debe hacer retroceder updated_at.
                await session.execute(
                    sa.text(
                        "INSERT INTO profile_vacancy_state "
                        "(profile_id, vacancy_id, current_eval_id, updated_at) "
                        "VALUES (:pid, :vid, :eid, clock_timestamp()) "
                        "ON CONFLICT (profile_id, vacancy_id) DO UPDATE "
                        "SET current_eval_id = EXCLUDED.current_eval_id, "
                        "updated_at = GREATEST(profile_vacancy_state.updated_at, "
                        "clock_timestamp())"
                    ),
                    state_rows,
                )
                moved = True
        resultado = {
            "status": "ok",
            "evaluated": len(eval_rows),
            "new_evals": new_evals,
            "moved_current": moved,
            # La revisión REALMENTE evaluada (la de la fase 1, REVALIDADA bajo
            # el lock): quien registre el intento debe usar ESTA.
            "profile_revision_id": prid,
            "corpus_generation": corpus_gen,
        }
        if on_evaluated is not None:
            # MISMA transacción que la persistencia final: o se registran
            # ambas o ninguna (atómico, como exige P1-3).
            await on_evaluated(session, resultado, model_id, policy_id)
        await session.commit()
        return resultado


async def feed(session, profile_id, limit: int = 20, cursor=None, consumer_id=None):
    """Feed del perfil (DoD A-08): evaluación VIGENTE + no-dismissed + vacante
    ACTIVA, keyset por (score_final DESC, vacancy_id ASC).

    `cursor` = (score_final, vacancy_id) de la última fila entregada; devuelve
    (filas, next_cursor) con next_cursor None al agotar. `consumer_id`
    (rev. A-09 #1): el OWNERSHIP multi-tenant se filtra EN LA QUERY (§2) —
    una reasignación de tenant a mitad de request jamás puede filtrar filas."""
    from jobhunt_core.feedback import effective_feedback_sql

    feedback_sql = effective_feedback_sql("s.vacancy_id", "s.profile_id")
    where_cursor = ""
    tenant_join = ""
    params = {"pid": profile_id, "lim": limit}
    if consumer_id is not None:
        tenant_join = "JOIN profiles p ON p.id = s.profile_id AND p.consumer_id = :cid "
        params["cid"] = consumer_id
    if cursor is not None:
        where_cursor = (
            "AND (e.score_final < :cs OR (e.score_final = :cs AND e.vacancy_id > :cv)) "
        )
        params["cs"], params["cv"] = cursor
    # Se pide una fila EXTRA (limit+1) para distinguir "hay página siguiente" de "esta es la
    # última": si el resto es EXACTAMENTE `limit`, devolver cursor daría una página siguiente
    # VACÍA (cursor fantasma, P3 rev. externa integral).
    params["lim"] = limit + 1
    rows = (
        await session.execute(
            sa.text(
                "SELECT e.vacancy_id, e.score_final, e.id AS eval_id, e.scores, "
                f"e.offer_revision_id, s.saved_at, ({feedback_sql}) AS feedback, s.notes "
                "FROM profile_vacancy_state s "
                f"{tenant_join}"
                "JOIN match_evaluations e ON e.id = s.current_eval_id "
                "  AND e.profile_id = s.profile_id AND e.vacancy_id = s.vacancy_id "
                "JOIN vacancies v ON v.id = s.vacancy_id "
                "  AND v.archived_at IS NULL AND v.merged_into IS NULL "
                # A PROPÓSITO sin `current_offer_revision_id IS NOT NULL`: este feed
                # es también el que mide el nDCG del gate (shadow/metrics.py) y su
                # semántica no se toca desde un arreglo de caché. La página omite
                # esas filas en `_vacancy_dtos`; recuento y versión las excluyen
                # (feed_total_sql / feed_version_sql) para describir lo SERVIDO.
                "WHERE s.profile_id = :pid "
                f"AND COALESCE(({feedback_sql}),'') NOT IN ('thumbs_down','dismissed') "
                f"{where_cursor}"
                "ORDER BY e.score_final DESC, e.vacancy_id ASC "
                "LIMIT :lim"
            ),
            params,
        )
    ).all()
    has_more = len(rows) > limit  # existió la fila extra → hay página siguiente REAL
    rows = rows[:limit]
    # Cursor SOLO si hay una fila más allá de las devueltas (con limit=0, rows=[] → None).
    next_cursor = (
        (rows[-1].score_final, rows[-1].vacancy_id) if has_more and rows else None
    )
    return rows, next_cursor


def _feed_search_sql(q: str | None, params: dict) -> str:
    """Predicado de la búsqueda del feed (#101), o "" sin búsqueda. Muta params.

    La misma semántica que `q` en el catálogo (`api/v1._catalog_filter_sql`):
    subcadena literal, sin distinguir mayúsculas, sobre título y empresa de la
    canónica; `%`, `_` y la barra son literales, no comodines.
    """
    if q is None or not q.strip():
        return ""
    literal = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    params["q_pattern"] = "%" + literal + "%"
    return (
        "AND (lower(coalesce(o.content->>'title','')) LIKE lower(:q_pattern) "
        "OR lower(coalesce(o.content->>'company','')) LIKE lower(:q_pattern)) "
    )


def _facet_feed_sql(profile_id, consumer_id, q: str | None = None):
    """Canonical visible feed with category and school-watchlist annotations.

    Con `q`, sólo las ofertas que casan la búsqueda: facetas, páginas y
    totales salen así de la MISMA relación, y el recorrido de `feed` —que es
    el que mide el nDCG del gate— no se toca.
    """
    from jobhunt_core.feedback import effective_feedback_batch_sql
    from jobhunt_core.match_categories import content_search_text_sql, sql_case

    category_case, category_params = sql_case()
    params = {"pid": profile_id, "cid": consumer_id, **category_params}
    search_sql = _feed_search_sql(q, params)
    sql = (
        f"WITH fb AS ({effective_feedback_batch_sql(':pid')}), "
        "monitored_refs AS MATERIALIZED ("
        "SELECT COALESCE(array_agg(external_ref), ARRAY[]::text[]) AS refs "
        "FROM school_monitors WHERE consumer_id=:cid"
        "), raw AS MATERIALIZED ("
        "SELECT e.vacancy_id, e.score_final, e.id AS eval_id, e.scores, "
        "e.offer_revision_id, v.current_offer_revision_id, "
        "v.primary_incarnation_id, s.updated_at, s.saved_at, "
        "fb.feedback, s.notes, o.content, "
        # El texto clasificado lo define la taxonomía (match_categories): el
        # catálogo lo usa igual, y copiarlo permitía clasificar distinto.
        f"{content_search_text_sql()} AS search_text, "
        "jsonb_exists_any(COALESCE(o.content->'tags','[]'::jsonb), "
        "                 monitored_refs.refs) AS watchlist "
        "FROM profile_vacancy_state s "
        "CROSS JOIN monitored_refs "
        "JOIN profiles p ON p.id=s.profile_id AND p.consumer_id=:cid "
        "JOIN match_evaluations e ON e.id=s.current_eval_id "
        "  AND e.profile_id=s.profile_id AND e.vacancy_id=s.vacancy_id "
        "JOIN vacancies v ON v.id=s.vacancy_id "
        "  AND v.archived_at IS NULL AND v.merged_into IS NULL "
        "JOIN offer_revisions o ON o.id=v.current_offer_revision_id "
        "LEFT JOIN fb ON fb.vacancy_id=s.vacancy_id "
        "WHERE s.profile_id=:pid AND s.current_eval_id IS NOT NULL "
        "AND COALESCE(fb.feedback,'') NOT IN ('thumbs_down','dismissed') "
        f"{search_sql}"
        "), feed AS MATERIALIZED ("
        f"SELECT raw.*, {category_case} AS category FROM raw"
        ") "
    )
    return sql, params


async def feed_facets(session, profile_id, consumer_id, q: str | None = None) -> dict:
    """Aggregate the canonical feed in PostgreSQL and return one compact row."""
    from jobhunt_core.match_categories import categories

    prefix, params = _facet_feed_sql(profile_id, consumer_id, q)
    metadata = categories()
    category_ids = [category["id"] for category in metadata] + ["otros"]
    count_sql = []
    for index, category_id in enumerate(category_ids):
        params[f"facet_category_{index}"] = category_id
        count_sql.append(
            "count(*) FILTER (WHERE category=:facet_category_"
            f"{index}) AS category_count_{category_id.lower()}"
        )
    row = (
        await session.execute(
            sa.text(
                prefix + "SELECT count(*) AS total, "
                "COALESCE(max(score_final),0) AS top_score, "
                "count(*) FILTER (WHERE score_final>=70) AS strong_count, "
                "count(*) FILTER (WHERE watchlist) AS watchlist_count, "
                "md5(COALESCE(string_agg(jsonb_build_array("
                " vacancy_id, eval_id, current_offer_revision_id, "
                " primary_incarnation_id, updated_at, score_final, "
                " saved_at IS NOT NULL, feedback, notes, category, watchlist"
                ")::text, ',' ORDER BY vacancy_id),'')) AS version, "
                + ", ".join(count_sql)
                + " FROM feed"
            ),
            params,
        )
    ).one()
    counts = {
        category_id: int(getattr(row, f"category_count_{category_id.lower()}"))
        for category_id in category_ids
    }
    return {
        "version": row.version,
        "total": int(row.total),
        "top_score": float(row.top_score),
        "strong_count": int(row.strong_count),
        "watchlist_count": int(row.watchlist_count),
        "categories": [
            {**category, "count": counts[category["id"]]} for category in metadata
        ]
        + [
            {
                "id": "otros",
                "label": "Other",
                "short_label": "Other",
                "count": counts["otros"],
            }
        ],
    }


async def feed_category(
    session,
    profile_id,
    category: str | None,
    limit: int = 20,
    cursor=None,
    consumer_id=None,
    q: str | None = None,
):
    """One SQL-filtered keyset page using the authoritative taxonomy.

    `category=None` sólo con `q`: la búsqueda sin categoría pagina por este
    camino, que trae su total, en vez de por `feed`.
    """
    from jobhunt_core.match_categories import CATEGORY_IDS

    if category is None and not (q and q.strip()):
        raise ValueError("category=None exige una búsqueda")
    if category not in (None, "__watchlist") and category not in CATEGORY_IDS:
        raise ValueError("unknown match category")
    prefix, params = _facet_feed_sql(profile_id, consumer_id, q)
    if category is None:
        predicate = "TRUE"
    elif category == "__watchlist":
        predicate = "watchlist"
    else:
        predicate = "category=:category"
        params["category"] = category
    cursor_sql = ""
    if cursor is not None:
        score, vacancy_id = cursor
        params.update(cursor_score=score, cursor_vacancy_id=vacancy_id)
        cursor_sql = (
            "WHERE (score_final < :cursor_score OR "
            "(score_final = :cursor_score AND vacancy_id > :cursor_vacancy_id)) "
        )
    params["limit"] = limit + 1
    rows = (
        await session.execute(
            sa.text(
                prefix
                + f", selected AS MATERIALIZED (SELECT * FROM feed WHERE {predicate}) "
                "SELECT selected.*, totals.category_total FROM selected "
                "CROSS JOIN (SELECT count(*) AS category_total FROM selected) totals "
                + cursor_sql
                + "ORDER BY score_final DESC, vacancy_id ASC LIMIT :limit"
            ),
            params,
        )
    ).all()
    total = int(rows[0].category_total) if rows else 0
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        (page[-1].score_final, page[-1].vacancy_id) if has_more and page else None
    )
    return page, next_cursor, total


def feed_total_sql(profile_id, consumer_id=None):
    """SQL del tamaño del feed y sus parámetros. Mismas tres reglas que `feed`.

    El feedback efectivo se resuelve UNA vez por vacante (`effective_feedback_batch_sql`)
    en lugar de una subconsulta correlacionada por fila: sobre los datos de
    producción eso son 0,4-0,9 s frente a 1,1-9,3 s para el MISMO número
    (medición en PREDECLARACION_PUNTO5_2026-09-22.md §5). El plan se fija en
    `test_matches_total.py`, que falla si vuelve a aparecer un SubPlan por fila.

    Se expone el SQL además del contador para que esa regresión pueda mirar el
    plan sin duplicar la consulta que de verdad se ejecuta.
    """
    from jobhunt_core.feedback import effective_feedback_batch_sql

    params = {"pid": profile_id}
    tenant_join = ""
    if consumer_id is not None:
        tenant_join = "JOIN profiles p ON p.id = s.profile_id AND p.consumer_id = :cid "
        params["cid"] = consumer_id
    sql = (
        f"WITH fb AS ({effective_feedback_batch_sql(':pid')}) "
        "SELECT count(*) FROM profile_vacancy_state s "
        f"{tenant_join}"
        "JOIN match_evaluations e ON e.id = s.current_eval_id "
        "  AND e.profile_id = s.profile_id AND e.vacancy_id = s.vacancy_id "
        "JOIN vacancies v ON v.id = s.vacancy_id "
        "  AND v.archived_at IS NULL AND v.merged_into IS NULL "
        "  AND v.current_offer_revision_id IS NOT NULL "
        "LEFT JOIN fb ON fb.vacancy_id = s.vacancy_id "
        # `current_eval_id IS NOT NULL` es redundante con el JOIN, pero
        # explicitarlo deja que el planificador use el indice PARCIAL: sin el,
        # contar un feed recorria las 35.092 filas de la tabla para quedarse
        # con las 5.400 que pueden estar en uno.
        "WHERE s.profile_id = :pid AND s.current_eval_id IS NOT NULL "
        "AND COALESCE(fb.feedback,'') NOT IN ('thumbs_down','dismissed')"
    )
    return sql, params


async def feed_total(session, profile_id, consumer_id=None) -> int:
    """Cuántas ofertas sirve el feed de este perfil, con su mismo contrato.

    Existe para que el consumidor no tenga que recorrer el feed entero sólo
    para contarlo: servir 20 ofertas costaba 18 peticiones y ~9 s por eso.
    """
    sql, params = feed_total_sql(profile_id, consumer_id)
    return int(await session.scalar(sa.text(sql), params) or 0)


def feed_version_sql(profile_id, consumer_id=None):
    """SQL de la VERSIÓN del feed: un digest que cambia si cambia el feed.

    Existe para que el consumidor no tenga que descargar 1.800 ofertas en 18
    páginas sólo para comprobar si algo cambió. Medido en el NAS: ese recorrido
    es el 87-89 % del coste de servir la pantalla principal — 47,5 s en frío y
    11,5 s en caliente. Caliente sigue costando porque un `If-None-Match` NO
    ahorra trabajo: el ETag se deriva del payload, así que el core construye la
    página igual para responder 304.

    Qué entra en el digest, y por qué exactamente eso — cinco componentes,
    todos de filas que el JOIN ya recorre (coste cero):

    - **pertenencia** (`vacancy_id`) y **evaluación vigente** (`current_eval_id`);
    - **revisión canónica vigente** (`current_offer_revision_id`): título,
      empresa, descripción;
    - **encarnación primaria** (`v.primary_incarnation_id`): de ella salen
      `primary_listing.url/apply_url/external_id`, y es la clave con la que el
      BFF une el estado local. Reasignarla cambia lo servido sin tocar la
      canónica — la auditoría del 2026-09-23 lo encontró fuera del digest;
    - **estado de usuario** (`s.updated_at`): lo mueven `set_vacancy_feedback`
      (feedback positivo, que NO cambia la pertenencia) y `set_saved`. Sin él,
      un consumidor cacheado servía `feedback: null` después del ACK de un
      `thumbs_up` — la regresión desplegada y retirada el mismo día.

    Un contador o un `max(updated_at)` NO bastarían: una alta y una baja
    simultáneas dejarían el contador igual.

    Lo que sigue FUERA, declarado: `url`/`apply_url`/`last_seen_at` de listings
    NO primarios, y `s.notes` (hoy sin escritor en el core; si aparece uno,
    debe mover `updated_at`).

    La misma cláusula del feed y del recuento: excluye no-activas y feedback
    negativo, y explicita `current_eval_id IS NOT NULL` para que el
    planificador alcance el índice parcial `ix_pvs_feed_current_eval`.
    """
    from jobhunt_core.feedback import effective_feedback_batch_sql

    params = {"pid": profile_id}
    tenant_join = ""
    if consumer_id is not None:
        tenant_join = "JOIN profiles p ON p.id = s.profile_id AND p.consumer_id = :cid "
        params["cid"] = consumer_id
    sql = (
        f"WITH fb AS ({effective_feedback_batch_sql(':pid')}) "
        "SELECT count(*) AS total, "
        "  md5(coalesce(string_agg("
        "    s.vacancy_id::text || ':' || s.current_eval_id::text || ':' "
        "    || coalesce(v.current_offer_revision_id::text, '-') || ':' "
        "    || coalesce(v.primary_incarnation_id::text, '-') || ':' "
        "    || coalesce(s.updated_at::text, '-'), "
        "    ',' ORDER BY s.vacancy_id"
        "  ), '')) AS version "
        "FROM profile_vacancy_state s "
        f"{tenant_join}"
        "JOIN match_evaluations e ON e.id = s.current_eval_id "
        "  AND e.profile_id = s.profile_id AND e.vacancy_id = s.vacancy_id "
        "JOIN vacancies v ON v.id = s.vacancy_id "
        "  AND v.archived_at IS NULL AND v.merged_into IS NULL "
        "  AND v.current_offer_revision_id IS NOT NULL "
        "LEFT JOIN fb ON fb.vacancy_id = s.vacancy_id "
        "WHERE s.profile_id = :pid AND s.current_eval_id IS NOT NULL "
        "AND COALESCE(fb.feedback,'') NOT IN ('thumbs_down','dismissed')"
    )
    return sql, params


async def feed_version(session, profile_id, consumer_id=None) -> tuple[str, int]:
    """(version, total) del feed de este perfil. Ver `feed_version_sql`."""
    sql, params = feed_version_sql(profile_id, consumer_id)
    row = (await session.execute(sa.text(sql), params)).one()
    return row.version, int(row.total or 0)


async def set_dismissed(session, profile_id, vacancy_id, dismissed: bool) -> None:
    """Descartar/restaurar: upsert que SOLO toca dismissed_at/updated_at.
    clock_timestamp() + GREATEST (rev. A-08 #3): la hora real de ESCRITURA,
    no la de inicio de la tx — sin retrocesos temporales entre tx solapadas."""
    await session.execute(
        sa.text(
            "INSERT INTO profile_vacancy_state "
            "(profile_id, vacancy_id, dismissed_at, updated_at, feedback_recorded_at) "
            "VALUES (:pid, :vid, CASE WHEN :d THEN clock_timestamp() END, "
            "clock_timestamp(), clock_timestamp()) "
            "ON CONFLICT (profile_id, vacancy_id) DO UPDATE "
            "SET dismissed_at = CASE WHEN :d THEN clock_timestamp() END, "
            "feedback_recorded_at=clock_timestamp(), "
            "updated_at = GREATEST(profile_vacancy_state.updated_at, clock_timestamp())"
        ),
        {"pid": profile_id, "vid": vacancy_id, "d": dismissed},
    )


async def set_saved(session, profile_id, vacancy_id, saved: bool) -> None:
    """Bookmark (saved = aquí, ADR-03): solo saved_at/updated_at — misma
    disciplina temporal que set_dismissed (rev. A-08 #3)."""
    await session.execute(
        sa.text(
            "INSERT INTO profile_vacancy_state "
            "(profile_id, vacancy_id, saved_at, updated_at) "
            "VALUES (:pid, :vid, CASE WHEN :sv THEN clock_timestamp() END, "
            "clock_timestamp()) "
            "ON CONFLICT (profile_id, vacancy_id) DO UPDATE "
            "SET saved_at = CASE WHEN :sv THEN clock_timestamp() END, "
            "updated_at = GREATEST(profile_vacancy_state.updated_at, clock_timestamp())"
        ),
        {"pid": profile_id, "vid": vacancy_id, "sv": saved},
    )
