# CLAUDE.md — SwissJobHunter

> Proyecto: Agregador de búsqueda de empleo con IA para Suiza.
> Multi-portal, multi-idioma (DE/FR/EN/IT). Webapp standalone multi-usuario.
> Ver `PORTALES_EMPLEO_SUIZA.md` para especificaciones completas (2200+ líneas).
>
> **Revisado contra el código el 2026-10-20 (DT-148 F1).** Se corrigió lo que
> describía un árbol que ya no existe: los providers y scrapers del BFF, la CDC
> sombra, `job_matcher` y diez módulos más, las cadencias de cosecha, las
> cabezas de migración, los contadores de tests y el comando de los tests del
> núcleo (que ya no trae `pytest`). Lo verificado se cita con su fecha; si una
> cifra no la lleva, desconfía y mídela.
>
> ⚠ **AUDITORÍA DEL 2026-11-02 — `docs/audits/AUDITORIA_2026-11-02.md`.**
> 79 hallazgos nuevos, y **la revisión de arriba resultó NO ser suficiente**:
> varias de sus cifras llevaban fecha y aun así mentían. Lo corregido en este
> fichero va marcado con esa fecha. **La sección que decía «operación del NAS y
> rendimiento del feed NO se tocaron: siguen siendo ciertas» era FALSA** —
> `CORE_HTTP_TIMEOUT_SECONDS` vale 120 en producción y no 5, la topología de
> `deploy/nas/` está incompleta en dos sitios, el redis del BFF corre **sin
> contraseña**, el censo de complejidad omitía el único grado F del repo, y una
> credencial de producción llevaba semanas commiteada.
> **Plan priorizado de lo que queda: `docs/unificacion/PLAN_ATAQUE_2026-11-02.md`.**
> Lección de método que vale para el próximo que lea esto: en esa pasada la
> EJECUCIÓN desmintió tres cosas que parecían ciertas leyendo, y confirmó dos
> que parecían exageradas.
>
> **SHA citado de antes del 2026-12-09 → tradúcelo con
> `grep "^<sha>" docs/audits/MAPA_SHAS_REESCRITURA_2026-12-09.txt`.** Ese día se
> reescribió el historial para retirar una credencial (A-02): los SHA de docs,
> memoria y etiquetas de imagen `point5-*` anteriores ya no existen tal cual.

---

## Contexto rápido

- **Backend**: FastAPI + Celery + PostgreSQL (pgvector) + Redis
- **Frontend**: React + TailwindCSS v4 + Vite
- **Cosecha: NATIVA y ÚNICA del core.** En el BFF no queda NINGÚN productor:
  `backend/providers/` está **vacío** y de `backend/scrapers/` sólo sobrevive
  `swiss_schools_config.py`, que ya no es un scraper sino la tabla de los
  colegios vigilados. Las listas `LEGACY_DISABLED_*` NO existen: no hay nada
  que deshabilitar. Lo cosecha todo `jobhunt.harvest.dispatch_native` en tres
  cadencias (DT-147): **6 h** a las 01:30/07:30/13:30/19:30, **12 h** a las
  09:30/21:30 y **24 h** a las 23:30 (Europe/Zurich), una tarea acotada por
  scope. Medido en PRODUCCIÓN el 2026-10-20: 72 fuentes en el registro, **40
  con scope habilitado y 50 scopes**, 94.807 vacantes activas, ninguna fuente
  apagada por bloqueo. Actas: `docs/audits/POINT4_CUTOVER_2026-09-22.md` y
  DT-144/DT-145/DT-147 del ledger
- **Lo que el BFF SÍ ejecuta**: `swissjob-worker` corre `tasks.maintenance_tasks`
  (hoy sólo la purga de refresh caducados), `tasks.watchlist_tasks`,
  `tasks.alert_tasks`, `tasks.profile_tasks` y `tasks.language_tasks`.
  `tasks.profile_tasks` (análisis del CV) va por la cola `ai`: en local la
  atiende un contenedor aparte, `worker-ai` (concurrencia 1); en producción no
  existe y es el mismo `swissjob-worker` quien consume `-Q default,ai`.
  APScheduler despacha CUATRO citas: purga de refresh 03:45, idioma de títulos
  cada 5 min, salud de watchlist cada 6 h y alerta de profesor cada 6 h (que
  lee el CATÁLOGO DEL CORE, no `jobs`). El digest de watchlist se retiró
  (A-10, 2026-12-09): leía `match_results`, sin escritor
- **`jobs` es un ARCHIVO de sólo lectura.** Última alta en producción:
  11-10-2026; no tiene ningún escritor desde el corte de la cosecha. La siguen
  LEYENDO `routers/documents.py` y `tasks/watchlist_tasks.py`, y por eso no se
  borra. A-21 (2026-12-09) retiró el overlay local de feedback y el ajuste
  `CORE_FEEDBACK_ENABLED`: el core es el único escritor de feedback y
  `match_results` ya no tiene escritor latente. DT-148 retiró lo que la escribía o
  la barría: chequeo nocturno de URLs, limpieza de caducadas a 60 días, digest
  diario de matches y el vertical local de candidaturas (`job_applications`,
  con cero filas en toda su vida)
- **Core**: paquete `jobhunt_core/` — API v1 FastAPI (`core-api`, puerto 8003 en
  local) y Celery con **beat embebido** (`-B`). La agenda es `beat_schedule` en
  `jobhunt_core/celery_app.py` (15 entradas fijas y 1 condicional; la
  traducción de títulos salió del beat el 2026-12-16). Lo que no se ve leyéndola:
  `saved-searches-run-due` sólo entra con `CORE_SAVED_SEARCH_EXECUTION_ENABLED`
  (`False` por defecto, `'true'` en producción). Orden de las citas diarias: fusión de
  duplicados 00:30 (espera a que acabe la cosecha de las 23:30 y se salta la noche
  si a las 01:20 sigue) → archivado y cierre de desaparecidas 05:35 → purga
  FÍSICA de archivadas 05:50 (`vacancy_purge.py`; `CORE_VACANCY_PURGE_MODE`, por
  defecto `dry_run`: sólo cuenta y lo deja en el log) → materialización 06:15 →
  retención 06:40. La salud de la cosecha publica SIEMPRE el
  censo del parque, porque `alertas: []` sobre un parque medio invisible se leía
  como cosecha sana. Migraciones propias vía `core-migrate`; la cabeza al
  2026-12-16 es **`core0066`** (índices de FK para la purga; antes `core0064`, filtros de admisión) y la cadena NO va
  en orden numérico al final: `core0059 → 0062 → 0061 → 0060 → 0063 → 0064 → 0065 → 0066`.
  **En PRODUCCIÓN el worker está partido en tres** (`scripts/split_core_workers.py`):
  `swissjob-core-worker-r5`, `swissjob-core-harvest-worker-r5` y
  `swissjob-core-ops-worker-r5`; en local es uno solo. **La imagen del core es
  INMUTABLE** desde `ae7fbf2`: el compose base no monta `./jobhunt_core`, y para
  trabajar sobre el árbol hay que pedir el override
  `-f docker-compose.yml -f docker-compose.dev.yml` (ver «Perfiles de compose»)
- **La CDC sombra (Fase B) se RETIRÓ** el 2026-10-13 (`3ed6462`): no existen
  `jobhunt_core/shadow/`, el servicio `core-capture`, el slot lógico
  `jobhunt_shadow` ni el proyector. Lo único que sobrevive es el handler
  `providers/legacy_shadow.py`, que resuelve la identidad de las encarnaciones
  `legacy:*` que quedan en el corpus, y caduca con ellas (COTAS, ~enero 2027)
- **Matching activo: sólo `cosine-baseline:v1`** (2026-11-26). La híbrida v4, que
  no pasó su gate, se desactivó con `python -m jobhunt_core.policy_ctl declare`,
  que es la única autoridad de activación
- **«AI Job Match» es la ventana del PORTFOLIO** (`/home/lothar/Public/ReactPortfolio`, tres repos git
  distintos; frontend en Cloudflare Pages desde GitHub), no la `/match` de SwissJob. Lee el mismo
  feed del core. El título en inglés llega del core (`title_en`) y el resumen se sirve desde
  `job_enrichments`, sólo para lo que el panel muestra (2026-11-26);
  diagnóstico del panel de ofertas: `docs/audits/DIAGNOSTICO_PANEL_OFERTAS_2026-09-23.md`
- **Documentación de referencia**: **cotas aceptadas y decisiones deliberadas → `docs/COTAS_Y_DECISIONES.md`** (léelo ANTES de "arreglar" cualquier limitación: varias se intentaron cerrar y el intento fue peor que la cota); estado y contadores vigentes → `docs/unificacion/ESTADO_Y_HOJA_DE_RUTA.md` **§49** (2026-11-26; las secciones anteriores son fotos previas), qué queda abierto del plan de eficiencia → `docs/PLAN_ACCION_EFICIENCIA_2026-11-26.md` §0, y la deuda viva → `docs/unificacion/DEUDA_TECNICA.md` (DT-148 arriba, con lo ejecutado y lo abierto) — **si vas a RETOMAR DT-148, empieza por `docs/unificacion/DT148_RELEVO.md`**: estado exacto, orden recomendado, los comandos que funcionan de verdad (el de los tests del núcleo tiene tres condiciones y las tres hacen falta) y las trampas ya pisadas; core → `docs/unificacion/PLAN_UNIFICACION_JOBHUNTING.md` (§23–§24) y `docs/unificacion/CONTRATOS_FASE_A.md`, los tres en `/home/lothar/Public/`; legacy → `docs/`

---

## Puertos Docker (mapeados al host para evitar conflictos)

| Servicio   | Puerto host |
|------------|-------------|
| PostgreSQL | **5435**    |
| Redis      | **6380**    |
| Redis core | **6381** (solo loopback) |
| Backend    | **8002**    |
| Core API   | **8003**    |
| Frontend   | **5174**    |

> Servicios en conflicto en el host: 5433, 5434 (postgres), 6379 (redis), 5678 (n8n), 8001

**Desde el 2026-09-24 (T5/C7) todos salvo el frontend se publican en `127.0.0.1`**
vía `${HOST_BIND_IP:-127.0.0.1}`: `postgres` y `redis` escuchaban en `0.0.0.0`
—alcanzables desde toda la LAN— y `redis` además **sin contraseña**. Para abrirlos
a la red hay que escribir `HOST_BIND_IP=0.0.0.0` en el `.env`, a propósito.

Dos consecuencias para quien trabaje aquí:

- **`docker compose up` no arranca sin `POSTGRES_PASSWORD` ni `REDIS_PASSWORD`**
  en el `.env` (`${VAR:?}`, sin defecto publicado). El mensaje dice cuál falta.
- **No declares `REDIS_URL`, `CELERY_BROKER_URL` ni `CELERY_RESULT_BACKEND` en el
  `.env`.** `config.py` las construye desde `REDIS_PASSWORD`. Si las declaras,
  **pon la contraseña dentro**: Celery lee `CELERY_BROKER_URL` del ENTORNO y esa
  variable gana sobre el valor que le pasa el código — con la URL sin credencial
  el BFF entra y **los dos workers se quedan fuera**, en bucle de `NOAUTH`.

El arranque del BFF además **muere** si `DATABASE_URL` trae una contraseña de dev
o un marcador de plantilla, salvo `ALLOW_DEV_CREDENTIALS=true` (este `.env` lo
declara). `scripts/check_compose_exposure.py`, también en CI, impide que esto se
deshaga: puertos en loopback, ninguna contraseña publicada como defecto y `redis`
con `--requirepass`.

---

## Perfiles de compose — operativo vs. desarrollo (auditoría externa 2026-08-27, P1-3)

`docker-compose.yml` es el perfil **OPERATIVO**: los cuatro servicios del core corren
el código **de la imagen**, sin bind mount. `RELEASE_SHA` se hornea como build arg
(ARG → ENV en el Dockerfile) y **no** aparece en ningún `environment:`, para que no
pueda desligarse del código que identifica.

`docker-compose.dev.yml` es el perfil de **DESARROLLO** y hay que **pedirlo**:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml <cmd>
```

Devuelve los cuatro bind mounts y pone `CORE_CODE_MUTABLE=1`, con lo que `/v1/ready`
responde `authoritative: false`. **No** es un `docker-compose.override.yml` a propósito:
un override implícito se aplicaría también al desplegar y devolvería el defecto en
silencio; olvidarse del `-f` deja el perfil **seguro**, no el mutable.

**Qué cambia para quien trabaja aquí:** todo comando del core que deba ver el árbol de
trabajo —los tests, sobre todo— necesita los dos `-f`. Sin ellos se probaría el código
de la IMAGEN.

Identidad de la release, comprobable en vez de confiada:

```bash
curl -s localhost:8003/v1/health   # {"release": "<sha>", "alembic_expected": "…", "authoritative": true}
curl -s localhost:8003/v1/ready    # {"release": "<sha>", "authoritative": true, ...}
```

`authoritative: true` exige código inmutable (sin el override de desarrollo) **y** un
`release` nombrable: con `RELEASE_SHA=unknown` la comparación «todos publican el mismo
SHA» se cumpliría entre `unknown`s sin significar nada (auditoría G9 P2-A/P2-B).

`core-api` tiene además healthcheck de compose contra `/v1/ready` (sin él, la API
estuvo dos días en 503 sin que nadie se enterara). `prod` y `qnap` **SÍ** lo tienen (comprobado el 2026-09-24); el que **no** lo
tiene es `docker-compose.prebuilt.yml`.

### La etiqueta del compose puede mentir — compruébalo (H16, 2026-09-24)

`image: swissjob-core:dev` es una etiqueta **mutable**, y mientras no se recree
nada puede apuntar a una imagen distinta de la que corre. Pasó: los contenedores
del core corrían `swissjob-core:d908ea2` (08-09) mientras el compose apuntaba a
un build del 04-09; al recrear `core-api`, la imagen vieja se encontró una base
más nueva y quedó `not_ready`. **Cualquier `docker compose up -d` lo habría
hecho.** El sistema lo detectó —para eso está `/v1/ready`— pero sólo *después*, y
el único síntoma era un contenedor `unhealthy` en un `ps` que nadie mira.

```bash
python3 scripts/check_core_release.py   # tras cualquier up -d / build del core
```

Comprueba tres cosas, cada una con su motivo de fallo: (1) los tres servicios del
core corren **la misma imagen a la que resuelve el compose**; (2) `/v1/ready`
responde `ready` —la cabeza de alembic de la base casa con la que espera el
código—; y (3) la release es nombrable y el código inmutable.

**Todas las dependencias, también las transitivas, están fijadas en
`constraints.txt`** (`jobhunt_core/` y `backend/`, desde el 2026-12-02), que usan
las imágenes de producción y el CI con `-c`. Antes solo se fijaba lo directo y un
rebuild traía la última de lo demás: el 2026-11-26 entró así `kombu 5.7.0` y los
tres workers murieron al arrancar, y el 2026-12-02 habrían cambiado 24 paquetes del
BFF. Para subir una versión, edita su línea en `constraints.txt`; al añadir un
paquete a `requirements.txt`, regenera el fichero desde la imagen nueva (cabecera
del fichero). Tras desplegar el núcleo, busca igualmente `CRITICAL` en los logs de
los tres workers.

**Construye siempre con el SHA**, o la identidad no significa nada:

```bash
RELEASE_SHA=$(git rev-parse --short HEAD) docker compose build core-api
docker tag swissjob-core:dev swissjob-core:$(git rev-parse --short HEAD)  # pin inmutable
```

**El BFF de producción se construye con `backend/Dockerfile.prod`, NO con
`backend/Dockerfile`.** El de desarrollo corre `uvicorn --reload` como root; el de
producción crea el usuario `app`, que es el que exige el compose del NAS. Con la
imagen equivocada el contenedor ni arranca (`unable to find user app`) — pasó el
2026-09-24 y dejó el BFF caído hasta restaurar la imagen anterior:

```bash
docker build -f backend/Dockerfile.prod -t swissjob-backend:point5-<sha> backend/
```

Y el contenedor de producción hay que recrearlo con **su proyecto de compose**
(`-p swissjob` para el BFF, `-p swissjob-r5` para el core); sin `-p` choca con el
nombre y no recrea nada.

---

## Sesiones: el refresh token SE PUEDE revocar (T9, 2026-09-25)

Antes un refresh era una llave firmada de `REFRESH_TOKEN_EXPIRE_DAYS` días
(7 por defecto en `config.py`) que nada podía retirar:
`/auth/refresh` emitía tokens nuevos y dejaba el viejo igual de válido. Ahora:

- Cada refresh lleva `jti` (identidad revocable) y `fam` (la cadena de
  rotaciones que nace de UN login), con fila en `refresh_tokens`. Se guarda el
  `jti`, nunca el token.
- **Un refresh se canjea UNA vez.** Si reaparece uno ya canjeado hay dos copias
  en circulación y no se puede saber cuál es la del ladrón: cae la familia
  entera. Es la única señal de robo que ve un servidor sin estado.
- `POST /auth/logout` revoca la familia. Devuelve 204 SIEMPRE —también con un
  token ilegible o ya revocado— a propósito: un 401 le contaría a quien lo
  prueba si el token servía.
- `users.token_version` viaja dentro del access token (`tv`) y se comprueba en
  `get_current_user`. `token_store.revocar_todas_las_sesiones()` lo incrementa:
  es el corte que debe ejecutar un cambio de contraseña o una baja de cuenta
  (hoy no hay endpoint para ninguna de las dos; el mecanismo va antes).
- Ventana de migración: los refresh anteriores a T9 no traen `jti`, se aceptan
  UNA vez y salen con familia nueva. La cierra su propia caducidad.
- La política vive en `backend/services/token_store.py`; el router sólo la
  invoca. Las filas revocadas **no se borran**: son la memoria que distingue
  «reutilizado» de «desconocido». La purga va por caducidad.

Las credenciales del core también caducan: `create_credential` pone 90 d
(`CORE_CREDENTIAL_TTL_DAYS`) si no se le da fecha, `scripts/rotate_credential.py`
rota con solape en dos pasos, y `jobhunt.credentials.check_health` alerta del
solape que lleva más de 7 d sin cerrar.

## Operación: lo que existe desde el 2026-09-28 (T13, A19-04, A19-17)

- **La topología del NAS está versionada en `deploy/nas/`** (A19-04): copias
  literales de `core.configured.yml` y `swissjob.configured.yml` con cada secreto o
  identificador sustituido por `${VARIABLE}`. `scripts/check_no_secrets.py` (en
  CI) impide que vuelva un literal. `deploy/nas/README.md` explica cómo renderizarlo.
  El del Portfolio vive en su repo (`ReactPortfolio/backend/deploy/nas/`).

  **PERO esa copia NO es completa, y decir «la topología REAL» es falso**
  (medido el 2026-11-02, A-61): **`swissjob.configured.yml` define sólo TRES
  servicios** (`backend`, `worker`, `frontend`). **No define `redis` ni
  `postgres`** del BFF, que son los que de verdad guardan los datos. Los únicos
  ficheros de `deploy/nas/` con una definición de redis son
  `containerstation-swissjob.yml` y `rehearsal-r5.yml`.

  **`swissjob-erasure-cdc` se RETIRÓ (D3, 2026-11-26).** Era la réplica
  `swissjob-cdc` del borrado GDPR y apuntaba a la base del NÚCLEO, donde sólo
  protegía las 22 tablas `public` que copió la CDC sombra (retirada el
  2026-10-13). Nada del núcleo esperaba su acuse: un borrado lo confirma el
  recibo, y las copias de SwissJob lo aplican por `reconcile_replica`, que hoy
  corre sólo en el BFF (`swissjob-live`). `core0063` retiró `shadow_change_log`
  y el `/v1` rechaza ya la réplica `swissjob-cdc` (400). Procedimiento de la
  retirada en producción: el PR de D3/D5/D6.
- **`backend/.env.prod.example` se GENERA** con `backend/scripts/gen_env_example.py`
  desde `Settings`; `tests/test_env_example_covers_settings.py` falla si alguien lo
  edita a mano y se queda corto. El de la raíz (28 claves de 130) se retiró.
- **Tras un reinicio del NAS, Container Station arranca unos 6 min después que
  el sistema** (medido el 2026-11-26, versión 3.1.4): hasta entonces no existen ni
  `…/container-station/bin/docker` ni el socket. Los 14 contenedores vuelven solos.
- **El directorio de despliegue del NAS está en el SSD desde el 2026-11-25**:
  `/share/external/DEV3301_1/apps-ssd/swissjob-deploy/` (`.env*`, `bin-docker-compose`,
  tarballs en tránsito, que se borran tras el `docker load`) y `…/compose/` (los
  composes vivos). `/share/Public/swissjob` y `Public/unification-e15-20260914`
  ya no existen. El compose de Container Station define SOLO `postgres` y `redis`:
  las definiciones muertas de `backend`/`worker`/`frontend` se retiraron.
  Plan y motivos: `docs/PLAN_TRASLADO_SWISSJOB_NAS_A_SSD_2026-11-25.md`.
- **`scripts/deploy_nas.sh core|bff`** es el único camino de despliegue: retag POR
  SERVICIO (su primera versión fabricaba la deriva A19-21 con un `sed` global),
  migración del núcleo con contenedor desechable ANTES de recrear, `core-api` y
  los workers juntos, y `check_core_release.py` al final. El guard que excluía
  `core-capture` ya no hace falta: ese servicio no existe.
  **En producción los workers del core son TRES** (`swissjob-core-worker-r5`,
  `-harvest-worker-r5`, `-ops-worker-r5`), así que un despliegue los recrea
  todos; comprobar con `docker ps` que los tres vuelven.
- **Supervisor de contenedores (A19-17)**: lo ejecuta el **crontab del QTS** cada
  5 min (`/etc/config/crontab` → `/share/homes/Ricardo/swissjob-supervisor/supervisor_contenedores.sh`,
  en el disco interno a propósito: si cae el SSD USB, que es donde están los datos, el supervisor debe seguir hablando),
  y alerta si falta o no corre cualquiera de los **14** esperados (contados en
  `scripts/nas/supervisor_contenedores.sh` el 2026-11-26; eran 16 con `portfolio_redis`,
  borrado el 2026-11-25 al fusionar su Redis en `swissjob-redis`, y con
  `swissjob-erasure-cdc`, retirado en D3) —
  incluido `portfolio_worker`, el proceso de fondo del Portfolio (ver su
  `backend/CLAUDE.md`) —,
  con anti-ruido (sólo cambios de estado + recordatorio cada 6 h). Fuente:
  `scripts/nas/`; al host se sube con `scp` y 700.
  **NO levantes además el contenedor `swissjob-supervisor`** (retirado el
  2026-10-07): los dos caminos comparten el fichero de estado, cada uno leía el
  cambio que escribía el otro y avisaba — **3.729 correos en 24 h**, y encima la
  copia del host era de antes de retirar `swissjob-redis-r5`, así que pedía un
  contenedor inexistente. El script lleva desde entonces un guard de ejecución
  única (240 s) que lo impide aunque se rearme el otro camino. El correo sale
  por el `sendmail` (ssmtp) del QTS, que usa la autorización OAuth de Gmail del
  Centro de notificaciones. **Medido el 2026-11-25: no salió NINGÚN aviso desde el
  15-10** — ssmtp respondía `invalid_grant` (autorización revocada) y el script lo
  registraba como «sin sendmail ni SMTP_HOST», que era falso. Ahora registra el
  error real de sendmail; si vuelve a fallar, reautorizar Gmail en el QTS. Los
  cuatro avisos por email del BFF van por otro camino (SMTP con contraseña de
  aplicación) y también llevan tiempo sin salir. El cron del QTS SÍ ejecuta el
  supervisor (`ultimo_run` avanza cada 5 min); estado y registro en
  `/share/homes/Ricardo/swissjob-supervisor/supervisor/`.
- **CI**: job `core-test` (postgres-core con pgvector construido desde
  `docker/postgres-core`, `CREATE EXTENSION vector`, bootstrap con
  `jobhunt_core.migrate`, suite completa). `jobhunt_core/requirements.txt` se fijó
  a las versiones de la imagen: en limpio, `sqlalchemy>=2.0,<3` traía la 2.1 y su
  dialecto por defecto pide `psycopg` v3, que no está.
- **Healthchecks de infraestructura a 60 s en el NAS** (A19-25): postgres, redis,
  redis-r5 y redis-core-r5 comprobaban cada 5-10 s; 16 de 23 contenedores lo
  hacían y la máquina arrancaba ~60 procesos/min sólo para vigilarse.
  `docker-compose.prebuilt.yml` se retiró (rompía la CDC); `docker-compose.core-local.yml`
  exige `CORE_IMAGE_TAG` en vez de una etiqueta de hace un mes.

- **Complejidad RE-MEDIDA el 2026-11-02** con radon 6.0.1 (auditoría A-33/A-32,
  `docs/audits/AUDITORIA_2026-11-02.md`). La cifra anterior («dos grados E, 32
  cada uno, 23 en grado D», del 2026-10-20) **llevaba fecha y aun así mentía en
  las dos direcciones**:

  | | Decía (2026-10-20) | Era (2026-11-02) | Era (2026-11-04) | Era (2026-12-10) | Es (2026-12-15) |
  |---|---|---|---|---|---|
  | Grado **F** | no lo mencionaba | **1** — `check_source_ownership.py validate` = **CC 80** | **0** ✅ | **0** | **0** |
  | Grado E | 2 (myscience + schuljobs) | **1** — sólo `native_schuljobs.fetch_new` (32) | **1** | **3** | **0** ✅ |
  | Grado D | 23 | **20** | **25** (el reparto de `validate`) | **22** | **22** |

  Reparto al 2026-12-15 (`radon cc -s jobhunt_core backend scripts tools`):
  **4.087 A · 633 B · 215 C · 22 D · 0 E · 0 F**. Los tres E del 2026-12-10
  (`SchulJobsProvider.fetch_new` 36, `dedup_merge.merge_batch` 35 y
  `MyScienceProvider.fetch_new` 31) se partieron en fases sin cambiar
  comportamiento: el peor de los trozos es B (10).

  **El grado F se cerró el 2026-11-04** (A-33): `validate` se partió en seis
  familias de invariante y pasó de CC 80 a D(28) como peor caso, con salida
  byte-idéntica y **24 tests de caracterización** donde no había ninguno. Era la
  función más compleja del repositorio con diferencia, corría como **paso 1 del
  CI** y como primera línea de `deploy_nas.sh`, y **ninguna cota la amparaba**
  (la A19-13 se quedó sin objeto al retirarse las herramientas de la Fase E en
  P3 de DT-145).

  **Mantenibilidad (`radon mi`), 2026-12-10:** `matching.py` es otra vez el
  único fichero de código en grado C (0,35). `harvest/providers/native_json.py`,
  que el 2026-11-02 era C (8,07) y contradecía la premisa de DT-148 D1, está hoy
  en B (9,07). Fuera de eso sólo tienen C dos ficheros de tests
  (`test_integration_api.py` y `test_integration_delivery.py`).

  El estándar de CC ≤ 10 para código NUEVO sigue vigente (`radon cc -s -n C`), y
  `radon` está instalado en el host (`~/.local/bin/radon`): **mídelo, no lo
  cites**. El bucle por oferta de la cosecha legacy
  (`tasks/harvest_persist.py`, T16) ya no existe: lo cosecha el core.
- **Análisis profundo de código del 2026-09-28: 23 hallazgos A20-01..23, TODOS
  corregidos el mismo día** (`docs/unificacion/DEUDA_TECNICA.md` §0.C, con una prueba
  por hallazgo en `backend/tests/test_a20_fixes.py`). Lo que cambia para quien opere:
  el `/v1` acepta `profile` opcional en PATCH/DELETE de candidaturas y el BFF lo
  envía en vez de drenar el feed. *(La regla «desplegar el núcleo ANTES que el
  BFF» que nacía de aquí ya no aplica: hoy el BFF no llama a esos endpoints, y
  desde D6 (2026-11-26) los receptores ignoran los campos que no conocen —el
  buzón del BFF, el de Portfolio y las facetas—, así que un núcleo más nuevo ya
  no rompe a un BFF más viejo. Lo que sigue valiendo es desplegar el núcleo
  antes cuando el BFF empiece a USAR un campo o endpoint nuevo.)*; el
  oyente SSE se reconecta solo tras un fallo de Redis; bcrypt y el parseo del CV
  van al threadpool; `alembic check` es paso del CI (los modelos declaran ya el
  índice HNSW, el GIN del `search_vector` y `ix_match_results_application_status`,
  que antes solo existían en la base y un `--autogenerate` habría borrado).
- **Los títulos en inglés los traduce el NÚCLEO, una vez por título y SÓLO A
  PETICIÓN** (D10, 2026-11-26; a petición desde el 2026-12-16): tabla
  `title_translations` (`core0062`), endpoint `POST /v1/title-translations`
  (máx. 50 vacantes) en `core-api`, que es quien lleva `CORE_GROQ_API_KEY`. No
  hay tarea de fondo: la cuota de Groq se gasta sólo cuando el usuario pulsa
  «Translate titles» en `/match` (BFF `POST /match/title-translations`). Lo ya
  traducido se sirve gratis como `VacancyDTO.title_en` en el mismo JOIN del
  contenido; Portfolio sólo lo LEE y ya no recibe traducciones nuevas solas. Detalle y estados en `jobhunt_core/title_translation.py`.

## Restricciones del proyecto

- **NO scraping PÚBLICO** de: jobs.ch, jobup.ch, Indeed, LinkedIn, Glassdoor, XING.
  La política sigue vigente; el `providers/restricted.py` que la implementaba se
  fue con los providers del BFF. Integrarlos exigiría un productor NATIVO en el
  core por ruta autorizada (credencial partner / feed oficial) y deshabilitado
  sin credencial — hoy no existe ninguno
- Nunca modificar `.env` ni `docker-compose.yml` sin confirmación explícita
- Tests siempre contra la DB `swissjobhunter_test`; `backend/tests/conftest.py`
  aborta si el SERVIDOR no es local (A-68: un `.env` apuntando al NAS bastaba
  para truncar producción)
- Tareas Celery con `def`, no `async def`. Patrón: `def task(): asyncio.run(_impl())`
- Comentarios en español para lógica no obvia; código y nombres en inglés

---

## Rendimiento del feed servido — invariante que cuesta caro romper

Desde el punto 5 (2026-09-22) el BFF **no recorre el feed entero** para servir
una página: el core informa del `total` en su primera página y el consumidor
deja de paginar al cubrir `offset + limit`. Antes servir 20 ofertas costaba 18
peticiones internas y 9-13 s; ahora 1 petición y 0,56-1,19 s en el método.

**El punto 5: matriz de aceptación EJECUTADA el 2026-09-24** — acta en
`docs/audits/MATRIZ_ACEPTACION_PUNTO5_2026-09-24.md`. En hardware holgado el
contrato SE CUMPLE en los cuatro recorridos (n=100, frío y caliente). En el NAS
**no**, y la causa está atribuida y no es el código: 2 CPUs con carga 9,4-14,9 y
un contenedor ajeno (`tinymediamanager`) llevándose hasta el 71 % de la CPU. El
mismo recorrido cuesta 0,084 s en copia y 1,45-3,09 s allí. Cierra por decisión
del propietario: dar CPU, rediseñar la carga (§10.5) o aprobar otro presupuesto.

**Historia previa.** Medido el 2026-09-23 sobre `point5-9d6b46e`
desplegado en los cinco servicios: la pantalla principal pasó de **79,3 s a
p50 2,147 s** (p95 2,554 s) y la primera carga de ~54 s a 10,196 s. Aun así
**ninguna lectura habitual baja del p95 de 2 s** (catálogo 2,420 s; feed 20
3,040 s) y la primera carga de 3.000 dobla su presupuesto de 5 s. Matriz
completa con veredicto por escenario en §9-bis del acta; lo que falta, en §10.
Los invariantes de abajo valen igual.

**El `limit=3000` ya NO es la lectura habitual de producción** (corregido el
2026-11-02; esta sección describía el estado anterior a DT-148 A17). Hoy es
`MatchPage.jsx:53-58` → `facetsEnabled ? PAGE_SIZE : 3000`, o sea **50 filas por
categoría cuando las facetas responden**, y las facetas están ON en producción
(`deploy/nas/swissjob.configured.yml:62` → `CORE_MATCH_FACETS_ENABLED: 'true'`).

El recorrido de 3.000 **sobrevive como camino de RESPALDO** para cuando
`/match/facets` falla (`legacyMode = facetsQuery.isError`), y ahí el invariante
de abajo sigue valiendo entero: el lote completo alimenta las categorías y sus
contadores, la pestaña Watchlist, el top score, los matches ≥ 70 **y** las
tarjetas visibles, así que bajar el límite de esa rama sin mover los cinco
agregados al servidor las rompe. (`useMatchResultsPage` **ya no existe**: se
retiró, y esta sección lo seguía dando por código muerto presente.)

**Y el camino de las facetas tiene su propia trampa, que costó 13 días de
pantalla en blanco** (A-01): `facetsQuery.data` es `undefined` hasta que la
petición resuelve, y leer una propiedad suya **dentro de un array de
dependencias** de `useMemo` revienta en el primer render, porque un array de
dependencias se evalúa en CADA render al margen del ternario que protege el
cuerpo. Fijado por `frontend/src/pages/MatchPage.firstrender.test.jsx`, y desde
el 2026-11-02 hay un `ErrorBoundary` por ruta
(`frontend/src/components/ErrorBoundary.jsx`) para que un error de render no
vuelva a borrar la aplicación entera.

Tres cosas que NO deben deshacerse sin medir:

1. `MatchesPageDTO.total` es **aditivo y opcional**. Si falta, el consumidor
   vuelve al recorrido completo a propósito: sin ese dato el recorrido ES lo que
   produce el número, y cortar antes daría un total falso.
2. El recuento usa `effective_feedback_batch_sql`, **no** la forma correlacionada
   (1,1-9,3 s frente a 0,4-0,9 s para el mismo número), y se apoya en el índice
   parcial `ix_pvs_feed_current_eval` (`core0051`). El `current_eval_id IS NOT NULL`
   redundante del WHERE es lo que deja al planificador alcanzarlo.
3. *(Retirado por A-21, 2026-12-09.)* La rama de `CORE_FEEDBACK_ENABLED = false`,
   que conservaba el recorrido completo por sus exclusiones locales, ya no
   existe: el BFF no excluye nada del feed y siempre corta en `offset + limit`.

4. **El idioma de la oferta VIAJA; no se deduce al servir.** `VacancyDTO.language`
   (aditivo y opcional) → `_vacancy_dtos` → `_job_view` → router. Antes el campo
   se perdía en las tres capas y `_to_match_response` detectaba el idioma de
   CADA oferta servida: 50,1 ms x 1.800 = ~90 s por petición, el cuello real de
   la pantalla principal (79 s extremo a extremo). Un valor no-cadena se sirve
   como AUSENTE, nunca como error: es un indicador, no la identidad.
   Fijado por `backend/tests/test_language_transport.py` y
   `jobhunt_core/tests/test_vacancy_language.py`.
   **Pero sólo el 3,1 % del feed trae el dato.** Para el 96,9 % restante el
   idioma se DERIVA una vez por título y se PERSISTE en `job_title_languages`
   (migración `d3a7c1f60b84`): lo resuelve `tasks.language_tasks` cada 5 min en
   lotes acotados, y servir sólo lee. Los tres estados son explícitos — fila
   ausente = nunca visto, `language IS NULL` = encolado, `language = ''` =
   resuelto como DESCONOCIDO (y por eso no se reintenta).

5. **El camino de respuesta NO detecta idioma.** Ni con el dato ausente. Si
   falta, la tarjeta va sin indicador y la tarea de fondo lo resuelve para la
   carga siguiente. `tests/test_language_store.py` instala un detector que
   LANZA: devolver la detección al router hace explotar la prueba en vez de
   ponerla lenta otra vez. La memoización de `_detect_language` se queda, pero
   ya es de segundo orden — una caché en proceso no cubre la primera carga.

6. **El recorrido completo del feed se cachea por VERSIÓN, no por tiempo.**
   `GET /v1/profiles/{id}/matches/version` da un digest sobre
   `vacancy_id:current_eval_id:current_offer_revision_id:primary_incarnation_id:updated_at`
   de todo el feed; el BFF reutiliza su recorrido sólo si coincide EXACTAMENTE
   **y** lo relee al terminar el recorrido (un recorrido de 18 páginas no es
   atómico). Los dos últimos componentes se añadieron el 23-09 tras una
   regresión VIVA: el `state.feedback` viaja en el payload cacheado y, con
   `CORE_FEEDBACK_ENABLED=True`, un `thumbs_up` se servía como `null` tras el
   ACK. Además `CoreFeedback._write` invalida la caché del perfil tras cada
   escritura. **`feed()` NO excluye vacantes sin canónica a propósito**: es el
   feed que mide el nDCG del gate; recuento y versión sí las excluyen. Motivo medido:
   recorrer el feed es el **87-89 %** del coste de la pantalla principal
   (47,5 s frío / 11,5 s caliente, 18 páginas). Caliente seguía costando
   porque **un `If-None-Match` no ahorra cómputo**: el ETag se deriva del
   payload, así que el core construye la página igual para contestar 304.
   Cuatro cotas que NO deben deshacerse: sólo se cachea el recorrido
   **completo**; sólo se pregunta la versión si `needed > FEED_PAGE_LIMIT`
   (**500**, no 100 — el umbral documentado se quedó en la época de las páginas
   de 100; `core_client.py:36,908`); el overlay
   LOCAL (candidatura, urgencia, borrador) se relee siempre y el estado del
   core está cubierto por la versión; y sin versión fiable **se recorre**. Fijado por
   `backend/tests/test_feed_version_cache.py` y
   `jobhunt_core/tests/test_matches_version.py`.

   `_feed_verified_at` es el único criterio de frescura del atajo por categoría:
   se sella sólo al CONFIRMAR la versión (`_remember_feed` y la coincidencia de
   versión), nunca porque exista una entrada en caché (A-03).

   El calentador sólo calienta a quien tiene la marca `feed:active:<user_id>`
   (la escriben `/match/results` y `/match/facets`, 24 h): quien vuelve más tarde
   paga la primera carga en frío. Corre en los dos procesos de gunicorn porque la
   caché del feed es de cada proceso. El feedback implícito no la invalida.

   `CORE_HTTP_TIMEOUT_SECONDS` vale **120** en producción, por petición. El
   presupuesto TOTAL de cada operación contra el core lo acota
   `CORE_FEED_TOTAL_BUDGET_S` (60 s).

Acta y mediciones: `docs/audits/ACTA_CIERRE_PUNTO5_2026-09-22.md`.
La cola de latencia restante **no está atribuida**. Ni el loadavg del NAS ni el
mínimo observado la explican: un mínimo no separa trabajo de espera.

---

## Principios de diseño (máxima prioridad)

1. **Single Responsibility** — cada módulo/clase/función hace UNA cosa
2. **Cohesion** — la lógica relacionada permanece junta
3. **Low Coupling** — depender de abstracciones, no implementaciones
4. **Readability** — claridad sobre ingeniosidad; los nombres revelan intención

Estos principios tienen prioridad sobre velocidad, brevedad o DRY.

---

## Comandos clave

```bash
# Arrancar entorno completo
docker compose up -d

# Tests backend. OJO A LA CIFRA: esta línea decía «750 passed, ~10-12 min
# (medido el 2026-10-20)» y las dos cifras estaban mal. Medido el 2026-11-04:
# son **669** (lo mismo que ya decía `DT148_RELEVO.md`, que era el dato bueno) y
# tardan **2 min 40 s** ejecutándolas NATIVAS en el host. Los 10-12 min eran el
# coste de hacerlo dentro del contenedor.
# OJO: NO lances dos pytest a la vez CONTRA LA MISMA BASE — el teardown hace
# TRUNCATE ... CASCADE de swissjobhunter_test y las dos corridas se vacían las
# tablas entre sí (deadlocks + falsos rojos). La suite del core usa otra base
# (derivada de CORE_DATABASE_URL), así que esas dos SÍ pueden ir a la vez.
# `--timeout=N` NO funciona: pytest-timeout no está instalado y NUNCA lo estuvo
# (`git log -S pytest-timeout` sobre requirements.txt no devuelve nada). El
# comando que esta línea documentaba fallaba al arrancar, no al probar.
#
# A-65 — EL COMANDO DE ABAJO NO FUNCIONA. Devuelve «No module named pytest»
# sobre cualquier imagen reconstruida: `68f21c6 build: slim and unify production
# images` sacó `pytest` y `ruff` de backend/requirements.txt (hoy en
# requirements-dev.txt, que .dockerignore excluye del contexto), y
# `check_source_ownership.py:89-96` PROHÍBE devolverlos ahí, así que no es un
# descuido reversible. Se deja como referencia histórica.
#   docker compose exec -T backend python -m pytest tests/ -q     # ← NO
#
# LO QUE SÍ FUNCIONA, y además es lo que hace el CI (`ci.yml` job `backend-test`
# instala requirements-dev.txt en el runner y lanza pytest nativo, sin tocar la
# imagen). Replicarlo en local tiene tres ventajas: un verde local implica un
# verde en CI porque es el mismo comando, trae `ruff` de paso, y tarda 2 min 40 s
# en vez de 10-12. El BFF son 22 dependencias ligeras —el ML vive en el núcleo—,
# así que el venv se monta en segundos:
#
#   python3 -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt
#
# Y para lanzarla hacen falta CUATRO cosas, las cuatro imprescindibles:
#
#   # 1) El venv PRIMERO en el PATH. Dos tests lanzan `alembic` en un SUBPROCESO
#   #    y sin esto toman el global de ~/.local/bin, que no trae psycopg2: dan 2
#   #    fallos que parecen del código y son del entorno. Es la misma trampa que
#   #    el ledger ya registró con la suite del núcleo en DT-147 (6 fallos).
#   export PATH="$PWD/.venv/bin:$PATH"
#   # 2) Las URLs a los puertos PUBLICADOS (5435 y 6380), no a los nombres de
#   #    compose, que no resuelven desde el host. El redis va SIN credencial en
#   #    la URL: el validador de config.py se la inyecta desde REDIS_PASSWORD.
#   export DATABASE_URL="postgresql+asyncpg://swissjob:$PASS@127.0.0.1:5435/swissjobhunter"
#   export REDIS_URL="redis://127.0.0.1:6380/0"   # idem CELERY_BROKER_URL (/1) y
#                                                 # CELERY_RESULT_BACKEND (/2)
#   # 3) ALLOW_DEV_CREDENTIALS=true, o el arranque aborta con una clave de dev.
#   # 4) NO sourcear el .env entero (`set -a; . ./.env`): exporta
#   #    BACKEND_CORS_ORIGINS en una forma que pydantic no puede parsear y la
#   #    suite no llega ni a arrancar. Exporta sólo los escalares que necesitas.
#   cd backend && ../.venv/bin/python -m pytest tests/ -q -p no:cacheprovider
#
# (`-p no:cacheprovider` evita un aviso: `.pytest_cache` es de root, creado por
# las corridas en contenedor.)
cd backend && ../.venv/bin/python -m pytest tests/ -q -p no:cacheprovider  # con el entorno de arriba

# Tests core (1.785 passed · 1 skipped, ~8 min — medido el 2026-10-20)
# OJO 1 — el perfil: desde la auditoría P1-3 el compose BASE no monta ./jobhunt_core
# (imagen operativa inmutable). Los tests van con el override de desarrollo, que
# es el que monta el árbol de trabajo; sin él se probaría el código de la IMAGEN.
# OJO 2 — `pytest` YA NO VIAJA en la imagen del core (P1 de DT-145 separó las
# dependencias de producción y de desarrollo), así que el comando de abajo falla
# con «No module named pytest». Hay que layerear una imagen de test una vez:
#   printf 'FROM swissjob-core:dev\nUSER root\nRUN pip install --no-cache-dir pytest==8.4.2\nUSER core\n' > /tmp/Dockerfile.test
#   docker build -t swissjob-core:test -f /tmp/Dockerfile.test /tmp
# y pasarla con un override de una línea (`services: {core-migrate: {image: swissjob-core:test}}`).
# OJO 3 — `test_deploy_order.py` lee composes de la RAÍZ del repo, que el override
# de desarrollo no monta: añade `-v "$PWD:/repo" -w /repo` o sus 3 casos fallan
# por `FileNotFoundError`, no por una regresión.
# OJO 4 — desde DT-148 B5 el perfil dev monta ADEMÁS `./tools` (solo lectura).
# `dev_eval.py` y `train_cross_encoder.py` salieron del paquete para no viajar
# en la imagen de producción, pero dos tests del núcleo dependen de `dev_eval`
# (es el instrumento de medida del gate de matching) y lo alcanzan por
# `jobhunt_core/tests/dev_tools.py`. Sin el montaje, esos dos NO se recogen.
docker compose -f docker-compose.yml -f docker-compose.dev.yml \
  run --rm core-migrate python -m pytest jobhunt_core/tests tools/core/tests

# Linting — ruff FIJADO a 0.15.14 en CI: subir la versión es una decisión, no un
# accidente. OJO al orden si tocas ambos: formatear parte firmas largas y deja los
# `noqa` en otra línea. Primero arreglar, luego formatear, luego RE-comprobar.
# Y OJO a la versión DE LA IMAGEN: `requirements.txt` fija 0.15.14, pero una
# imagen construida antes de ese pin trae 0.16.8 y da rojos que el CI no ve.
# `ruff --version` dentro del contenedor ANTES de creerse un rojo masivo.
docker compose exec -T backend ruff check --no-cache .
docker compose exec -T backend ruff format --check --no-cache .

# `backend/` es lo único que el contenedor monta. Para el RESTO del repo —el core,
# `scripts/` y los .py de `docs/`, que hasta el 2026-09-24 nadie había pasado por
# el linter (A19-23)— hay que montar la raíz:
docker compose run --rm --no-deps -v "$PWD:/repo" -w /repo backend \
  sh -c "ruff check --no-cache . && ruff format --check --no-cache ."

# Tres familias de `# noqa` que NO son deuda, y que borrar rompe cosas en silencio:
#  - `F401/F811` de fixtures de pytest: el import hace que pytest resuelva la
#    fixture por nombre y el parámetro la consume. Medido: quitar el `db` de
#    `jobhunt_core/tests/test_integration_school_feedback.py` deja el test en ERROR de fixture.
#  - `F401` de `pytestmark`: es un `pytest.mark.skipif` re-exportado. Quitarlo hace
#    CORRER tests que debían saltarse — y en verde, que es lo peor.
#  - `F401` de imports por efecto lateral: `arbeitnow` llama a `register_handlers()`
#    al cargarse (línea 102). Sin el import no se registra el extractor.

# Migraciones legacy (cabeza `a7c3d9e2f5b1`, leída de la base el 2026-10-20: es la
# de DT-148 que retira `job_applications` y el tipo `public.application_status`.
# La anterior, `d3a7c1f60b84`, puso clock_timestamp() en los defaults de
# jobs.first_seen_at/last_seen_at y match_results.created_at). `alembic check` es
# paso del CI: si tocas un modelo sin migrar, el CI lo dice.
docker compose exec backend alembic upgrade head
docker compose exec backend alembic revision --autogenerate -m "descripcion"

# Migraciones core (las aplica core-migrate al arrancar; cabeza: ver arriba).
# Sin override: aplica las migraciones DE LA IMAGEN, que es lo correcto al operar.
# Para probar una migración nueva del árbol de trabajo, añade los dos -f del perfil dev.
docker compose run --rm core-migrate python -m jobhunt_core.migrate

# Logs en tiempo real
docker compose logs -f backend
docker compose logs -f worker
```

## Skills disponibles en este proyecto

| Skill | Alias | Cuándo usarla |
|-------|-------|---------------|
| `/audit` | `AUDIT` | Auditoría técnica profunda — deuda técnica, bugs, vulnerabilidades, cobertura de tests, rendimiento |
| `/audit-prod` | `AUDIT_PROD` | Auditoría de producción estricta — release blockers, seguridad crítica, fiabilidad, observabilidad |
| `/docsync` | `DOCSYNC` | Sincronizar documentación, memoria, skills y hooks — elimina obsoletos, optimiza lo que crece |

Los skills leen los prompts canónicos en `.ai/prompts/` y añaden contexto del proyecto (memoria, arquitectura) para análisis paralelo con subagentes especializados.

---

## Arquitectura en una página

> Reescrita el 2026-10-20 (DT-148 F1) comprobando qué ficheros existen: la
> versión anterior describía once módulos del BFF que se retiraron entre el 13
> y el 15 de octubre (`job_matcher`, `cursor_store`, `crawler_budget`,
> `scraper_stealth`, `compliance`, `job_classifier`, `pipeline_tasks`,
> `fetch_tasks`, `scraping_tasks`, `harvest_persist`, `matching_tasks`) más los
> 26 providers y los 15 scrapers. Nada de eso está en el árbol.

```
jobhunt_core/        # EL MOTOR. Cosecha, matching, dedup, catálogo y entrega
  harvest/           #   43 productores nativos registrados (11 de ellos la familia
                     #   swiss_schools_*) + runner + sink; kill-switch de
                     #   bloqueos (403/429/503, también los que cortan un barrido
                     #   parcial: DT-148 A2) y `SoftBlocked` para el 200 con desafío
  matching.py        #   2.707 LOC, único fichero con mantenibilidad C: diez
                     #   responsabilidades (recetas, léxicos, candidatos, cross-encoder,
                     #   políticas, exclusiones, evaluación, feed, estado). DT-148 D1
  dedup.py           #   3 brazos detectan; sólo se FUSIONA la regla exacta
                     #   (mismo texto y ubicación): `merged_into` + `merge_log`
  archive.py         #   archiva a 120 días y cierra lo que desaparece de un portal
                     #   que el proveedor declara recorrido entero (`exhaustive`)
  title_translation.py # título en inglés, una vez por título (`VacancyDTO.title_en`)
  api/v1.py          #   contrato /v1: vacancies (con `category`/`since`), profiles,
                     #   matches, applications, documents, schools, saved_searches
  delivery.py        #   outbox + entregas por destino, dead-letter por veneno
  tasks/             #   tareas `jobhunt.*`, colas `core.*`, beat embebido

backend/             # EL BFF. API para el frontend + avisos por email
  routers/           #   FastAPI (NO existe backend/api/)
  services/
    catalog/         #   cliente del catálogo del core: search, detalle y `recent`
    matching/        #   cliente del feed /v1 + caché por VERSIÓN (ver más abajo)
    documents/ profiles/ schools/   #   un cliente por capacidad, todos al core
    groq_service.py  #   `get_chat_response` (documentos y carta). La rama de
                     #   re-ranking que queda dentro está MUERTA desde el corte:
                     #   442 LOC sin llamador que DT-148 B1 retira
    gemini_service.py#   Gemini 3.6 Flash, PRIMARIO de CV/carta; fallback a Groq
    language_detection.py   # idioma del título para la UI (la traducción es del core, D10)
    teacher_alert.py #   docencia de primaria: categoría H del catálogo + nivel
    email_service.py #   SMTP stdlib para los avisos
  scrapers/swiss_schools_config.py  # tabla de colegios vigilados, no un scraper
  tasks/             #   maintenance (purga de refresh), watchlist, alert, profile,
                     #   language. Sin cosecha: la hace el core
  models/            #   SQLAlchemy. `jobs` y `match_results` son ARCHIVO: se leen,
                     #   no se escriben

frontend/src/        # React + Vite. `/match` pide limit=3000 a propósito (agregados
                     # en cliente); «AI Job Match» es OTRA ventana, la del Portfolio
```

Modelos LLM (verificados contra el catálogo VIVO el 2026-09-15):
`GROQ_MODEL=openai/gpt-oss-120b` (fallback docs), `GROQ_RERANK_MODEL=qwen/qwen3.8-27b`
(hoy sólo TRADUCCIÓN: el re-ranking del Stage 3 murió con `job_matcher`),
Gemini `gemini-3.6-flash` (primario docs).
**Groq decomisa modelos sin avisar y el fallo es MUDO**: `qwen3.6-27b` devolvía
`model_not_found` y la traducción de títulos y el Stage 3 llevaban tiempo caídos sin
que nada lo gritara. Comprobar `GET /openai/v1/models` antes de dar por bueno un
modelo. Decomisos: `llama-3.3-70b-versatile` (2026-08-16), `llama-4-scout`
(2026-07-17), `qwen3.6-27b` (2026-09-15). `reasoning_effort=none` ya no es necesario
con 3.8 pero se mantiene como protección ante un futuro modelo que razone.

> Para detalles de cada componente, consultar `docs/` (legacy) y, para el core,
> `docs/unificacion/PLAN_UNIFICACION_JOBHUNTING.md` y `docs/unificacion/CONTRATOS_FASE_A.md` en `/home/lothar/Public/`
