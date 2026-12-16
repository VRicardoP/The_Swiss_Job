"""Índices de las claves foráneas que la purga física recorría enteras.

La purga de archivadas (core0064/#105) se cortó por `SoftTimeLimitExceeded` en
su primera noche real (2026-12-16): ~15 min por lote de 2.000 en vez de
segundos, de modo que las ~141.000 archivadas habrían tardado más de un mes.
Las lecturas del lote costaban 5 s; el coste estaba en los `DELETE`: por cada
fila borrada de `vacancies` u `offer_revisions`, Postgres comprueba cada clave
foránea que la referencia, y estas columnas no tenían índice (barrido completo
por fila borrada):

- `dedup_candidates.vacancy_a` y `.vacancy_b` (28 MB; el único índice es sobre
  LEAST/GREATEST y no sirve a una igualdad por columna).
- `match_evaluations.offer_revision_id` y `.vacancy_id` (36 MB).
- `profile_vacancy_state.vacancy_id`, `profile_vacancy_events.vacancy_id`,
  `link_evidence.vacancy_id`, `merge_log.winner_id`: pequeñas hoy, pero la
  misma trampa en cuanto crezcan.

Aditiva: no cambia un dato ni una consulta. Las tablas son de ≤ 40 MB, así que
la construcción es de segundos; `lock_timeout` como en `core0057`.

REGLA (disciplina Alembic, env.py): revisión APLICADA = INMUTABLE.

Revision ID: core0065
Revises: core0064
"""

from alembic import op

from jobhunt_core.config import settings

revision = "core0065"
down_revision = "core0064"
branch_labels = depends_on = None
S = settings.CORE_DB_SCHEMA

_INDEXES = (
    ("ix_dedup_candidates_vacancy_a", "dedup_candidates", "vacancy_a"),
    ("ix_dedup_candidates_vacancy_b", "dedup_candidates", "vacancy_b"),
    ("ix_match_evaluations_offer_revision", "match_evaluations", "offer_revision_id"),
    ("ix_match_evaluations_vacancy", "match_evaluations", "vacancy_id"),
    ("ix_pvs_vacancy", "profile_vacancy_state", "vacancy_id"),
    ("ix_pve_vacancy", "profile_vacancy_events", "vacancy_id"),
    ("ix_link_evidence_vacancy", "link_evidence", "vacancy_id"),
    ("ix_merge_log_winner", "merge_log", "winner_id"),
)


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    for name, table, column in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {S}.{table} ({column})")


def downgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    for name, _, _ in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {S}.{name}")
