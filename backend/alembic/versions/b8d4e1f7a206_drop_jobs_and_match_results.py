"""drop jobs and match_results — el archivo de sólo lectura se retira

DT-151 R-50 (2026-12-29), decisión del propietario. `jobs` no recibe altas desde
el 2026-10-11 y `match_results` no tiene escritor desde A-21; su único lector
era `documents.py`, que tomaba de ahí las skills de las ofertas antiguas. El
catálogo y el feedback viven en el núcleo.

Se borran también los tres tipos enumerados que sólo usaba `jobs`.

IRREVERSIBLE: el downgrade se niega. Los datos (16.170 y 1.489 filas) están en
el volcado que se tomó antes de desplegar; recuperarlos es un `pg_restore`.

Revision ID: b8d4e1f7a206
Revises: a7c3d9e2f5b1
Create Date: 2026-12-29 09:40:00.000000+01:00
"""

from typing import Sequence, Union

from alembic import op

revision: str = "b8d4e1f7a206"
down_revision: Union[str, None] = "a7c3d9e2f5b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("match_results")
    op.drop_table("jobs")
    for enum_type in ("salaryperiod", "seniority", "contracttype"):
        op.execute(f"DROP TYPE public.{enum_type}")


def downgrade() -> None:
    raise RuntimeError(
        "b8d4e1f7a206 retiró tablas con datos: restaura jobs y match_results "
        "desde el volcado previo con pg_restore en vez de bajar la migración"
    )
