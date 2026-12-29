# Despliegue — SwissJobHunter

> Guía completa de despliegue. Pensada para QNAP NAS con Container Station +
> Tailscale, pero documenta también los flujos alternativos (dev local y
> build-en-NAS). Acceso final en producción:
> `http://capsule.tailebc81d.ts.net:4000` desde cualquier dispositivo
> de la tailnet (Mac, Linux, iPhone, iPad).
>
> **ALCANCE: solo el stack LEGACY** (postgres, redis, backend, worker, frontend).
>
> ⚠ **2026-09-22: el NAS corre también el CORE, y es quien cosecha.** Los servicios
> `swissjob-core-api-r5`, `swissjob-core-worker-r5` y `swissjob-core-capture-r5`
> viven bajo el proyecto compose `swissjob-r5` con
> `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/compose/core.configured.yml`, y el
> BFF público bajo `swissjob` con `swissjob.configured.yml` del mismo directorio —
> **no** con los composes de este repositorio. El despliegue real se hace por CLI con
> `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/bin-docker-compose`, servicio a servicio
> (`stop -t … <servicio>` + `up -d --no-deps <servicio>`), nunca con un `up` global
> ni `--remove-orphans`. Procedimiento vigente y recibos:
> `docs/audits/POINT4_CUTOVER_2026-09-22.md`.
> El core y la SOMBRA (`core-api`, `core-worker`, `core-capture`, `redis-core`, y el
> Postgres con wal2json que exige `wal_level=logical`) tienen su propio paquete:
> [`jobhunt_core/shadow/DEPLOY_NAS.md`](../jobhunt_core/shadow/DEPLOY_NAS.md), con
> ventana de mantenimiento propia (reiniciar Postgres) y su
> `deploy_nas_composes.patch` — que NO está aplicado al repo a propósito.

---

## Índice

- [0. Particularidades de QNAP Container Station — LEE ESTO PRIMERO](#0-particularidades-de-qnap-container-station--lee-esto-primero)
- [1. Variantes del compose](#1-variantes-del-compose)
  - [1.1 Perfil operativo vs. perfil de desarrollo del core](#11-perfil-operativo-vs-perfil-de-desarrollo-del-core-2026-08-27-p1-3)
- [2. Arquitectura del stack](#2-arquitectura-del-stack)
- [3. Despliegue desde cero en el NAS — paso a paso](#3-despliegue-desde-cero-en-el-nas--paso-a-paso)
- [4. Operaciones cotidianas](#4-operaciones-cotidianas)
- [5. Actualización de versión](#5-actualización-de-versión)
  - [🚦 GATE: la canonización de identidad sigue SIN aplicar en el NAS](#-gate-de-subida--está-aplicada-ya-en-el-nas-la-canonización-de-identidad)
  - [5.3 Secuencia única de mantenimiento (canonización + subida)](#53-secuencia-única-de-mantenimiento-canonización--subida)
- [6. Troubleshooting](#6-troubleshooting)
- [7. Backups](#7-backups)
- [8. Recursos esperados](#8-recursos-esperados)

---

## 0. Particularidades de QNAP Container Station — LEE ESTO PRIMERO

QNAP Container Station NO es un Docker estándar. Los detalles siguientes han
costado horas de debugging — documentados aquí para no repetirlos.

### 0.1 Container Station NO expande `${VARS}` del compose

Container Station carga el YAML directamente sin pasar por el preprocessor de
Docker Compose CLI. Por tanto:

- `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}` → queda vacío al inicializar
  Postgres → backend conecta con otro password → `InvalidPasswordError`.
- `pg_isready -U ${POSTGRES_USER}` en healthcheck → resuelve a `pg_isready -U`
  → healthcheck falla.

**Solución**: usar `env_file:` (con path absoluto, ver 0.2) para inyectar las
variables como entorno del contenedor. En healthchecks usar `$$VAR` (doble
dólar) para que la resolución la haga el shell del contenedor en runtime:

```yaml
healthcheck:
  test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB"]
```

### 0.2 Container Station NO resuelve paths relativos

Tanto `env_file:` como bind-mounts (`volumes:`) DEBEN usar paths absolutos.

```yaml
# ❌ NO funciona en Container Station
env_file: [.env.prod]
volumes: ["./docker/postgres/init.sql:/..."]

# ✅ Sí funciona
env_file: [/share/Public/swissjob/.env.prod]
volumes: ["/share/Public/swissjob/docker/postgres/init.sql:/..."]
```

### 0.3 `docker compose` NO funciona en SSH para usuarios normales

Por SSH como usuario no-admin:

```
$ docker compose -f docker-compose.qnap.yml down
unknown shorthand flag: 'f' in -f
```

El plugin `compose*` (asterisco = external plugin) vive en
`/share/CACHEDEV1_DATA/.qpkg/container-station/homes/<user>/.docker/` con
permisos restringidos.

**Comandos `docker` SSH que SÍ funcionan**: `run`, `exec`, `load`, `save`,
`rmi`, `logs`, `image ls`, `ps`, `inspect`, `network ls`, `volume ls`,
`stats`, `restart`.

**Para `up`/`down`/`recreate` del stack**: usa la UI de
**Container Station → Applications → swissjob → Stop / Recreate**.
La opción "Recreate" relee el YAML del filesystem.

### 0.4 Primer arranque: el modelo embedding se carga en BACKGROUND

`paraphrase-multilingual-MiniLM-L12-v2` (~120 MB) sigue tardando 4-5 min en
descargarse/cargarse la primera vez, PERO desde 2026-07-18 el `lifespan` ya
**no bloquea** en esa carga: se lanza como tarea background
(`asyncio.to_thread`, gateada por `EMBEDDING_PRELOAD_ON_STARTUP=True`), así que
`Application startup complete.` aparece de inmediato y el backend pasa a
healthy en segundos. La primera petición de matching que necesite el modelo
esperará a que termine la carga; el resto de la API responde ya.

- **En los logs verás `Embedding model warmed up`** cuando la carga background
  termina (ya NO el antiguo `Preloading embedding model...`, que era síncrono).
- Con `EMBEDDING_PRELOAD_ON_STARTUP=False` la carga es puramente perezosa (en la
  primera petición que la use).

**Mitigaciones que siguen aplicando** en `docker-compose.qnap.yml` (y `prod.yml`):

- Healthcheck con `start_period: 360s` y `retries: 5` (holgura de sobra ahora que
  el arranque no bloquea; se mantiene por seguridad).
- Volumen `hfcache` para que el modelo persista entre recreates → siguientes
  arranques no re-descargan.

### 0.5 `alembic.ini` tenía el password hard-coded

El entrypoint del contenedor ejecuta `alembic upgrade head` antes de gunicorn,
y Alembic leía `sqlalchemy.url` del `.ini` ignorando `DATABASE_URL`. Cualquier
despliegue con password ≠ default fallaba.

**Arreglado en código**: [backend/alembic/env.py](../backend/alembic/env.py)
sobrescribe el `sqlalchemy.url` con `settings.DATABASE_URL` (pydantic-settings
→ env vars > `.env`). Una sola fuente de verdad. Verificación post-rebuild:

```bash
docker run --rm --entrypoint sh swissjob-backend:prod \
  -c 'grep sqlalchemy.url alembic.ini; grep set_main_option alembic/env.py'
# Esperado:
#   sqlalchemy.url = driver://user:pass@localhost/dbname
#   config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)
```

### 0.6 Sincronización del `.env.prod`

`POSTGRES_PASSWORD` y la parte `:password@` de `DATABASE_URL` deben coincidir
exactamente. Si modificas uno, modifica el otro. Verifica:

```bash
grep -E "^POSTGRES_|^DATABASE_URL" /share/Public/swissjob/.env.prod
```

### 0.7 Rutas estándar en el NAS

> **Desde el 2026-11-25 nada de esto vive en `/share/Public/swissjob`**, que ya no
> existe: el directorio de despliegue está en el SSD
> (`docs/PLAN_TRASLADO_SWISSJOB_NAS_A_SSD_2026-11-25.md`). Las rutas de
> `/share/Public/swissjob` que quedan más abajo en este documento son del
> despliegue inicial del legado y se conservan como historia.

| Concepto | Ruta |
|---|---|
| Directorio de despliegue | `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/` (`.env*`, `bin-docker-compose`, tarballs en tránsito) |
| Composes vivos (`core`, `swissjob`, `portfolio`; `erasure` se retiró en D3, 2026-11-26) | `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/compose/` |
| Compose de Container Station (solo `postgres` y `redis`) | `/share/CACHEDEV1_DATA/.qpkg/container-station/data/application/swissjob/docker-compose.yml` |
| Script init pgvector | `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/docker/postgres/init-pgvector.sql` |
| Datos | `/share/external/DEV3301_1/pgdata-swissjob`, `…/apps-ssd/redis-legacy`, `…/apps-ssd/redis-core` |
| Supervisor | `/share/homes/Ricardo/swissjob-supervisor/` (disco interno, a propósito); el destinatario de sus avisos, en la primera línea de `supervisor_email`, ahí mismo |

---

## 1. Variantes del compose

| Fichero | Uso | Imágenes | Paths |
|---|---|---|---|
| [`docker-compose.yml`](../docker-compose.yml) | Dev local (Linux/Mac) | Build local | Relativos |
| ~~`docker-compose.prod.yml`~~, ~~`docker-compose.rehearsal.qnap.yml`~~ | **RETIRADOS el 2026-12-29**: no desplegaban nada y definían un redis sin contraseña. Producción sale de `deploy/nas/` con `scripts/deploy_nas.sh` | — | — |
| ~~`docker-compose.prebuilt.yml`~~ | **RETIRADO el 2026-09-28** (T13 §4): no tenía `core-capture`, usaba `pgvector/pgvector:pg16` sin `wal_level=logical` y llevaba `profiles:`, así que rompía la CDC. El canónico es `qnap.yml`; `prod.yml` es la fuente de build | — | — |
| ~~`docker-compose.qnap.yml`~~ | **RETIRADO el 2026-12-29**: era el diseño, no lo que corre. Lo que corre está en [`deploy/nas/`](../deploy/nas/) | — | — |

| [`docker-compose.dev.yml`](../docker-compose.dev.yml) | **Override de DESARROLLO del core** (nunca en el NAS) | — | Relativos |

> **Hoy se despliega con `scripts/deploy_nas.sh`, que usa los composes de
> `deploy/nas/`.** Los pasos de este documento que citan `docker-compose.qnap.yml` o
> `docker-compose.prod.yml` (§3 y §5) son historia: esos ficheros están en git.

### 1.1 Perfil operativo vs. perfil de desarrollo del core (2026-08-27, P1-3)

Desde `ae7fbf2`, `docker-compose.yml` es un perfil **OPERATIVO**: `core-api`,
`core-worker`, `core-capture` y `core-migrate` **ya no montan** `./jobhunt_core`.
Corren el código de la imagen, y `RELEASE_SHA` se hornea como *build arg*
(ARG → ENV en `jobhunt_core/Dockerfile`) — deliberadamente **no** va en ningún
`environment:`, para que no pueda desligarse del código que identifica.

Motivo: un proceso podía servir la release A con los ficheros y el esquema ya en la
B. Pasó dos veces en este despliegue (el capturador cinco días con código viejo en
memoria; la API dos días en 503 con la base sana). Si el código no se monta, cambiarlo
exige reconstruir la imagen, y eso recrea el contenedor.

**Todo comando del core que deba ver el árbol de trabajo necesita el override
explícito**, empezando por la suite:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml \
  run --rm core-migrate python -m pytest jobhunt_core/tests
```

Sin los dos `-f` se probaría el código de la **imagen**. No es un
`docker-compose.override.yml` a propósito: uno implícito se aplicaría también al
desplegar y devolvería el defecto en silencio; olvidarse del `-f` deja el perfil
**seguro**, no el mutable. El override pone `CORE_CODE_MUTABLE=1`, con lo que
`/v1/ready` responde `authoritative: false` (verde **informativo**, no autorización
para operar).

**Verificación de una release, comprobable en vez de confiada:**

```bash
curl -s localhost:8003/v1/health   # {"release":"<sha>","alembic_expected":"…","authoritative":true}
curl -s localhost:8003/v1/ready    # {"release":"<sha>","authoritative":true,...}
```

Todos los procesos del core deben publicar **el mismo** `release` y el mismo head, y
`authoritative: true`. Las dos sondas llevan la marca (G9 P2-A: health la publicaba sin
ella, y es la primera que se ejecuta aquí). `authoritative` es **false** si el código va
montado —y eso ya **se comprueba**, no se supone: el proceso lee `/proc/self/mountinfo` y
busca montajes sobre su propio árbol (G11 P2-2; antes bastaba montar el código sin poner
`CORE_CODE_MUTABLE` para que la marca siguiera en verde sobre código sustituido)—, si la
imagen no sabe nombrar su release
(`RELEASE_SHA=unknown`) —sin esa condición el «mismo SHA» se cumpliría entre `unknown`s
sin decir nada (G9 P2-B)— **o si el `RELEASE_SHA` del entorno no es el que la imagen
lleva horneado en `/opt/jobhunt-release/RELEASE`** (G10 P2-2). Esto último cierra el
agujero de la marca: `RELEASE_SHA` es un ENV de la imagen y el ENV de una imagen lo pisa
cualquier `environment:`/`env_file:` del contenedor, así que un `-e RELEASE_SHA=deadbee`
bastaba para publicar `deadbee` con `authoritative: true` sobre el código de otra
construcción. Si una sonda da `authoritative: false` con el código NO montado y un SHA
con pinta normal, comprueba justamente eso:

```bash
docker compose exec -T core-api printenv RELEASE_SHA                  # lo que inyecta el entorno
docker compose exec -T core-api cat /opt/jobhunt-release/RELEASE      # lo que hornea la imagen
```

> **Por qué el marcador NO vive en `/app/RELEASE`** (auditoría externa R2 P1-1). Vivía
> ahí, con un comentario que llamaba a `/app` «un sitio que el entorno no puede pisar».
> Era falso: `/app` es el WORKDIR y **contiene** el paquete, así que un bind mount en
> `/app` sustituye de un golpe el código y el marcador. Y la comprobación de montajes
> solo miraba el punto IGUAL a la raíz del paquete o por DEBAJO, nunca sus ancestros: con
> un montaje en `/app` que trajera un `RELEASE` igual al `RELEASE_SHA` del entorno, la
> sonda daba `authoritative: true` sobre código ajeno. Hoy cuenta como mutable el punto
> igual, el descendiente **y el ancestro no-`/`** —de la raíz del paquete y del marcador—,
> y el marcador vive fuera de `/app`.
>
> ⚠ **Hasta dónde llega esta marca, y hasta dónde no.** Todo lo que compara lo observa el
> propio proceso **desde dentro** del contenedor: cierra la falsificación local
> demostrada (montar el código, montar el ancla, inyectar `RELEASE_SHA`) y **nada más**.
> Una garantía industrial de procedencia exige además contrastar el **digest de la imagen
> tal y como lo ve el orquestador** —`docker inspect --format '{{.Image}}'
> swissjob-core-api` y el digest del repositorio—, que es la única señal que no vive
> dentro de lo que se está auditando. Mientras eso no se haga, `authoritative: true`
> significa «este proceso no puede detectar sustitución», no «esta imagen es la
> aprobada».

> ✅ **Deuda cerrada (2026-08-28).** `core-api` ya tiene healthcheck de compose contra
> `/v1/ready` en los TRES composes (`docker-compose.yml`, `.prod.yml` y `.qnap.yml`), y
> `core-migrate` de `.prod.yml` construye con el build arg `RELEASE_SHA`. Sin esa sonda
> un `core-api` en 503 podía pasar días sin que nadie se enterara — es exactamente lo
> que ocurrió. Al desplegar, esto hace que Container Station marque `swissjob-core-api`
> como *unhealthy* cuando la BD no responde o su head de Alembic no es el que espera la
> imagen, en vez de mostrarlo verde.

### Puertos por variante

**Dev local** (`docker-compose.yml`): puertos host mapeados para evitar
conflictos con otros servicios:

| Servicio | Container | Host (local) |
|---|---|---|
| PostgreSQL | 5432 | 5435 |
| Redis | 6379 | 6380 |
| Backend | 8000 | 8002 |
| Frontend | 5173 | 5174 |

**Producción** (`prod.yml`/`qnap.yml`): solo el frontend (nginx)
expone puerto al host (`4000:80`). Backend, postgres y redis son privados de
la red `swissjob-net`.

---

## 2. Arquitectura del stack

```
                         ┌─────────────────┐
   Cliente (tailnet) ───▶│ frontend :4000  │
                         │  nginx → React  │
                         └────────┬────────┘
                                  │ /api/*
                                  ▼
                         ┌─────────────────┐
                         │ backend :8000   │◀─── alembic upgrade head
                         │ FastAPI gunicorn│     (en entrypoint)
                         │ 2 workers       │
                         └───┬─────┬───────┘
                             │     │
                  ┌──────────┘     └───────────┐
                  ▼                            ▼
          ┌──────────────┐            ┌──────────────┐
          │ postgres     │            │ redis        │
          │ pgvector pg16│            │ 7-alpine     │
          └──────────────┘            └──┬───────────┘
                                         │ broker / result
                                         ▼
                                ┌──────────────┐
                                │ worker       │
                                │ celery       │
                                │ -Q default,  │
                                │   scraping,  │
                                │   ai         │
                                └──────────────┘
```

**Servicios**:

- **postgres** (`pgvector/pgvector:pg16`) — BD principal con extensión
  pgvector para embeddings. Healthcheck: `pg_isready`. Volumen: `pgdata`.
- **redis** (`redis:7-alpine`) — cache (DB 0), broker Celery (DB 1), backend
  de resultados Celery (DB 2). 512 MB max, política `allkeys-lru`. Volumen:
  `redisdata`.
- **backend** (`swissjob-backend:prod`) — FastAPI bajo gunicorn (2 workers
  uvicorn). Entrypoint corre `alembic upgrade head` antes de gunicorn.
  Carga `paraphrase-multilingual-MiniLM-L12-v2` en lifespan. Healthcheck
  HTTP `/health`. Volumen: `hfcache`.
- **worker** (`swissjob-backend:prod`) — Celery con tres queues:
  - `default`: fetchs cada 6h de los providers vía API (25 registrados a 2026-08-15: 20 activos + 5 restringidos gated).
  - `scraping`: scrapers HTTP/Playwright cada 6h.
  - `ai`: matching, traducción, generación de documentos vía Groq.
  Comparte `hfcache` con backend.
- **frontend** (`swissjob-frontend:prod`) — Nginx servidor del build de
  React + proxy `/api/*` → backend. Único puerto expuesto al host.

**Volúmenes persistentes**:

| Volumen | Contenido | Tamaño típico |
|---|---|---|
| `pgdata` | BD Postgres | crece 50-100 MB/semana |
| `redisdata` | Snapshots Redis | <100 MB |
| `hfcache` | Modelo embedding | ~120 MB (constante) |

---

## 3. Despliegue desde cero en el NAS — paso a paso

> Asume Container Station 3.x instalado y Tailscale activo en el NAS.

### 3.1 Build de imágenes en la máquina de desarrollo

```bash
cd ~/Public/SwissJob

# Backend (incluye Playwright + Chromium, ~10 min primera vez)
docker build -t swissjob-backend:prod -f backend/Dockerfile.prod backend/

# Frontend (Vite build + nginx, ~2 min)
docker build -t swissjob-frontend:prod -f frontend/Dockerfile.prod frontend/
```

### 3.2 Generar tars

```bash
mkdir -p /tmp/swissjob

docker save swissjob-backend:prod  -o /tmp/swissjob/swissjob-backend.tar
docker save swissjob-frontend:prod -o /tmp/swissjob/swissjob-frontend.tar

# Verificar tamaños esperados
ls -lh /tmp/swissjob/*.tar
# Backend  ~3.5 GB · Frontend ~50 MB
```

### 3.3 Preparar `.env.prod`

Copia `backend/.env.prod.example` (si existe) o crea uno desde cero:

```bash
# Generar secretos:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"  # → SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(24))"  # → POSTGRES_PASSWORD

# Plantilla
cat > /tmp/swissjob/.env.prod <<'EOF'
# === Database ===
POSTGRES_USER=swissjob
POSTGRES_PASSWORD=<el-mismo-en-las-dos-líneas>
POSTGRES_DB=swissjobhunter
DATABASE_URL=postgresql+asyncpg://swissjob:<el-mismo-en-las-dos-líneas>@postgres:5432/swissjobhunter

# === Redis ===
REDIS_URL=redis://redis:6379/0
CELERY_BROKER_URL=redis://redis:6379/1
CELERY_RESULT_BACKEND=redis://redis:6379/2

# === App secrets ===
SECRET_KEY=<output del token_urlsafe(48)>

# === Groq LLM ===
GROQ_API_KEY=gsk_...

# === Google Gemini (LLM PRIMARIO de generación de CV/carta) ===
# Sin ella, la generación de documentos cae al fallback Groq gpt-oss-120b
# (que en el free tier de Groq topa a 8k tokens/min).
GEMINI_API_KEY=

# === Email (SMTP) para avisos — alerta de docencia primaria ===
# Gmail: SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, App Password (16 car., 2FA).
# Vacío = la alerta no envía (queda desactivada limpiamente).
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=
TEACHER_ALERT_EMAIL=

# === Providers opcionales (vacíos = desactivados) ===
JSEARCH_RAPIDAPI_KEY=
ADZUNA_APP_ID=
ADZUNA_APP_KEY=
JOOBLE_API_KEY=
CAREERJET_AFFID=

# === CORS Tailscale ===
BACKEND_CORS_ORIGINS=["http://capsule.tailebc81d.ts.net:4000"]

# === Scheduler ===
SCHEDULER_ENABLED=True
# Cosecha diaria autónoma (True) vs fetch por intervalos (False):
SCHEDULER_DAILY_HARVEST_ENABLED=True
EOF
```

**Checklist obligatorio**:

- [ ] `SECRET_KEY` ≠ `change-me-in-production` (el backend aborta si lo es)
- [ ] `POSTGRES_PASSWORD` igual en sus dos apariciones (raw y dentro de `DATABASE_URL`)
- [ ] `GROQ_API_KEY` rellenada (sin ella matching funciona pero sin LLM rerank,
      traducción ni generador de cartas)
- [ ] `GEMINI_API_KEY` rellenada (LLM primario de CV/carta; sin ella cae al fallback
      Groq gpt-oss-120b, limitado en el free tier)
- [ ] `SMTP_*` rellenadas si quieres la alerta de docencia primaria por email
      (`TEACHER_ALERT_EMAIL`); vacías = alerta desactivada sin error
- [ ] `BACKEND_CORS_ORIGINS` apunta al hostname Tailscale correcto

### 3.4 Transferir al NAS

Desde tu local, vía SCP (o SMB / File Station):

```bash
cd /tmp/swissjob

scp swissjob-backend.tar    Ricardo@capsule:/share/Public/swissjob/
scp swissjob-frontend.tar   Ricardo@capsule:/share/Public/swissjob/
scp .env.prod               Ricardo@capsule:/share/Public/swissjob/
scp docker-compose.qnap.yml Ricardo@capsule:/share/Public/swissjob/

# El init-pgvector.sql también, si no está ya:
scp -r ~/Public/SwissJob/docker Ricardo@capsule:/share/Public/swissjob/
```

### 3.5 Cargar imágenes en el NAS (SSH)

```bash
ssh Ricardo@capsule
cd /share/Public/swissjob

# Borrar imágenes viejas (si hay) para evitar overlay raro
docker rmi swissjob-backend:prod swissjob-frontend:prod 2>/dev/null

# Cargar las nuevas (puede tardar 1-2 min cada una)
docker load -i swissjob-backend.tar
docker load -i swissjob-frontend.tar

# Verificar que la fix de alembic está dentro de la imagen backend
docker run --rm --entrypoint sh swissjob-backend:prod \
  -c 'grep sqlalchemy.url alembic.ini; grep set_main_option alembic/env.py'
# Esperado:
#   sqlalchemy.url = driver://user:pass@localhost/dbname
#   config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)

# Verificar credenciales del .env.prod (sin mostrar el password en pantalla
# si hay alguien mirando)
grep -E "^POSTGRES_|^DATABASE_URL" .env.prod
```

### 3.6 Crear la aplicación en Container Station

1. Container Station → **Applications** → **Create**
2. Modo: **Create with YAML**
3. Sube o pega `/share/Public/swissjob/docker-compose.qnap.yml`
4. **Application name**: `swissjob`
5. Apply.

Container Station leerá el YAML, creará la network y volúmenes, y arrancará
los contenedores en orden de `depends_on`.

**Tiempo de primer arranque**: ~5 min. La parte lenta es el backend cargando
el modelo embedding por primera vez (luego queda en `hfcache`).

### 3.7 Verificación post-deploy

```bash
docker ps --filter "name=swissjob"
# Esperado: 5 contenedores Up. Backend, postgres, redis y frontend con
# (healthy). El worker no tiene healthcheck explícito.

docker logs swissjob-backend 2>&1 | tail -20
# Esperado al final:
#   [entrypoint] Aplicando migraciones Alembic...
#   INFO alembic.runtime.migration ... (varias líneas)
#   [entrypoint] Arrancando: gunicorn ...
#   Preloading embedding model...
#   Embedding model loaded
#   Application startup complete.
#   "GET /health HTTP/1.1" 200
```

Desde un dispositivo de la tailnet (Mac, iPhone, …):

1. Abrir http://capsule.tailebc81d.ts.net:4000
2. **Register** para crear el primer usuario
3. **Profile** → subir tu CV (PDF/DOCX)
4. **Matches** → "Find new matches" (puede dar 0 hasta que se ejecute el primer
   scheduler; ver "Forzar fetch inmediato" en sección 4)

---

## 4. Operaciones cotidianas

> Recordatorio: por SSH al QNAP `docker compose` NO funciona para usuarios
> normales (ver sección 0.3). Usa **Container Station UI** para `up`/`down`/
> `recreate`. Los siguientes `docker` directos sí funcionan por SSH.

### Logs en vivo

```bash
docker logs -f swissjob-backend
docker logs -f swissjob-worker
docker logs -f swissjob-frontend
```

### Estado del stack

```bash
docker ps --filter "name=swissjob"
docker stats --no-stream  # CPU/RAM por contenedor
```

### Restart selectivo

```bash
docker restart swissjob-backend swissjob-worker
# o desde Container Station UI: Applications → swissjob → contenedor → Restart
```

### Forzar fetch inmediato (no esperar al scheduler)

```bash
docker exec swissjob-backend python -c "
from celery_app import celery_app
celery_app.send_task('tasks.scraping.fetch_scrapers')
celery_app.send_task('tasks.fetch_providers')
"
# Mira el progreso en:
docker logs -f swissjob-worker
```

### Conectar a la BD

```bash
# Shell interactivo psql
docker exec -it swissjob-postgres psql -U swissjob swissjobhunter

# Query one-shot
docker exec swissjob-postgres psql -U swissjob swissjobhunter -c \
  "SELECT COUNT(*) FROM jobs;"
```

### Parar todo (manteniendo datos)

Container Station UI → Applications → swissjob → **Stop**. Los volúmenes
`pgdata`, `redisdata` y `hfcache` persisten.

### Reset total (BORRA datos)

Container Station UI → Applications → swissjob → **Remove** marcando
"Remove volumes". Por SSH si tienes acceso al daemon:

```bash
docker volume rm swissjob_pgdata swissjob_redisdata swissjob_hfcache
```

---

## 5. Actualización de versión

> ### 🚦 GATE de subida — ¿está aplicada YA en el NAS la canonización de identidad?
>
> **Estado al 2026-08-28: NO.** El NAS corre imágenes anteriores al 2026-08-27 y su
> base tiene la identidad legacy **sin canonizar**. En local se hizo el 2026-08-27
> (commit `2462717`); el acta con cifras está en
> [`jobhunt_core/shadow/RUNBOOK.md` §7](../jobhunt_core/shadow/RUNBOOK.md).
>
> **Mientras este gate diga NO, la ÚNICA secuencia autorizada para subir imágenes es
> la §5.3, entera y en su orden.** La actualización rutinaria de §5.4 queda
> **prohibida**: empieza por recrear la aplicación, y eso arranca los escritores del
> código nuevo sobre identidades viejas. El código nuevo ya emite la identidad
> canónica, así que esa primera cosecha produce **a la vez pérdida silenciosa de
> ofertas y duplicación del corpus** — dos ramas distintas cuyo peor caso es su suma
> (razonamiento medido en el encabezado de
> `backend/scripts/g3_canonizacion_identidad_arbeitnow_jobgether.sql`).
>
> **Este documento tenía el orden al revés** (auditoría externa R2 P1-3): mandaba
> recrear en §5.3 y solo después, en §5.4, avisaba de que la canonización exige los
> workers parados. `Recreate` de Container Station levanta solos `swissjob-worker` y
> `swissjob-core-worker` (`restart: unless-stopped` en `docker-compose.qnap.yml`), así
> que seguir el único orden ejecutable documentado abría exactamente la ventana que el
> propio documento declaraba obligatorio evitar. El orden lo fija ahora una guarda
> ejecutable de la suite: `jobhunt_core/tests/test_deploy_order.py`. Y como sus
> postcondiciones seguían siendo prosa que no paraba nada (R3 P1-1), la secuencia la
> ejecuta `backend/scripts/nas_cutover.sh`, cuyo fallo cerrado demuestra etapa por etapa
> `jobhunt_core/tests/test_deploy_cutover_failclosed.py`.

### 5.1 Build local + tar

```bash
cd ~/Public/SwissJob

# Si solo cambió backend
docker build -t swissjob-backend:prod -f backend/Dockerfile.prod backend/
docker save swissjob-backend:prod -o /tmp/swissjob/swissjob-backend.tar

# Si solo cambió frontend (recompilar tras editar /frontend)
docker build -t swissjob-frontend:prod -f frontend/Dockerfile.prod frontend/
docker save swissjob-frontend:prod -o /tmp/swissjob/swissjob-frontend.tar

# El core va SIEMPRE con su SHA horneado (§1.1): sin el build arg la imagen
# hornea `unknown` y las sondas responden `authoritative: false`.
RELEASE_SHA=$(git rev-parse --short HEAD) \
  docker compose -f docker-compose.prod.yml build core-migrate
docker save swissjob-core:prod -o /tmp/swissjob/swissjob-core.tar
```

⚠ `docker-compose.prod.yml` construye el backend con `INSTALL_BROWSERS=false`. El
worker del NAS ejecuta los scrapers Playwright: si rebuildeas el backend desde ahí,
constrúyelo con `INSTALL_BROWSERS=true` (ver el comentario del servicio `worker` en
`docker-compose.qnap.yml`).

### 5.2 Transferir al NAS — solo COPIAR (aquí no se carga ni se arranca nada)

```bash
scp /tmp/swissjob/swissjob-backend.tar  Ricardo@capsule:/share/Public/swissjob/
scp /tmp/swissjob/swissjob-frontend.tar Ricardo@capsule:/share/Public/swissjob/
scp /tmp/swissjob/swissjob-core.tar     Ricardo@capsule:/share/Public/swissjob/

# El cuerpo ejecutable de §5.3, su COORDINADOR y las dos copias SQL: sin los
# tres no hay maniobra. `cutover_coordinador.py` viaja al MISMO directorio que
# el script, que es donde este lo busca (§5.3, invariante 1).
ssh Ricardo@capsule 'mkdir -p /share/Public/swissjob/scripts'
scp backend/scripts/nas_cutover.sh \
    backend/scripts/cutover_coordinador.py \
    backend/scripts/g3_canonizacion_identidad_arbeitnow_jobgether.sql \
    backend/scripts/g6_canonizacion_identidad_irishjobs.sql \
    Ricardo@capsule:/share/Public/swissjob/scripts/
ssh Ricardo@capsule 'chmod +x /share/Public/swissjob/scripts/nas_cutover.sh'
```

**Precondiciones del host, comprobables ANTES de la ventana de mantenimiento.**
Las tres son fallo cerrado: si alguna no se cumple, la maniobra no arranca — y es
mucho mejor saberlo ahora que con los servicios ya parados.

```bash
ssh Ricardo@capsule 'command -v python3'          # runtime del coordinador
ssh Ricardo@capsule 'mkdir -p /var/lock/jobhunt-cutover && \
                     test -w /var/lock/jobhunt-cutover && echo RAIZ-OK'
ssh Ricardo@capsule 'ls -l /share/Public/swissjob/scripts/cutover_coordinador.py'
```

La raíz de cerrojos se instala **una vez** y no es configurable por invocación:
es lo único que garantiza que dos operadores cualesquiera sobre la misma base
resuelvan el mismo fichero. Si un operador no puede escribir ahí, se le arreglan
los permisos — no se le da otra ruta.


### 5.3 Secuencia única de mantenimiento (canonización + subida)

#### Invariantes operativos — leer antes que los pasos

Antes que los pasos, las **cinco propiedades** que la maniobra debe conservar. No son un
resumen de lo que hace el script: son la especificación contra la que se le juzga, y el
motivo por el que un arreglo se considera cerrado o no. Cuatro rondas de auditoría
externa reabrieron los mismos cinco puntos porque el comportamiento correcto se venía
descubriendo defecto a defecto; quedan fijados aquí, y **toda regresión nueva tiene que
poder señalar el invariante que defiende**.

| # | Invariante | Recurso protegido | Estados válidos | Frontera irreversible | Evidencia exigida | Ante fallo | Clases de equivalencia probadas |
|---|---|---|---|---|---|---|---|
| **1** | **Un solo cerrojo por recurso.** La clave es el **`system_identifier` del servidor** (identidad canónica, no el alias con que se le nombre) más `PG_DB`, y **nada más**: ni la copia, ni `BACKUP_DIR`, ni `WORK_DIR`, ni `LOCK_DIR`, ni el contenedor, ni el modo, ni el operador, ni la hora. La **raíz** es una constante del coordinador, sin knob | la **base**, no el archivo de copia | tomado / libre | cualquier `RENAME`, `DROP`, `CREATE`, `pg_restore` | la ruta del cerrojo, impresa por el coordinador | sin runtime del coordinador **no arranca**; raíz inaccesible ⇒ **para**, nunca elige otra | restore A × restore B con copias distintas · cutover × restore · restore × cutover · `BACKUP_DIR`, `WORK_DIR`, `LOCK_DIR` y alias de contenedor distintos · sin runtime · raíz inaccesible · dueño muerto (el núcleo lo suelta) |
| **2** | **Durabilidad antes que irreversibilidad.** Todo artefacto necesario para recuperar está sincronizado **antes** del primer paso sin vuelta atrás | la unidad de copia (volcado + manifiesto + 5 sidecars) y el checkpoint | — | Paso 4c y el `RENAME` de la marcha atrás | `sync` presente y con salida 0 | un solo helper `sincronizar_o_morir`; si falta o falla, se aborta **antes** de la mutación | fallo de `sync` en el sellado de la copia (⇒ no hay 4c) · fallo de `sync` en el checkpoint (⇒ no hay `RENAME`) |
| **3** | **Restauración reanudable desde todo estado.** Desde cualquier fase no terminal, repetir el MISMO comando converge o falla cerrado con diagnóstico inequívoco | la base y su estado previo apartado | `INICIO` · `APARTADA` · `DESTINO_CREADO` · `RESTAURADO` · `VERIFICACION_FALLIDA` · `VERIFIED` | el `RENAME` que aparta la base | el checkpoint, junto a la copia y sincronizado | ninguna fase no terminal puede repetir para siempre el mismo trabajo fallido | muerte antes y después de cada transición · pérdida de `WORK_DIR` · verificación en rojo tras restore completo · reanudaciones **consecutivas** hasta el estado terminal |
| **4** | **Evidencia causal y nueva del planificador.** El verde exige una evidencia **creada durante el sondeo** y **ligada al despacho observado** | la capacidad «beat despacha y el worker ejecuta» | — | abrir el servicio a los usuarios | un `Sending due task shadow-sample-outbox-lag` nuevo **y** una muestra nueva de `outbox_lag_p99` | nunca `max(ts) > t0`: se compara contra una línea base tomada en el propio `t0`. El ping y `beat: Starting` son **diagnóstico**, no prueba | beat ausente · worker vivo sin beat · otra cadencia despachada · muestra independiente · muestra **futura** preexistente · sampler sin muestra · sampler **con** muestra nueva |
| **5** | **Runbook único.** El cuerpo contiene la regla vigente; no hay fe de erratas ni dos procedimientos | quien ejecuta la maniobra | — | — | el documento se lee **linealmente**, como una receta | el texto sustituido se **borra**, no se anota encima | revisión lineal desde el preflight hasta el rollback |

Y una regla que atraviesa a las cinco: **fallo cerrado**. Cualquier ambigüedad,
herramienta ausente o evidencia malformada detiene la maniobra. Sobre datos
irreemplazables, no arrancar es barato.

> **Lo que los dobles NO pueden demostrar.** La suite ejercita el programa de verdad,
> pero con `docker` y `psql` simulados. Quedan para el rehearsal sobre la copia
> desechable del NAS: que `flock` exista en ESE QNAP, que un `sync` falle de verdad por
> E/S o espacio agotado, que la precondición del hash dé **0** sobre la copia fresca,
> que el `pg_restore` del corpus real entre en la ventana, y que el beat despache en el
> hardware real. La lista exacta está en `AUDITORIA_EXTERNA_R5_REHEARSAL_2026-08-28.md`.

Una sola maniobra, siete pasos, en este orden. **Cada paso tiene una postcondición que
es una condición de EJECUCIÓN, no una nota: si no cuadra, el procedimiento SALE distinto
de cero y no hay paso siguiente** — todos los pasos anteriores al 4 son reversibles y el
4 no lo es.

**El cuerpo ejecutable de esta sección es `backend/scripts/nas_cutover.sh`**, versionado
con el repo y copiado al NAS en §5.2. Cada paso de abajo documenta lo que el script hace
y **qué asertaría para parar**; los bloques de comandos son los que el script ejecuta,
no una segunda copia que haya que teclear. Antes existían como prosa y una auditoría
externa (R3 P1-1) demostró ejecutándolos que ninguno paraba nada: con los cinco
escritores vivos la postcondición del Paso 1 salía `0`, con el volcado roto quedaba un
`.gz` válido y vacío, y con la segunda copia SQL abortada tras confirmar la primera la
secuencia seguía adelante — el estado que este mismo documento declara irreparable.

```bash
ssh Ricardo@capsule
cd /share/Public/swissjob/scripts

./nas_cutover.sh cutover     # Pasos 1–6. Para en la primera desviación.
# → Container Station UI → Applications → swissjob → ⋮ → Recreate (Paso 7)
./nas_cutover.sh smoke       # Paso 7. Solo entonces se abre a los usuarios.

./nas_cutover.sh restaurar   # marcha atrás verificada (ver «Marcha atrás» más abajo)
```

**Ensáyala antes sobre una restauración desechable del backup del NAS**, no sobre la
base viva: restaura la copia de §7 en una base nueva (`swissjob_ensayo`) y recorre los
pasos 4, 5 y 6 contra ella:

```bash
ENSAYO=1 PG_DB=swissjob_ensayo \
  CORE_DSN=postgresql+asyncpg://jobhunt_core:…@postgres:5432/swissjob_ensayo \
  ./nas_cutover.sh cutover
```

`ENSAYO=1` se salta los pasos 1 y 3 (no para producción ni recarga imágenes) y **exige**
`CORE_DSN`: el módulo del Paso 5 saca su DSN de los `--env-file`, que apuntan a la base
viva, así que un «ensayo» sin esa variable escribiría en producción.

**Cómo se comprueba ese aislamiento** (auditoría externa R4 P1-1 — la guarda anterior
comparaba el DSN por SUFIJO, así que `…/swissjobhunter?ssl=require` la esquivaba y
llegaba al Paso 5 **en firme** sobre la base viva; con `#fragmento` y con
percent-encoding, igual):

1. el DSN se **parsea**, y solo se admite UNA forma:
   `esquema://[usuario[:clave]@]host[:puerto]/base[?parámetros]`. Se rechazan los
   fragmentos, las rutas de más de un segmento, los esquemas que no son de PostgreSQL y
   los parámetros que pueden **redefinir el destino** (`dbname`, `host`, `service`…: solo
   se permiten `ssl*`, `connect_timeout`, `application_name`, `target_session_attrs`);
2. el nombre de base se **decodifica** y tiene que ser exactamente `PG_DB`, distinto de
   `PG_DB_PROD`; el host, exactamente `CORE_DSN_HOST` (por defecto `postgres`);
3. y **antes de la primera escritura** —con `ENSAYO=1` y sin él— el script ejecuta una
   **sonda de destino**: pide a `psql` y al módulo `jobhunt_core.shadow.identidad_destino`
   —que resuelve el DSN igual que el one-shot del Paso 5— la identidad
   `base|oid|arranque del postmaster en UTC`, y para si no coinciden. Una cadena bien
   formada no demuestra a qué base se conecta el proceso; esto sí.

**Las cifras del NAS serán distintas a las locales** (otro corpus): el script las MIDE
allí y aserta contra lo que él mismo midió — no lleva ninguna constante de corpus. Las
del acta local sirven para reconocer la FORMA del resultado, nunca como valor esperado.

Ventana estimada: 20–40 min con la aplicación caída. Por SSH `docker compose` no
funciona (§0.3): todo va con `docker` directo o por la UI de Container Station.

#### Paso 1 — Detener todo escritor y proyector

`docker stop` es suficiente y no lo revierte `restart: unless-stopped`: esa política
NO rearranca lo que se paró a mano (a diferencia de `always`). `swissjob-postgres` y
`swissjob-redis*` se quedan EN MARCHA — la maniobra los necesita.

```bash
docker stop swissjob-backend swissjob-worker \
            swissjob-core-api swissjob-core-worker swissjob-core-capture
```

- `swissjob-backend` lleva dentro el scheduler APScheduler; el local se dejó vivo
  porque nadie usaba la web, pero aquí se para: su API también escribe.
- `swissjob-core-worker` lleva el **beat embebido** — es el proyector de la sombra.
- `swissjob-core-capture` escribe en `jobhunt.shadow_change_log`. Parado, el slot
  `jobhunt_shadow` **retiene WAL**: otra razón para que la ventana sea corta. Al
  rearrancar lo reproduce (RPO=0).

**Aserción** — ninguno de los cinco puede seguir en `docker ps`. Se comprueba la
presencia, no la palabra `Up`: un contenedor `Restarting` tampoco está parado y también
escribiría. Si alguno sigue vivo, el script sale 1 y no hay Paso 2.

#### Paso 2 — Copia de seguridad RESTAURABLE, con `public` **y** `jobhunt`

El dump por defecto de §7 se hace con el rol `swissjob`; si ese rol no puede leer el
esquema `jobhunt`, el backup no sirve para esta maniobra y hay que repetirlo con la
credencial de `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/.env.core.admin.prod`.

```bash
docker exec swissjob-postgres \
  pg_dump -U swissjob -Fc -Z 6 swissjobhunter > "$parcial"
docker exec -i swissjob-postgres pg_restore -l < "$parcial"   # verificación
docker exec -i swissjob-postgres sha256sum   < "$parcial"     # sello
```

**La base ENTERA, sin `-n public -n jobhunt`.** Comprobado el 2026-08-28 contra el corpus
real (SOLO LECTURA): un volcado por esquemas **no lleva `CREATE EXTENSION vector`** —las
extensiones no son objetos de esquema— y sí lleva un `DROP SCHEMA public` que la propia
extensión bloquea. Con la base entera el archivo es autosuficiente. La aserción de los dos
esquemas sigue siendo la misma: el índice tiene que traer tablas de `public` **y** de
`jobhunt` (16 y 50 en el corpus local).

**Formato `custom` (`-Fc`), no SQL plano** (auditoría externa R4 P1-4). El `.sql.gz`
anterior *parecía* una copia y no lo era: la recuperación que documentaba §7
(`gunzip … | psql`) devuelve **0** sobre una base poblada, escupe `ERROR: … already
exists` y deja datos de los DOS estados **mezclados** — reproducido el 2026-08-28 en una
base desechable. El `-Fc` es el único formato que `pg_restore` aplica en **una sola
transacción** (`--exit-on-error --single-transaction`): o entra entero o no entra nada.

**Aserción** — el volcado va a un fichero TEMPORAL y solo gana su nombre definitivo
(`pre_canonizacion_<sello>.dump`) si `pg_dump` devolvió 0, si **`pg_restore -l` lee el
archivo entero** (la verificación la hace la herramienta que va a restaurarlo: `gzip -t`
solo validaba el envoltorio) y si su índice trae tablas de los DOS esquemas. Sin `-t` en
`docker exec` y **sin tubería**: `pg_dump | gzip` devolvía el estado de `gzip`.

Junto a la copia quedan además `…​.dump.manifiesto` (sha256, número de tablas por esquema,
base de origen y las cinco cifras de la medición ANTES) y `…​.dump.pares` / `…​.dump.juicios`
(las identidades que resolvían antes del corte). Son lo que `restaurar` compara para
poder afirmar que la vuelta atrás **volvió**, y viven junto al backup y no en `/tmp`.

#### Paso 3 — Cargar la imagen nueva SIN arrancar servicios

`docker load` sustituye el tag; **no toca contenedores**, y los que escriben están
parados desde el Paso 1. No se recrea nada todavía.

```bash
docker rmi swissjob-core:prod; docker load -i swissjob-core.tar        # ídem backend y frontend
docker run --rm --entrypoint sh swissjob-core:prod -c 'cat /opt/jobhunt-release/RELEASE'
```

**Aserción** — los tres tar existen, las tres imágenes quedan cargadas y la del core
sabe nombrar su release. Si dice `unknown` se construyó sin el build arg (volver a
§5.1) y el script para: esa imagen respondería `authoritative: false`. La release
medida aquí se guarda y es la que el smoke del Paso 7 exigirá.

#### Paso 4 — Las dos copias SQL: primero en seco, luego en firme

**4a. Ensayo en seco de LAS DOS.** Los ficheros del repo terminan en `ROLLBACK;`: tal
cual son un ensayo que imprime su informe sin tocar nada.

```bash
docker exec -i swissjob-postgres psql -U swissjob -d swissjobhunter \
  -v ON_ERROR_STOP=1 -X -q -A -t -F '|' -f - < "$f" > "$salida" 2> "$salida.err"
```

**Aserción** — el estado de salida es el de `psql`, no el de nada más. El runbook
canalizaba a `tee` y `tee` devuelve 0 aunque `psql` aborte (`false | tee /dev/null` → 0),
así que el bucle continuaba. Además, si el informe dice que la fusión descartaría
`match_results` **con señal del usuario**, el script PARA: es una decisión humana y hay
que repetir a mano con `PERMITIR_SENAL_USUARIO=1` tras revisarla.

**4a′. La TRANSFORMACIÓN que declaran los ensayos, y la precondición que la hace
verificable** (auditoría externa R5 P1-A). Además del enclavamiento, cada ensayo en seco
emite en su informe el mapa exacto de los supervivientes:

```text
IDENT|remap|<hash viejo>|<hash canónico>
```

Es lo que el Paso 6 necesita para construir el estado **esperado** de las etiquetas en
vez de conformarse con «no se ha perdido ninguna». Se declaran **solo los
supervivientes** y no el mapa entero: el clon se BORRA en el PASO 6 y su hash ya no se
puede reconstruir desde ninguna fila, así que sus `job_ref` **no** se remapean (su slot
de sombra tampoco se reapunta: lo cierra el `op=D`). Declarar el mapa completo produciría
un manifiesto esperado que la maniobra no cumple.

El script valida el mapa antes de seguir: los dos lados md5, ningún hash mapeado a sí
mismo, ningún `old_hash` con dos destinos y ningún destino que sea a la vez origen (un
remapeo encadenado dependería del orden de aplicación).

Y mide una **precondición**: `public.jobs` no puede tener filas que no reproduzcan su
hash (`md5(titulo|empresa|url) <> hash`). El Paso 5 no lee este mapa — lo **reconstruye**
de `jobs` —, y esa reconstrucción coincide con los supervivientes **solo** si hoy no hay
ya filas así; cada una metería en `canon_map` un remapeo fantasma que ningún ensayo
declaró. Medido contra producción el 2026-08-26 (SOLO SELECT): **0 de 10.805**. Se vuelve
a medir aquí, antes de escribir nada, porque parar antes del 4c es barato y después no.

**4b. 🚫 Enclavamiento sin marcha atrás — ¿hay cohortes dedup SELLADAS afectadas?**
Las dos mitades NO comparten transacción, y la segunda aborta *fail-closed* si una
cohorte sellada tiene pares que re-mapear. Commitear la primera con la segunda
condenada a abortar deja esos `job_ref` apuntando a **otras ofertas**, y `core0025` los
hace inmutables: **no se pueden reparar**. Por eso el preflight de **las dos** copias y
esta comprobación van ANTES de confirmar la primera.

**La cifra la declara CADA ensayo en seco, no el script** (auditoría externa R4 P1-2).
Antes el script traía su propia consulta: contaba cualquier par de cohorte sellada con un
lado presente en alguna de las tres fuentes, **sin preguntar si G3/G6 iba a cambiar ese
ref**. Era un segundo oráculo, aproximado y distinto del mapa exacto que los propios SQL
calculan — y medido en local el 2026-08-28 (SOLO SELECT) contaba **67** pares mientras los
mapas de G3+G6 remapean **0** refs: el procedimiento habría parado sin motivo, y el
remedio que sugería (cargar una cohorte nueva) podía dejarlo bloqueado para siempre.

Ahora cada script emite en su informe, desde su PROPIA `g3_map`, el concepto

```text
enclavamiento: refs de cohortes SELLADAS que ESTE script remapea|<n>
```

con el mismo filtro que el guard `_require_no_frozen_affected` del módulo del Paso 5
aplica sobre su `canon_map`: cohortes **AFECTADAS**, no cohortes selladas.

**Aserción: la suma de los dos informes es cero.** Cualquier fila ⇒ el script PARA. Y si
un informe **no trae el concepto**, también para: no se confirma nada sin ese dato. La
única salida es cargar una cohorte NUEVA con los refs canónicos y retirar la vieja del
gate; el sello existe justo para que el acta no se reescriba.

> **Cuidado con el `67`** (auditoría externa R5 P2-1). Los dos párrafos anteriores hablan
> de DOS consultas distintas y el `67` es de la **retirada**: la consulta antigua del
> script contaba 67 pares en local, y el concepto nuevo que declaran los ensayos —el que
> el cutover asierta— **daba 0 en esa misma medición**. Aquí no se publica ninguna cifra
> como valor esperado del NAS: allí el script la mide y **para si no es 0**. Leer «esta
> consulta devuelve 67» en un paso de NO-GO llevaría a aceptar como esperado justo el
> valor que el script tiene que rechazar.

**4c. En firme.** Solo si 4a y 4b salieron limpios. El `COMMIT` va en una **copia**,
nunca en el fichero versionado:

```bash
sed 's/^ROLLBACK;$/COMMIT;/' "$f" > "$f.commit.sql"   # exactamente un COMMIT;
```

**Aserción** — un solo `COMMIT;` en la copia, estado de salida de `psql` comprobado en
cada una, y las cifras del informe en firme **idénticas** a las del ensayo de 4a
(comparación automática de los informes, no un vistazo). Si la SEGUNDA falla, el
mensaje ordena RESTAURAR la copia del Paso 2 (`./nas_cutover.sh restaurar`): la
primera ya está confirmada. Y también se comparan las IDENTIDADES que cada script
declara (`IDENT|desaparece|…`, `IDENT|canonico|…`): si el conjunto de hashes cambia entre
el ensayo y la aplicación, el Paso 6 estaría verificando otra cosa.

#### Paso 5 — La otra mitad: `canonical_refs` con la imagen nueva, one-shot

Con los escritores **todavía parados**. Es un contenedor efímero de la imagen recién
cargada — no arranca ningún servicio. El script descubre el nombre real de la red
(Container Station la prefija con el de la aplicación) inspeccionando
`swissjob-core-migrate`, y para si no lo consigue; se puede forzar con `CORE_NET=…`.

```bash
$CORE_RUN python -m jobhunt_core.shadow.canonical_refs --dry-run   # mide, no escribe
$CORE_RUN python -m jobhunt_core.shadow.canonical_refs             # aplica
```

**Aserción** — el JSON de la aplicación cuadra con el del `--dry-run` salvo la bandera
`dry_run` (comparación automática), y una tercera pasada en seco devuelve
`filas_canonizadas_en_legacy: 0`: el módulo es idempotente y si no lo quedó, hay que
restaurar.

**Aserción adicional (R5 P1-A) — el mapa de este módulo ES el declarado en 4a′.** El
manifiesto esperado del Paso 6 se construye con el mapa de G3/G6, pero quien mueve los
`job_ref` es este módulo, que **no lee ese mapa**: lo reconstruye de `jobs`. Si el
`filas_canonizadas_en_legacy` del `--dry-run` no es exactamente el número de
`IDENT|remap|` declarados, el Paso 5 movería etiquetas que el Paso 6 no podría distinguir
de una permuta, y el script PARA **antes de aplicarlo** (aún no ha escrito nada; la
salida es restaurar la copia del Paso 2).

#### Paso 6 — Verificar antes de dejar entrar a nadie

Todo `SELECT`, con los escritores aún parados, y **con aserciones**: el script mide el
estado ANTES (justo después del Paso 3) y lo compara con el de después usando las
cifras y las **identidades** de los informes en firme del Paso 4. Nada aquí se
inspecciona a ojo.

| # | Qué mide | Aserción del script |
|---|---|---|
| a | slots huérfanos de las tres fuentes canonizadas (`source_listings` sin `jobs.hash`) | `después = antes + Σ «sombra: slots de clones»`. Sube por los clones borrados, y **solo** por ellos: si subiera en miles sería el fallo que el PASO 7c de los scripts evita |
| b | `labeled_judgments` y cuántos resuelven a un `source_listing` legacy | `resuelven = juicios`: ningún juicio puede dejar de resolver |
| c | pares con sus DOS refs resueltos | no puede BAJAR respecto a lo medido antes |
| d | `count(*)` de `public.jobs` | `después = antes − Σ «clones fusionados»` |
| **b′** | **manifiesto de juicios `set_id\|job_ref\|relevance\|source`** | **igualdad EXACTA** con el manifiesto ESPERADO = el de antes con el mapa de 4a′ aplicado |
| **c′** | **manifiesto de pares `pair_id\|source\|verdict\|refA\|refB`** (refs normalizados menor/mayor) | **igualdad EXACTA** con el esperado — una permuta no declarada es roja aunque conserve el `pair_id` |
| **b″** | juicios que resuelven, con la clave que les dará la transformación | ninguno que resolvía puede dejar de resolver |
| **c″** | pares con sus dos refs resueltos | ninguno que resolvía puede dejar de resolver |
| **e** | los `IDENT\|desaparece\|<hash>` que declararon los dry-runs | ninguno puede seguir en `public.jobs` |
| **f** | los `IDENT\|canonico\|<hash>` que declararon los dry-runs | todos tienen que existir en `public.jobs` |

**Por qué b′/c′/e/f y no solo a–d** (auditoría externa R4 P1-3). Las cuatro primeras
comparan **cantidades**, y una pérdida se compensa con una ganancia distinta. Reproducido
el 2026-08-28 en una base desechable: mutando las `source_listings` de un par positivo
conocido (`pair_duplicate_A_B`) a otro par (`pair_distinct_C_D`), las cuatro fórmulas
salen idénticas —`SLOTS 0→0`, `JOBS 4→4`, `PARES 1→1`, `JUICIOS 0→0`— mientras el par que
importaba **deja de resolver**.

**Y por qué el manifiesto es SEMÁNTICO y no una lista de filas** (auditoría externa R5
P1-A). La primera versión de b′/c′ etiquetaba la **fila**, no la entidad ni la
transformación, y fallaba en las **dos** direcciones:

- **falso verde** — el de pares guardaba solo `pair_id`. Un par que sigue resolviendo
  pero cuyos **dos lados** pasan a vacantes distintas no cambiaba el fichero: cantidades,
  resolubilidad y manifiesto pasaban mientras cambiaba justo la materia etiquetada.
- **falso rojo** — el de juicios guardaba `set_id|job_ref`, y el remapeo **correcto** del
  Paso 5 cambia el ref: `comm -23` declaraba perdido el valor antiguo aunque la etiqueta
  siguiera unida a la MISMA vacante. El procedimiento habría parado una transformación
  correcta, justo después de la parte irreversible.

Ahora el manifiesto lleva la etiqueta **entera** y se compara por **igualdad exacta**
contra el manifiesto **esperado**, que se construye aplicando al de ANTES el mapa
`IDENT|remap|` de 4a′. El remapeo previsto se acepta; cualquier permuta no declarada se
rechaza, y el rojo nombra las dos direcciones (lo que falta y lo que sobra sin declarar).
La resolubilidad se comprueba **aparte y en una sola dirección** porque no es simétrica:
un juicio que apuntaba al hash de un clon puede EMPEZAR a resolver tras el remapeo, y
exigir igualdad ahí sería otro falso rojo.

Los manifiestos se guardan ordenados con la colación de C (`LC_ALL=C sort`), y los dos
refs de cada par se normalizan (menor\|mayor) con esa **misma** comparación de bytes, para
que el orden de los lados no pueda ser jamás la diferencia entre los ficheros. Una copia
viaja junto al backup —junto con las guardas de inmutabilidad— y es lo que `restaurar`
usa para certificar la vuelta atrás.

Las consultas están en el script y verificadas ejecutándolas (SOLO `SELECT`) contra la
base local el 2026-08-28. **Sus resultados en el NAS serán otros**: los mide allí.
Cualquier desviación ⇒ el script PARA y el remedio es **restaurar la copia del Paso 2**
(`./nas_cutover.sh restaurar`) antes de arrancar nada.

#### Marcha atrás — `./nas_cutover.sh restaurar`

Es la ÚNICA salida de emergencia del procedimiento, así que tiene que funcionar. La que
documentaba §7 no lo hacía (R4 P1-4). Esta:

```bash
./nas_cutover.sh restaurar                       # usa el BACKUP del estado.env del cutover
./nas_cutover.sh restaurar /ruta/pre_…​.dump      # o el que se le pase
```

1. exige el `…​.dump.manifiesto` y sus sidecars (pares, juicios, resuelven y guardas), y
   que la copia sea de ESTA base (`DUMP_PG_DB`);
2. recalcula el **sha256** y lo compara con el sello, y vuelve a leer el índice con
   `pg_restore -l` (número de tablas por esquema incluido);
3. comprueba el **sello del conjunto de sidecars** (`SIDECARS_SHA256`): son ellos los
   que deciden qué significa «VERIFIED», así que van sellados como una unidad con la
   copia y alterar uno no puede cambiar el criterio en silencio;
4. toma el **cerrojo de la base** — `$LOCK_DIR/nas_cutover.<PG_DB>@<PG_CONTAINER>.cerrojo`,
   **el mismo** que toma el `cutover` y **antes** de cualquier acción operacional. Lo que
   hay que proteger no es el archivo de copia sino el recurso destructivo: `cutover` y
   `restaurar` ejecutan `RENAME`, `DROP`, `CREATE` y `pg_restore` sobre la MISMA base.
   Con un cerrojo por copia (R6 P1-1) dos restauraciones con nombres de dump distintos
   llegaban las dos a `VERIFIED` sobre `swissjobhunter`, y un cutover y una restauración
   no se veían entre sí. Y con el cerrojo bajo `$BACKUP_DIR` (R7 P1-2) volvía a pasar lo
   mismo sin más que cambiar el directorio de copias, así que su ruta **ya no se deriva
   de ningún artefacto de la maniobra**: sale de una escalera fija —`/var/lock`,
   `/var/tmp`, `/tmp`— o de `LOCK_DIR` si se fija a mano, en cuyo caso hay que fijarlo
   **igual en todas las invocaciones** y el script lo avisa. Los checkpoints siguen
   siendo **por copia**, que es lo que sí distingue una de otra;
5. **para los CINCO escritores** y comprueba que están parados (restaurar con uno vivo
   deja el estado a medias en cuanto escriba);
6. escribe un **checkpoint** durable y **después** aparta la base rota con
   `ALTER DATABASE … RENAME TO <base>_previa_<sello>` —no la borra— y crea una nueva
   vacía con la misma codificación, colación y propietario;
7. `pg_restore --exit-on-error --single-transaction` sobre esa base vacía: o entra entera
   o no entra nada; y devuelve el límite de conexiones que tenía la base;
8. y **después** vuelve a medir y compara con el manifiesto pre-corte: las cinco cifras,
   `cmp` a `cmp` los cuatro manifiestos, los metadatos de la base y las **guardas de
   inmutabilidad**. Solo entonces marca `VERIFIED`. Si algo no cuadra, sale 1 y **no**
   marca nada.

**Por qué es una máquina de estados y no una secuencia** (auditoría externa R5 P1-B). La
versión anterior conservaba la base rota —no había pérdida física— pero el **nombre** de
la base apartada vivía solo en una variable del proceso. Un `SIGKILL` entre el `RENAME` y
el `CREATE DATABASE` —corte de corriente, `docker kill`, OOM killer— borraba a la vez el
destino esperado y el conocimiento para continuar: la siguiente invocación abortaba con
«no existe la base». Reproducido: `EXIT_CODE=137` en la primera invocación y
`EXIT_CODE=1` en la segunda. **Los traps no valen**: `SIGKILL` y un reinicio no los
ejecutan.

Lo que vale es que el estado esté **fuera** del proceso:

- **cerrojo de la base** `$LOCK_DIR/nas_cutover.<PG_DB>@<PG_CONTAINER>.cerrojo` con
  `flock`, que es **obligatorio**: el núcleo lo suelta aunque el proceso muera de
  `SIGKILL`, así que no hay huérfanos que heredar. **Si el host no lo trae, la maniobra
  PARA** (R7 P1-3). Había un repuesto por `mkdir`+PID y se retiró: ganar el cerrojo con
  `mkdir` es atómico, pero *limpiar* uno huérfano no lo es —dos procesos leen el mismo
  PID muerto, borran uno detrás de otro y crean el directorio los dos—, y ningún remiendo
  arregla eso sin atomicidad real. La limpieza de un cerrojo obsoleto es **manual y
  auditada**. Comprueba `command -v flock` en el QNAP **antes** de la ventana de
  mantenimiento: es un requisito, no un detalle;
- **checkpoint** `<dump>.restauracion`, escrito **atómicamente** (`.tmp` + `mv`, que es
  `rename(2)`) **antes** del `RENAME`, con copia, sello, base destino, nombre de la base
  previa, atributos y fase. Vive junto a la copia y **no** en `WORK_DIR`, que está en
  `/tmp` — un ramdisk que un reinicio del NAS vacía. El `sync` posterior al `mv` es
  **precondición**, no cortesía: separa «publicado» de «sobrevive al corte», y si falta
  o falla se **aborta antes** del `RENAME` en vez de continuar (R6 P1-2);
La **máquina de estados completa**, que es el invariante 3 hecho tabla. Cada fase se
escribe DESPUÉS de su postcondición y ANTES de la mutación siguiente, y de ninguna fase
no terminal se sale repitiendo el mismo trabajo fallido:

| Fase | Qué garantiza | Qué hace el rerun | Siguiente |
|---|---|---|---|
| *(sin checkpoint)* | nada todavía | mide, aparta y empieza | `INICIO` |
| `INICIO` | están leídos los atributos y **elegido** el nombre de la base apartada, aún sin renombrar | si el destino existe, lo aparta; si no, resuelve por catálogo | `APARTADA` |
| `APARTADA` | el `RENAME` ocurrió: el estado previo está a salvo con nombre conocido | crea el destino vacío | `DESTINO_CREADO` |
| `DESTINO_CREADO` | existe la base destino, vacía y con los atributos del original | ejecuta `pg_restore` | `RESTAURADO` |
| `RESTAURADO` | la copia entró **entera** (`--single-transaction`) | **solo verifica** — es la única fase que puede saltarse `pg_restore` | `VERIFIED` o `VERIFICACION_FALLIDA` |
| `VERIFICACION_FALLIDA` | el destino está completo pero **no** es el del manifiesto pre-corte | **recrea el destino y vuelve a restaurar** — nunca re-verifica lo mismo (R7 P1-5) | `VERIFIED` o de nuevo `VERIFICACION_FALLIDA` |
| `VERIFIED` | manifiestos, metadatos y guardas cuadran | re-comprueba en modo blando; si el estado se rompió otra vez, abre un ciclo NUEVO conservando las dos bases | terminal |

- **resolución por catálogo** al arrancar: solo destino ⇒ empezar; solo previa ⇒ seguir
  creando y restaurando; **las dos** ⇒ el destino está a medias y se **recrea** antes de
  repetir `pg_restore` (el estado bueno está entero en la previa, así que lo incompleto no
  se conserva); ninguna ⇒ abortar sin adivinar;
- la **fase** se escribe DESPUÉS de cada postcondición, nunca antes: el checkpoint no
  promete lo que no pasó.

Consecuencia operativa: **el mismo comando, repetido, converge a `VERIFIED` sin una
sola sentencia SQL a mano — o falla cerrado diciendo por qué.** Las dos mitades
importan (R8 P2). Repetir arregla lo que era *transitorio*: un corte, un `SIGKILL`, un
disco que se llenó, una conexión que quedó viva. **No arregla una incompatibilidad
determinista**: si la copia o el manifiesto no cuadran con el estado que describen,
cada intento volverá a restaurar y volverá a dar el mismo rojo, con el checkpoint en
`VERIFICACION_FALLIDA`. Eso es correcto —es fail-closed, no un bucle silencioso— pero
la acción no es relanzar: **si la misma divergencia aparece dos veces, para y
diagnostica la copia y el manifiesto**, que es donde está el problema. El mensaje
nombra exactamente qué no cuadra. Regresión: se mata el grupo de
procesos en los seis bordes (antes y después del `RENAME`, en el `CREATE`, después del
`CREATE`, durante y después del `pg_restore`) y se re-ejecuta hasta `VERIFIED`; se borra
`WORK_DIR` entre medias; se comprueban las cuatro concurrencias sobre la misma base
(restauración×restauración con copias distintas, cutover×restauración,
restauración×cutover y las dos con `BACKUP_DIR` distintos), que sin `flock` no arranca
ninguno de los dos subcomandos, que un `sync` que falla no deja ocurrir el `RENAME` **ni
alcanzar el Paso 4c**, y que una verificación en rojo tras `RESTAURADO` queda anotada
como `VERIFICACION_FALLIDA` y el rerun **restaura de nuevo** en vez de re-verificar el
mismo destino roto (R7 P1-5).

La base `…_previa_<sello>` **no se borra sola**, ni siquiera tras `VERIFIED`. Y si el
estado se volviera a romper después, una nueva invocación abre un ciclo NUEVO que
**aparta** el destino dañado en vez de borrarlo: se conservan las dos bases.

**Por qué se recrea la base y no se usa `--clean --if-exists`.** Probado el 2026-08-28
restaurando un volcado del corpus REAL en una base desechable: sobre una base ya poblada
—que es el caso que importa— `pg_restore --clean` muere en

```text
ERROR:  cannot drop inherited constraint "offer_embeddings_…_pkey"
```

porque `jobhunt.offer_embeddings_*` son PARTICIONES y `--clean` no sabe soltar sus
constraints heredadas. Funcionaba sobre una base vacía y fallaba justo en la marcha atrás
real. El RENOMBRE, en lugar de un `DROP DATABASE`, deja el estado roto entero y
recuperable mientras el operador no lo borre a mano: si la restauración fallara, no se ha
perdido nada.

**Y sin paralelismo de mantenimiento.** La base nueva se crea con
`ALTER DATABASE … SET max_parallel_maintenance_workers = 0` mientras dura la restauración:
el índice HNSW de `offer_embeddings` se construye en paralelo y pide un segmento de
memoria compartida de ~64 MB que NO cabe en el `/dev/shm` por defecto de Docker (64 MB, y
ningún compose del proyecto fija `shm_size`). Medido: con el valor por defecto la
restauración del corpus real aborta con `could not resize shared memory segment`; con 0
entra entera en 13 s. Al terminar se hace `RESET`.

⚠ **El slot lógico de la sombra NO sobrevive.** La base restaurada es NUEVA (otro OID), así
que `jobhunt_shadow` se queda con la base apartada mientras `jobhunt.shadow_capture_state`
vuelve del volcado: `core-capture` arrancaría con estado registrado y slot AUSENTE y
aborta —correctamente— con «continuidad WAL perdida». **Antes del Recreate** hay que
ejecutar el rollback/replay de `jobhunt_core/shadow/RUNBOOK.md` §3 (parar el consumidor,
truncar staging, re-crear el slot y re-backfill por snapshot). El script lo recuerda al
terminar.

Los escritores quedan PARADOS a propósito: se arrancan con el Recreate de Container
Station, no aquí.

Ensayado de punta a punta el 2026-08-28 contra un PostgreSQL **desechable** (contenedor
`postgres:16` efímero, jamás la base viva): huella del contenido antes del corte
`049209e9…`, cutover completo, fallo simulado después de la canonización (borrado de
`labeled_judgments`, corrupción de dos filas y una fila basura nueva) y `restaurar` →
huella `049209e9…` otra vez, **idéntica**, con el estado roto apartado en
`…_previa_<sello>`. Y falla cerrada con la copia alterada un byte (`sha256 … ≠
manifiesto …`) y con un escritor vivo.

Aparte, contra el **corpus real** (volcado SOLO LECTURA de `swissjobhunter`, restaurado en
una base desechable): 66 tablas, 127 MB, restauración en 13 s con `--exit-on-error
--single-transaction`, `md5` del conjunto de `jobs.hash` idéntico al del origen, mismos
conteos de `source_listings`, `labeled_dedup_pairs`, `labeled_judgments` y cohortes
selladas, y las guardas de `core0025` **vivas** tras restaurar (el `UPDATE` sobre un par
congelado sigue abortando).

#### Paso 7 — Recrear y smoke (y solo ahora)

Container Station UI → Applications → swissjob → **⋮ menú** → **Recreate**. Mantiene
los volúmenes (`pgdata`, `redisdata`, `hfcache`, `core_hf_cache`): Alembic aplica lo
que falte al arrancar y el modelo de embeddings no se vuelve a descargar (<60 s).

```bash
./nas_cutover.sh smoke
```

**Aserción (7a) — estado ESTRUCTURADO de los SEIS contenedores.** No se lee el texto de
`docker ps` sino `docker inspect -f '{{.State.Status}}|{{…Health.Status}}|{{.Image}}'`
(auditoría externa R4 P1-5: el filtro miraba si el estado **empezaba** por `Up`, y
`Up 3 minutes (unhealthy)` empieza por `Up` — el smoke devolvía 0 con el capturador
enfermo, es decir, con el CDC caído). Para cada uno:

- estado exactamente `running` — ni `exited`, ni `restarting`, ni ausente;
- si el contenedor **tiene healthcheck**, `healthy` (backend, core-api, core-capture y
  frontend lo tienen; los dos workers, no);
- y el **ID de imagen** exactamente el que cargó el Paso 3 para su tag. Antes se podía
  cargar una imagen equivocada pero saludable sin atestación equivalente a la del core.

La lista es `SERVICIOS_IMAGEN` e incluye **`swissjob-frontend`**, que no está en
`ESCRITORES` (no se para porque no escribe) pero sin el cual no hay UI que abrir.

**Aserción (7b) — sondas ACOTADAS de lo que no tiene healthcheck.** `ps` no existe en
esas imágenes (comprobado), así que la sonda de proceso es funcional:

- `swissjob-core-worker` y `swissjob-worker`: `celery -A <app> inspect ping -d
  celery@$(hostname) -t 15` **dirigido** al nodo de ESE contenedor — un `inspect ping` a
  secas lo contesta cualquier worker del broker y pasaría con este muerto;
- CDC: el slot `jobhunt_shadow` tiene que estar **`active`** (hay consumidor conectado) y
  su retraso, medido dos veces con `SLOT_ESPERA` segundos de separación, o **baja** o está
  por debajo de `SLOT_LAG_MAX` (16 MiB por defecto). Un slot activo que solo acumula WAL
  es el capturador atascado.

**Aserción (7c) — `/v1/ready` cumple las cuatro condiciones a la vez**, o el script sale 1:

- `status: ready` — **no `ok`**. La postcondición decía `ok` y la API contractual
  devuelve `ready` desde siempre (R3 P2-1): un cutover correcto habría terminado en
  falso rojo justo después de la parte irreversible. La constante vive en
  `jobhunt_core/api/main._READY_STATUS`, el script la lleva en `READY_STATUS_ESPERADO`
  y `jobhunt_core/tests/test_deploy_order.py` impide que diverjan.
- `authoritative: true` — si es `false`, §1.1 dice qué mirar; **no** es autorización
  para operar mientras siga en false.
- `alembic` igual al `alembic_expected` que publica `/v1/health` del mismo proceso
  (medido allí, no copiado aquí).
- `release` igual al `RELEASE` horneado que se leyó en el Paso 3.

**Aserción (7d) — Celery BEAT vivo** (auditoría externa R5 P1-C). El smoke daba **verde**
con el worker vivo y el beat **ausente**: `running`, la imagen correcta y el ping dirigido
los cumple un worker arrancado **sin `-B`**, porque el ping prueba el **consumidor** y no
el **planificador**. Reproducido: un worker sin `-B` con cola exclusiva vacía contesta
`pong` y `1 node online`. Y beat es quien manda las **nueve cadencias** —muestreador,
salud del slot, proyector, despacho del outbox, purga de idempotencia y cierre de ciclo
(`jobhunt_core/shadow/RUNBOOK.md` §5)—, que el propio runbook documenta que pueden morir
con el worker vivo.

La postcondición es **funcional**, y sus dos señales tienen que ser de la **misma
capacidad** (auditoría externa R6 P1-3). La primera versión admitía *cualquiera* de las
cuatro cadencias de 5 min en el log y medía **solo** `outbox_lag_p99` detrás: un
`Sending due task shadow-project` más una muestra entrada por una ejecución independiente
—una cola anterior, una mano, otro planificador— daba **verde** aunque el beat actual no
despachara el muestreador nunca. Reproducido. Lo que se exige ahora es:

- `beat: Starting` en el log de `swissjob-core-worker` (arrancó alguna vez);
- dentro de **dos cadencias de cinco minutos**, un `Sending due task` **nuevo**
  (`docker logs --since`, no una traza de hace horas) de **`shadow-sample-outbox-lag`**
  (`BEAT_CADENCIA`), y
- una muestra de `outbox_lag_p99` en `jobhunt.shadow_cycle_metrics` con **marca de tiempo
  posterior al inicio del sondeo** — la `ts` que escribe el propio muestreador, no un
  contador que cualquiera puede subir.

Así el planificador **manda** esa cadencia y el worker la **ejecuta**: es una capacidad,
no dos coincidencias.

Que `Config.Cmd` traiga `-B` se imprime como **diagnóstico** —explica el rojo en un
segundo— pero **no decide nada**: no prueba que beat siga vivo. El chequeo va el último de
los cuatro porque es el único que espera: los rojos baratos salen antes. **El smoke puede
esperar**; abrir con el planificador muerto es peor que unos minutos más de mantenimiento.
Se ajusta con `BEAT_ESPERA` (660 s por defecto), `BEAT_SONDEO`, `BEAT_CONTENEDOR` y
`BEAT_CADENCIA`.

Después imprime `docker logs --tail 50` de `swissjob-core-capture` y de
`swissjob-worker`. Eso es **evidencia para el acta, no postcondición**: las
postcondiciones son 7a, 7b, 7c y 7d, que sí paran. Con el smoke en verde el gate de la
cabecera de §5 pasa a **SÍ** y las siguientes subidas usan §5.4.

### 5.4 Actualización rutinaria — SOLO con el gate de §5 en SÍ

§5.1 → §5.2 → cargar las imágenes (`docker load`) → Container Station UI →
Applications → swissjob → **⋮ menú** → **Recreate** → el smoke del Paso 7.

Mantiene los volúmenes; migraciones nuevas se aplican solas en el arranque (Alembic
en `backend`, `core-migrate` en el core). **Tiempo esperado**: <60 s gracias a
`hfcache`.

---

## 6. Troubleshooting

| Síntoma | Causa probable | Acción |
|---|---|---|
| `Failed to create application "swissjob". ... container swissjob-backend is unhealthy` y al ver logs el último mensaje es `[entrypoint] Aplicando migraciones Alembic...` con traceback `asyncpg.exceptions.InvalidPasswordError` | `alembic.ini` con `sqlalchemy.url` hard-coded, o desincronización entre `POSTGRES_PASSWORD` y `DATABASE_URL` en `.env.prod`, o YAML del compose con literal distinto del `.env.prod` | 1. Verifica que la imagen tiene el fix: `docker run --rm --entrypoint sh swissjob-backend:prod -c 'grep sqlalchemy.url alembic.ini'` debe dar `driver://user:pass@localhost/dbname`. Si no, rebuild. 2. `grep -E "^POSTGRES_\|^DATABASE_URL" .env.prod` — passwords coinciden. 3. `grep environment docker-compose.qnap.yml` — no debe haber password literal en postgres. |
| Backend `unhealthy` >90s tras arranque limpio | Ya NO debería pasar por el modelo (carga en background desde 2026-07-18). Si ocurre, es otra cosa (BD, Redis) | `docker logs -f swissjob-backend`: `Application startup complete.` debe salir en segundos; `Embedding model warmed up` llega después sin bloquear. Si el startup no completa, mira BD/Redis. |
| Frontend devuelve 502 | Backend aún no healthy | `docker logs swissjob-backend` y esperar. Tras pasar healthy, refrescar. |
| Postgres exited al arrancar | Permisos volumen o init-pgvector inaccesible | Verifica que `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/docker/postgres/init-pgvector.sql` existe y es legible. |
| Worker no procesa jobs (queue crece) | Redis no conecta o tarea falla | `docker logs swissjob-worker` — buscar tracebacks. Verificar `redis-cli ping` desde dentro: `docker exec swissjob-worker redis-cli -h redis ping`. |
| 0 jobs en Matches tras 6h | Scheduler dispatcha pero scrapers o providers fallan | `docker logs swissjob-worker` filtrar por errores de provider/scraper. Probablemente `CircuitBreaker` abierto en alguno. |
| `unknown shorthand flag: 'f' in -f` en SSH | `docker compose` no disponible para tu usuario | Usa Container Station UI para `up`/`down`/`recreate`. Para todo lo demás, comandos `docker` directos (ver sección 4). |
| `WARNING: Error loading config file: ... permission denied` | Cosmético — Docker CLI no lee config del usuario | Ignorable. Los comandos funcionan. |
| Healthcheck Container Station rojo pero `/health` responde 200 | Caché de Container Station tras un `up` fallido | Stop + Recreate desde UI. |
| `Error response from daemon: ... bind: address already in use` en swissjob-frontend | Puerto del host ya en uso por otro servicio QNAP | `ss -tlnp \| grep :<puerto>` para identificar. Actualmente el frontend está mapeado a `4000:80` porque 8080 y 8090 están ocupados por QTS. Si 4000 también se ocupa, cambia a otro y actualiza `BACKEND_CORS_ORIGINS` en `.env.prod` (incidencia #7). |

---

## 7. Backups

> **Formato `custom` (`-Fc`), no SQL plano, y sin tuberías.** Auditoría externa R4 P1-4:
> la receta anterior (`pg_dump | gzip` y `gunzip | psql`) tenía los dos defectos que ya
> se corrigieron en el Paso 2 del cutover. La tubería devuelve el estado del ÚLTIMO
> comando, así que un `pg_dump` roto dejaba un `.gz` válido y vacío; y la restauración
> sobre una base poblada devuelve **0**, escupe `ERROR: … already exists` y deja datos de
> los DOS estados **mezclados** — reproducido el 2026-08-28 en una base desechable
> (`RESTORE_PIPELINE_EXIT=0`, 8 errores, `public 1,2` y `jobhunt 10,20` conviviendo).

### Backup manual

```bash
mkdir -p /share/Public/backups/swissjob
f=/share/Public/backups/swissjob/db-$(date +%Y%m%d-%H%M).dump

# Sin `-t` (un TTY reescribe el volcado) y SIN tubería: el estado es el de pg_dump.
docker exec swissjob-postgres \
  pg_dump -U swissjob -Fc -Z 6 swissjobhunter > "$f.parcial" || {
    rm -f "$f.parcial"; echo "pg_dump FALLÓ: no hay copia" >&2; exit 1; }

# La verificación la hace la herramienta que va a RESTAURARLA.
docker exec -i swissjob-postgres pg_restore -l < "$f.parcial" > "$f.toc" || {
    rm -f "$f.parcial" "$f.toc"; echo "copia corrupta" >&2; exit 1; }

mv "$f.parcial" "$f"                                       # el nombre solo lo gana lo verificado
docker exec -i swissjob-postgres sha256sum < "$f" | awk '{print $1}' > "$f.sha256"
```

La base ENTERA, sin `-n`: un volcado por esquemas no lleva `CREATE EXTENSION vector` y sí
un `DROP SCHEMA public` que la extensión bloquea. Si el rol `swissjob` no puede leer
`jobhunt`, el índice no traerá sus tablas y hay que repetirla con la credencial de
`.env.core.admin.prod`.

### Retención y programación — decisión vigente 2026-09-13

ADR-07 sustituye la receta semanal/90 días: backups diarios para el objetivo RPO
de 24 h, retención máxima de **7 días**, temporales **48 horas** y excepciones de
rollback individualizadas con vencimiento (máximo 7 días). Directorios 0700 y
archivos 0600; no registrar credenciales ni contenido personal en logs/Git.

NO usar búsquedas recursivas con `-delete`. El mecanismo local
`scripts/backup_retention.py` opera sobre un inventario explícito de rutas,
fechas originales, tamaños y huellas, en ensayo por defecto. Registrar cada
backup completo/verificado; re-registrarlo no puede ampliar su caducidad.
Antes de retirar uno antiguo comprobar la integridad de su sustituto. Si falla
el reemplazo, preservar el último recuperable y declarar retención incumplida.

**Implantación operativa pendiente de verificación:** no asumir que una tarea QNAP
existe por estar descrita aquí. Comprobar identidad de ejecución, última copia
válida, vencidos, código de salida y alarma. Están preparados y probados los caminos
de éxito/fallo de `scripts/nas_backup_daily.sh`; `nas_install_backup_cron.sh` requiere
administrador autenticado y conserva los demás trabajos. NO está instalado.
El propietario difiere expresamente el cron al cierre final (13-09-2026), incluida
su primera ejecución y alarma. No modificar el cron ahora. Hasta entonces hay
retención manual, no garantía de RPO diario automatizado. La autorización posterior
permitió retirar 7 backups NAS vencidos, 9 dumps locales y el clúster desechable de
restore; las copias NAS vigentes se conservan. Detalle, evidencia y límites:
[E.13](DESPLIEGUE_E13_2026-09-13.md).

El inventario vigente de supresiones se custodia fuera del dump antiguo. Véase
[Borrado coordinado y restauraciones](BORRADO_COORDINADO_E13.md). Mientras exista una
copia afectada, el borrado de backups sigue pendiente, aunque el borrado vivo termine.

### Restore

```bash
# 1. PARAR LOS CINCO ESCRITORES (no dos): backend y worker escriben, pero core-api,
#    core-worker y core-capture también, y el capturador además consume el WAL.
docker stop swissjob-backend swissjob-worker \
            swissjob-core-api swissjob-core-worker swissjob-core-capture

# 2. Comprobar el sello y que el archivo se lee entero.
f=/share/Public/backups/swissjob/db-YYYYMMDD-HHMM.dump
test "$(docker exec -i swissjob-postgres sha256sum < "$f" | awk '{print $1}')" \
     = "$(cat "$f.sha256")" || { echo "la copia NO cuadra con su sello" >&2; exit 1; }
docker exec -i swissjob-postgres pg_restore -l < "$f" > /dev/null || exit 1

# 3. APARTAR la base (no borrarla) y crear una vacía igual. `--clean` NO sirve aquí:
#    muere en las constraints heredadas de las particiones de jobhunt.offer_embeddings.
p="docker exec -i swissjob-postgres psql -U swissjob -d postgres -v ON_ERROR_STOP=1 -X -q"
$p -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity
       WHERE datname='swissjobhunter' AND pid<>pg_backend_pid()"
$p -c 'ALTER DATABASE swissjobhunter RENAME TO swissjobhunter_previa'
$p -c "CREATE DATABASE swissjobhunter TEMPLATE template0 ENCODING 'UTF8'
       LC_COLLATE 'en_US.utf8' LC_CTYPE 'en_US.utf8' OWNER swissjob"
$p -c 'ALTER DATABASE swissjobhunter SET max_parallel_maintenance_workers = 0'

# 4. TODO O NADA (`--single-transaction` implica `--exit-on-error`).
docker exec -i swissjob-postgres pg_restore -U swissjob -d swissjobhunter \
  --exit-on-error --single-transaction < "$f"
$p -c 'ALTER DATABASE swissjobhunter RESET max_parallel_maintenance_workers'

# 5. NO arrancar todavía. Con el esquema de borrado coordinado desplegado,
#    re-aplicar el inventario VIGENTE de supresiones (fuera del dump restaurado),
#    sanear core + BFF y verificar la confirmación de `swissjob-live` (la copia
#    CDC y su réplica `swissjob-cdc` se retiraron en D3, 2026-11-26).
#    BORRADO_COORDINADO_E13.md contiene el procedimiento y su estado de implantación.
#    Sin inventario válido o procedimiento probado: conservar aislamiento.
# 6. Solo después: re-bootstrap controlado y arranque. La base apartada es otra
#    copia personal: registrar su vencimiento/propósito antes de conservarla.
```

⚠ `max_parallel_maintenance_workers = 0` no es cosmético: el índice HNSW en paralelo pide
~64 MB de memoria compartida y el `/dev/shm` por defecto de Docker mide justo 64 MB.
⚠ ~~El slot lógico `jobhunt_shadow` se queda con la base apartada~~ — **BORRADO el
2026-09-23** (retenía 40 GB de WAL sin consumidor; acta en
`docs/audits/POINT4_CUTOVER_2026-09-22.md`). Lo que sigue describe el mecanismo
para el slot vigente `jobhunt_shadow_r5_rehearsal`: sin el §3 del RUNBOOK,
`core-capture` aborta con «Estado registrado pero slot AUSENTE».

⚠ Durante el cutover no se teclea nada de esto: la marcha atrás es
`./nas_cutover.sh restaurar` (§5.3), que hace estos pasos con cerrojo y checkpoint
durable —de modo que un `SIGKILL` a mitad se reanuda re-lanzando el MISMO comando— y
**además** verifica contra el manifiesto pre-corte que el estado restaurado es el de
antes, incluidas las guardas de inmutabilidad.

---

## 8. Recursos esperados

- **CPU**: <10% idle. Picos cuando corre matching (LLM rerank vía Groq), o
  scraping con Playwright (Chromium headless).
- **RAM** (steady state):
  - postgres: ~150 MB
  - redis: ~50-200 MB
  - backend: ~1.8-2.0 GB (el modelo embedding pesa ~500 MB en memoria, más
    2 workers gunicorn)
  - worker: ~600 MB
  - frontend (nginx): ~10 MB
  - **TOTAL**: ~2.5-3 GB
- **Disco**:
  - Imágenes Docker: ~4 GB (backend con Playwright es pesado)
  - `pgdata`: crece ~50-100 MB/semana
  - `redisdata`: <100 MB
  - `hfcache`: ~120 MB constante
- **Red**: Tailscale ~50-100 KB/s en uso normal, picos durante fetch/scraping.

---

## 9. Apéndice — Bitácora de incidencias resueltas

> Registro histórico de los problemas reales encontrados en el despliegue
> de primera puesta en producción (mayo-junio 2026). Documenta el síntoma,
> el log real, el diagnóstico y la fix aplicada. Sirve como referencia
> si vuelven a aparecer.

### Incidencia #1 — `InvalidPasswordError` por desincronización de credenciales

**Fecha**: 2026-05-31. **Estado**: ✅ resuelto.

**Síntoma en Container Station**:
```
Failed to create application "swissjob". Error message: operateApp action
[--project-name swissjob up -d --remove-orphans] failed: exit status 1:
... Container swissjob-postgres Healthy
Container swissjob-backend Starting
Container swissjob-backend Waiting
Container swissjob-backend Error
Container swissjob-backend Error dependency failed to start:
container swissjob-backend is unhealthy
```

**Log real del backend** (último `docker logs swissjob-backend`):
```
File "/usr/local/lib/python3.12/site-packages/asyncpg/connect_utils.py", line 1102, in __connect_addr
    await connected
asyncpg.exceptions.InvalidPasswordError: password authentication failed for user "swissjob"
[entrypoint] Aplicando migraciones Alembic...
```

**Causa raíz**: dos passwords distintos para Postgres conviviendo en el stack:

1. `docker-compose.qnap.yml` original tenía `POSTGRES_PASSWORD: "DkJMA6gl..."`
   literal en `environment:`.
2. `.env.prod` tenía `POSTGRES_PASSWORD=-dcOY0u_-...` distinto.

Postgres se inicializaba con (1), backend conectaba con (2) → mismatch.

**Fix**: el servicio `postgres` ahora usa `env_file:` (igual que backend y
worker) para garantizar fuente única. Eliminado el `environment:` literal.

```yaml
postgres:
  env_file:
    - /share/Public/swissjob/.env.prod    # antes: environment con valores literales
```

---

### Incidencia #2 — Container Station no expande `${VARS}` del compose

**Fecha**: 2026-05-31. **Estado**: ✅ resuelto.

**Síntoma**: el `docker-compose.prebuilt.yml` original usaba sustituciones
del compose:

```yaml
postgres:
  environment:
    POSTGRES_USER: ${POSTGRES_USER}
    POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    POSTGRES_DB: ${POSTGRES_DB}
```

Container Station QNAP NO ejecuta el preprocessor de Docker Compose CLI; lee
el YAML literal. Esas sustituciones quedan vacías al inicializar Postgres,
que falla al arranque o se inicializa con credenciales por defecto.

**Verificación**:
```bash
docker exec swissjob-postgres sh -c 'echo USER=$POSTGRES_USER PWD=$POSTGRES_PASSWORD'
# Sin la fix: USER= PWD=
```

**Fix**: sustituir `environment: ${VARS}` por `env_file:` con path absoluto.
En healthchecks usar `$$VAR` (doble dólar) para que el shell del contenedor
resuelva la variable en runtime:

```yaml
healthcheck:
  test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB"]
```

---

### Incidencia #3 — `alembic.ini` con `sqlalchemy.url` hard-coded

**Fecha**: 2026-06-01. **Estado**: ✅ resuelto (requirió rebuild de imagen).

**Síntoma**: tras resolver #1 y #2, Postgres ya arrancaba con el password
correcto (`docker exec swissjob-postgres env | grep PASSWORD` mostraba el
valor del `.env.prod`), pero el backend seguía dando exactamente el mismo
error en el log que la incidencia #1.

**Verificación que descartó cualquier otra causa**:
```bash
# Postgres OK con el password esperado
$ docker exec swissjob-postgres sh -c 'echo PWD=$POSTGRES_PASSWORD'
PWD=${POSTGRES_PASSWORD}

# .env.prod consistente (POSTGRES_PASSWORD y DATABASE_URL idénticos)
$ grep -E "^POSTGRES_|^DATABASE_URL" .env.prod
POSTGRES_USER=swissjob
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
POSTGRES_DB=swissjobhunter
DATABASE_URL=postgresql+asyncpg://swissjob:${POSTGRES_PASSWORD}@postgres:5432/swissjobhunter

# .env.prod limpio, sin CRLF ni BOM
$ cat -A .env.prod | grep PASSWORD
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}$       ← termina en $ (LF puro)
```

**Causa raíz**: el `entrypoint.sh` del backend ejecuta `alembic upgrade head`
ANTES de gunicorn. Alembic leía `sqlalchemy.url` del fichero `alembic.ini`:

```ini
# backend/alembic.ini (versión original con el bug)
sqlalchemy.url = postgresql+asyncpg://swissjob:swissjob_dev_2024@postgres:5432/swissjobhunter
```

→ Alembic ignoraba la env var `DATABASE_URL` y usaba el password hard-coded
de desarrollo. En local funcionaba porque el postgres de dev usa también
`swissjob_dev_2024`, pero en producción siempre falla.

**Fix** (requiere rebuild del backend):

[backend/alembic/env.py](../backend/alembic/env.py):
```python
from config import settings

# Override del sqlalchemy.url del .ini con la URL que viene de pydantic-settings
# (env vars > .env > defaults). Una sola fuente de verdad.
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)
```

[backend/alembic.ini](../backend/alembic.ini):
```ini
# antes: sqlalchemy.url = postgresql+asyncpg://swissjob:swissjob_dev_2024@...
sqlalchemy.url = driver://user:pass@localhost/dbname   # placeholder inocuo
```

**Verificación post-rebuild**:
```bash
docker run --rm --entrypoint sh swissjob-backend:prod \
  -c 'grep sqlalchemy.url alembic.ini; grep set_main_option alembic/env.py'

# Debe salir:
#   sqlalchemy.url = driver://user:pass@localhost/dbname
#   config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)
```

---

### Incidencia #4 — `docker compose` no disponible por SSH

**Fecha**: 2026-06-01. **Estado**: ✅ workaround documentado.

**Síntoma**:
```
[Ricardo@Capsule swissjob]$ docker compose -f docker-compose.qnap.yml down
WARNING: Error loading config file: open /share/CACHEDEV1_DATA/.qpkg/container-station/homes/Ricardo/.docker/config.json: permission denied
unknown shorthand flag: 'f' in -f
See 'docker --help'.
```

**Causa**: el plugin `compose` (marcado `compose*` en `docker --help` con
asterisco = external plugin) vive en
`/share/CACHEDEV1_DATA/.qpkg/container-station/homes/<user>/.docker/config.json`
con permisos restringidos. Sin ese config, Docker no descubre el plugin.

**Workaround**: usar Container Station UI para `up`/`down`/`recreate`. Para
todo lo demás (logs, exec, load, restart de un contenedor concreto, etc.) los
comandos `docker` directos sí funcionan. Ver sección 4.

---

### Incidencia #5 — Healthcheck del backend insuficiente para el primer arranque

**Fecha**: 2026-06-01. **Estado**: ✅ resuelto.

**Síntoma tras resolver #1, #2 y #3**: las migraciones Alembic se aplicaban
correctamente y el backend arrancaba, pero Container Station seguía marcando
el up como fallido. Sin embargo, `docker logs` confirmaba que el backend
estaba vivo y `/health` respondía 200.

**Cronología real** (timestamps del log):
```
13:57:49 — [entrypoint] Aplicando migraciones Alembic...
13:57:49 — INFO alembic.runtime.migration Running upgrade ... (19 migraciones, OK)
13:57:49 — [entrypoint] Arrancando: gunicorn main:app -w 2 -k uvicorn.workers.UvicornWorker
13:57:49 — Listening at: http://0.0.0.0:8000
13:57:49 — Booting worker with pid: 80
13:57:49 — Booting worker with pid: 81
...   ~4 min 40 s de carga del modelo embedding (silencio en logs)
14:02:27 — Application startup complete.
14:02:27 — "GET /health HTTP/1.1" 200
14:02:28 — Worker (pid:171) exited with code 23    ← reaper de gunicorn
```

**Análisis**:
- El healthcheck del YAML era `interval: 30s, retries: 3, start_period: 90s`
  → 90 + 3×30 = **180s** antes de abortar el up.
- El backend tardó **278s** en `Application startup complete.` (descarga del
  modelo embedding `paraphrase-multilingual-MiniLM-L12-v2`, ~120 MB).
- Container Station abortaba el up a los 180s, pero el backend seguía vivo.
- El `Worker pid 171 exited with code 23` fue colateral: el master gunicorn
  forkó un reemplazo creyendo que los workers originales estaban colgados,
  pero estos completaron a tiempo y el reemplazo se descartó. **No es un
  crash recurrente** — solo 2 líneas idénticas duplicadas por el reaper.

**Verificación**:
```bash
$ docker stats swissjob-backend --no-stream
CPU %     MEM USAGE / LIMIT     NET I/O         BLOCK I/O
0.39%     1.907GiB / 7.663GiB   456MB / 896kB   12.6GB / 808MB
# 456 MB de descarga = el modelo embedding bajándose en directo
```

**Fix**: subir `start_period` y `retries` para acomodar el primer arranque.

```yaml
backend:
  healthcheck:
    interval: 30s
    timeout: 5s
    start_period: 360s    # antes: 90s
    retries: 5            # antes: 3
```

→ 360 + 5×30 = **510s** de margen. Holgado para descarga + carga + boot.

---

### Incidencia #6 — Re-descarga del modelo embedding en cada Recreate

**Fecha**: 2026-06-01. **Estado**: ✅ resuelto (relacionada con #5).

**Problema**: el modelo embedding (~120 MB) vivía dentro del filesystem del
contenedor (`/home/app/.cache/huggingface`). Cada `Recreate` desde Container
Station destruía y recreaba el contenedor → re-descarga + re-carga (4-5 min)
en cada despliegue.

**Fix**: volumen Docker persistente compartido entre backend y worker:

```yaml
backend:
  volumes:
    - hfcache:/home/app/.cache/huggingface

worker:
  volumes:
    - hfcache:/home/app/.cache/huggingface   # compartido

volumes:
  hfcache:
    driver: local
```

**Resultado**:
- **Primer arranque** (volumen vacío): 4-5 min (descarga + carga).
- **Recreates posteriores**: <60 s (carga directa del volumen).

---

### Incidencia #7 — Puerto del frontend ocupado por servicios internos de QTS

**Fecha**: 2026-06-01. **Estado**: ✅ resuelto.

**Síntoma**: tras resolver #5 y #6 (backend healthy, worker started), Container Station falla al levantar el frontend:

```
Container swissjob-frontend Starting
Error response from daemon: driver failed programming external connectivity
on endpoint swissjob-frontend (...): failed to bind port 0.0.0.0:8080/tcp:
listen tcp4 0.0.0.0:8080: bind: address already in use
```

**Causa raíz**: el host del NAS ya tiene otros servicios QTS escuchando en los puertos comunes. Verificamos en orden:

- **8080**: ocupado (panel interno de QTS).
- **8090**: ocupado (otro panel interno).
- **4000**: libre.

QNAP usa abundantemente el rango 8000-9000 según los paquetes instalados (Helpdesk, QMailAgent, etc.). Elegir un puerto "no obvio" reduce probabilidades de colisión.

**Diagnóstico**:
```bash
docker ps --filter "publish=<puerto>" --format 'table {{.Names}}\t{{.Image}}\t{{.Ports}}'
ss -tlnp 2>/dev/null | grep :<puerto>   # o netstat -tlnp si ss no está
```

**Fix aplicada**: puerto del frontend a **4000** en los tres compose files y `BACKEND_CORS_ORIGINS` del `.env.prod`.

```yaml
frontend:
  ports:
    - "4000:80"   # antes: "8080:80"
```

```env
BACKEND_CORS_ORIGINS=["http://capsule.tailebc81d.ts.net:4000"]
```

**Acceso final**: `http://capsule.tailebc81d.ts.net:4000`.

---

### Resumen — cambios netos en el código

| Fichero | Cambio | Razón |
|---|---|---|
| [backend/alembic/env.py](../backend/alembic/env.py) | `config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)` | #3 |
| [backend/alembic.ini](../backend/alembic.ini) | Placeholder inocuo | #3 |
| `docker-compose.qnap.yml` (retirado) | `env_file:` postgres + `$$VAR` en healthcheck + `start_period: 360s` + `hfcache` | #1, #2, #5, #6 |
| `docker-compose.prod.yml` (retirado) | Mismo conjunto de fixes | #1, #2, #5, #6 |
| ~~docker-compose.prebuilt.yml~~ | Retirado el 2026-09-28 (T13 §4) | — |

Todas las incidencias están además resumidas en la memoria persistente de
Claude Code (fuera del repo, en
`~/.claude/projects/-home-lothar-Public-SwissJob/memory/qnap_container_station.md`)
para que el asistente las recuerde en futuras sesiones sin tener que releer
este doc completo.

---

## 7. El Portfolio en el mismo NAS (añadido 2026-09-23)

El Portfolio (`/home/lothar/Public/ReactPortfolio`, **tres repositorios git distintos**:
`backend/` → `ReactPortfolioServer`, `frontend/` → `ReactPortfolio`, y `/home/lothar/Public`
como raíz) comparte el NAS y lee el mismo feed del core. Su ventana «AI Job Match» es la
que el propietario llama así — no es la `/match` de SwissJob.

| Qué | Dónde |
|---|---|
| Compose vigente | `$E/portfolio.configured.yml`, proyecto `portfolio`, servicio `backend` (contenedor `portfolio_backend`) |
| Imagen | `portfolio-backend:<tag>`, construida desde `git archive` del commit del **backend** con **`--build-arg APP_DIR=/release`** |
| Por qué `/release` | el compose fija `working_dir: /release` y lanza `./scripts/docker-entrypoint.sh` en relativo. Con el `WORKDIR /app` por defecto del Dockerfile **el contenedor no arranca** (`stat ./scripts/docker-entrypoint.sh: no such file`). Ocurrió el 23-09: ~1 min sin servicio, restaurado desde la copia `.before` |
| Migraciones | las aplica el entrypoint (`alembic upgrade head`) **antes** de uvicorn; no hay paso manual |
| Salud | `GET /health` (no `/api/v1/health`); «Startup completed» en el log |
| Frontend | **Cloudflare Pages desde GitHub** (`ReactPortfolio`): sin `push` no hay despliegue. `VITE_API_BASE_URL` se fija en Pages |
| Recreación | mismo patrón: `.before`, sólo la línea `image:`, `stop -t 120 backend && up -d --no-deps backend` |

Recibo del despliegue de `enrich-32fe475` (títulos traducidos y resúmenes) en
`$E/audit-fixes-20260923/portfolio-backend-deploy.receipt`.
