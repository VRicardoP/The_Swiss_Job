# Postgres del proyecto: pgvector, fijado por etiqueta COMPLETA y digest (A-72).
# Es la base del corpus y una etiqueta móvil la cambiaría en cualquier rebuild.
# Casa con producción (medido el 2026-12-09): PostgreSQL 16.14 pgdg12 sobre
# Debian 12 y pgvector 0.8.2. OJO al subirlo: `pg16` a secas ya apunta a Debian 13
# (trixie), y con otra glibc cambia la collation libc `en_US.utf8` de las bases:
# los índices de texto quedarían corruptos hasta un REINDEX. Tampoco se baja la
# versión de pgvector: la extensión instalada es 0.8.2.
#
# wal2json se retiró (2026-12-09): lo usaba sólo la CDC sombra, retirada el
# 2026-10-13, y en producción no queda ningún slot de replicación.
FROM pgvector/pgvector:0.8.2-pg16-bookworm@sha256:00ba258a66dac104fd5171074a0084462a64a1369d8513f3d0a634e2f24d15bc
