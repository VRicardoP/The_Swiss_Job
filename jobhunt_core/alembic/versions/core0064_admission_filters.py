"""Filtros de admisión compartidos (#106-#107) y el motivo de un archivado.

Gestión de ofertas, fase M1 (`PLAN_PENDIENTES` §6.3.1, estudiado por Fable y
decidido por el propietario el 26-11-2026).

- `admission_filters`: lista ÚNICA y compartida por todos los perfiles. Lo que
  un filtro excluye no se almacena al descargar y lo ya almacenado se archiva.
  Hoy sólo hay una clase, `title_contains` (subcadena literal sin distinguir
  mayúsculas, la misma semántica que `profile_exclusions`). Un patrón de menos
  de 4 caracteres se rechaza también aquí, no sólo en la API: «dev» o «ai»
  retirarían media base.
- `vacancies.archived_reason`: NULL para el ciclo normal de `archive.py`;
  `filter:<id>` para lo que archivó un filtro. Es lo que permite que quitar un
  filtro restaure lo suyo y sólo lo suyo.

Añadir una columna NULL sin valor por defecto no reescribe `vacancies`.

REGLA (disciplina Alembic, env.py): revisión APLICADA = INMUTABLE.

Revision ID: core0064
Revises: core0063
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

from jobhunt_core.config import settings

revision = "core0064"
down_revision = "core0063"
branch_labels = None
depends_on = None

S = settings.CORE_DB_SCHEMA


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout='5s'")
    op.create_table(
        "admission_filters",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("pattern", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("kind = 'title_contains'", name="ck_admission_filters_kind"),
        sa.CheckConstraint(
            "char_length(btrim(pattern)) >= 4", name="ck_admission_filters_pattern_len"
        ),
        schema=S,
    )
    op.execute(
        f"CREATE UNIQUE INDEX ux_admission_filters_kind_pattern "
        f"ON {S}.admission_filters (kind, lower(pattern))"
    )
    op.add_column("vacancies", sa.Column("archived_reason", sa.Text), schema=S)


def downgrade() -> None:
    op.drop_column("vacancies", "archived_reason", schema=S)
    op.drop_table("admission_filters", schema=S)
