"""Autor de cada filtro de admisión compartido.

`admission_filters.declared_by`: el perfil que declaró el filtro. NULL en los
que ya existían, cuando el consumidor no lo manda y cuando el perfil se borra
(`ON DELETE SET NULL`: el borrado de un sujeto no debe quitar un filtro que
comparten todos).

Añadir una columna NULL sin valor por defecto no reescribe la tabla.

El downgrade se niega si hay autoría que perder (R-40): bajar de versión no es
permiso para borrar datos.

REGLA (disciplina Alembic, env.py): revisión APLICADA = INMUTABLE.

Revision ID: core0067
Revises: core0066
"""

from alembic import op

from jobhunt_core.config import settings

revision = "core0067"
down_revision = "core0066"
branch_labels = depends_on = None
S = settings.CORE_DB_SCHEMA


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute(
        f"ALTER TABLE {S}.admission_filters ADD COLUMN declared_by uuid "
        f"REFERENCES {S}.profiles(id) ON DELETE SET NULL"
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute(f"LOCK TABLE {S}.admission_filters IN ACCESS EXCLUSIVE MODE NOWAIT")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM {S}.admission_filters WHERE declared_by IS NOT NULL) THEN
            RAISE EXCEPTION 'admission filter authorship remains';
        END IF;
    END $$""")
    op.execute(f"ALTER TABLE {S}.admission_filters DROP COLUMN declared_by")
