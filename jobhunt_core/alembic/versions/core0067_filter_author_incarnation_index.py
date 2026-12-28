"""Autor de cada filtro de admisión e índice de FK que faltaba a la purga.

`admission_filters.declared_by`: el perfil que declaró el filtro. NULL en los
que ya existían, cuando el consumidor no lo manda y cuando el perfil se borra
(`ON DELETE SET NULL`: el borrado de un sujeto no debe quitar un filtro que
comparten todos).

Añadir una columna NULL sin valor por defecto no reescribe la tabla.

`source_listing_incarnations.vacancy_id` (R-12, continúa core0065/core0066): al
borrar una vacante, Postgres comprueba esta clave foránea fila a fila, y el
único índice sobre la columna es PARCIAL (`WHERE ended_at IS NULL`). Con plan
genérico recorría entero `uq_incarnation_id_vacancy`. Medido con 60.000 filas y
600 borradas: el trigger pasa de 1.667 ms a 21 ms, y el `DELETE` de las propias
encarnaciones, de 433 ms (barrido de la tabla) a 7 ms. La otra sospechosa,
`vacancies.primary_incarnation_id`, NO lo necesita: su clave es compuesta con
`id` y la comprobación entra por la clave primaria.

La construcción retiene un bloqueo SHARE sobre la tabla mientras dura (71 ms con
60.000 filas): se despliega fuera de cosecha. `lock_timeout` sólo acota la
ESPERA por ese bloqueo.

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
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_incarnation_vacancy "
        f"ON {S}.source_listing_incarnations (vacancy_id)"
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
    op.execute(f"DROP INDEX IF EXISTS {S}.ix_incarnation_vacancy")
