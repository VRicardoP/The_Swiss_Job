"""Segunda tanda de índices de FK para la purga física (continúa core0065).

Medido tras desplegar `core0065`: el lote de 2.000 seguía tardando 11 min 45 s.
El `DELETE FROM source_listing_revisions` (≈7.000 filas por lote) pasaba 8 min
en la comprobación de la clave foránea
`offer_revision_sources.source_listing_revision_id`, sin índice: un barrido de
72 MB por cada fila borrada. `core0065` no la vio porque su inventario partía
de las tablas referenciadas y se saltó ésta.

Segunda columna, pequeña hoy y la misma trampa:
`profile_vacancy_state.current_eval_id` → `match_evaluations`.

Aditiva. REGLA (disciplina Alembic, env.py): revisión APLICADA = INMUTABLE.

Revision ID: core0066
Revises: core0065
"""

from alembic import op

from jobhunt_core.config import settings

revision = "core0066"
down_revision = "core0065"
branch_labels = depends_on = None
S = settings.CORE_DB_SCHEMA

_INDEXES = (
    (
        "ix_offer_revision_sources_slrev",
        "offer_revision_sources",
        "source_listing_revision_id",
    ),
    ("ix_pvs_current_eval", "profile_vacancy_state", "current_eval_id"),
)


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    for name, table, column in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {S}.{table} ({column})")


def downgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    for name, _, _ in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {S}.{name}")
