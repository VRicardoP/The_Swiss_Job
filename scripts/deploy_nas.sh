#!/usr/bin/env bash
# Despliegue al NAS sin las trampas que ya han mordido (A19-26, A19-21).
#
# 1. El BFF de producción se construye con `backend/Dockerfile.prod`, NO con
#    `backend/Dockerfile`. Sólo el primero crea el usuario `app` que el compose
#    del NAS exige; con el otro el contenedor ni arranca
#    (`unable to find user app`) y deja el servicio caído. Pasó el 2026-09-24.
# 2. Recrear en producción necesita el proyecto de compose correcto
#    (`-p swissjob` / `-p swissjob-r5`), o choca con el nombre y no recrea nada.
# 3. `RELEASE_SHA` debe ser el SHA real: con `unknown`, la comprobación «todos
#    publican el mismo SHA» se cumple entre `unknown`s sin significar nada.
# 4. La etiqueta se cambia sólo para el grupo solicitado: Core, frontend o el
#    par atómico BFF+worker. Así no se alteran contenedores ajenos al corte.
# 5. (2026-09-25) Las migraciones del núcleo se aplican ANTES de recrear, con un
#    contenedor desechable de la imagen nueva en la red de la API. El código
#    nuevo espera la cabeza nueva; recrear primero deja `/v1/ready` en 503.
#    El BFF no lo necesita: su entrypoint corre `alembic upgrade head`.
# 6. Los tres workers se recrean junto a `core-api`: modelo, cosecha y el
#    worker de operaciones que ejecuta el beat deben publicar la misma release.
# 7. El worker BFF usa la misma fuente que la API y se despliega explícitamente
#    para no dejar código Celery antiguo en producción.
# 8. BFF y worker eliminan del Compose vivo las antiguas variables
#    LEGACY_DISABLED_* y del env compartido las credenciales de portales; las
#    fuentes transferidas ya no existen en su imagen.
# 9. BFF y worker son dos alias del mismo despliegue atómico: comparten imagen,
#    SHA, respaldo y recreación; nunca se actualizan por separado.
# 10. El compose transformado se valida como candidato antes de sustituir el vivo.
# 11. BFF/worker retiran del Compose vivo la caché HuggingFace que pertenecía
#     al matcher local eliminado. El volumen no se borra: sólo deja de montarse.
# 12. `--config-only` conserva la imagen viva de BFF/worker y permite aplicar
#     cambios de Compose sin publicar código.
# 13. El worker se suscribe sólo a `default,ai`; el transformador retira la
#     cola local `scraping` y aborta si el Compose vivo no permite verificarlo.
#
# Uso:  scripts/deploy_nas.sh core|bff|worker|frontend [--dry-run|--config-only]
set -euo pipefail

if (( $# > 2 )); then
  echo "uso: $0 core|bff|worker|frontend [--dry-run|--config-only]" >&2
  exit 2
fi

SERVICIO="${1:-}"
MODO="${2:-}"
[[ "$SERVICIO" =~ ^(core|bff|worker|frontend)$ ]] || {
  echo "uso: $0 core|bff|worker|frontend [--dry-run|--config-only]" >&2
  exit 2
}
[[ -z "$MODO" || "$MODO" == "--dry-run" || "$MODO" == "--config-only" ]] || {
  echo "modo no válido: $MODO" >&2
  exit 2
}
if [[ "$MODO" == "--config-only" && ! "$SERVICIO" =~ ^(bff|worker)$ ]]; then
  echo "--config-only sólo se admite para bff o worker" >&2
  exit 2
fi

for req in docker ssh scp git python3; do
  command -v "$req" >/dev/null || { echo "falta $req" >&2; exit 2; }
done

RAIZ="$(git rev-parse --show-toplevel)"
cd "$RAIZ"

python3 scripts/check_source_ownership.py

case "$SERVICIO" in
  core) ARBOL=jobhunt_core ;;
  bff|worker) ARBOL=backend ;;
  frontend) ARBOL=frontend ;;
esac
if [[ -n "$(git status --short -- "$ARBOL")" ]]; then
  echo "ABORTA: $ARBOL tiene cambios sin commitear; RELEASE_SHA mentiría" >&2
  git status --short -- "$ARBOL" >&2
  exit 1
fi

FULL_SHA="$(git rev-parse HEAD)"
SHA="${FULL_SHA:0:7}"
D=/share/CACHEDEV1_DATA/.qpkg/container-station/bin/docker
C=/share/external/DEV3301_1/apps-ssd/swissjob-deploy/bin-docker-compose
E=/share/external/DEV3301_1/apps-ssd/swissjob-deploy/compose

if [[ "$SERVICIO" == core ]]; then
  IMAGEN="swissjob-core:point5-$SHA"
  COMPOSE="core.configured.yml"; PROYECTO="swissjob-r5"
  SERVICIOS=(core-api core-worker core-harvest-worker core-ops-worker)
  CONSTRUIR=(env "RELEASE_SHA=$SHA" docker compose build core-api)
  ETIQUETAR=(docker tag swissjob-core:dev "$IMAGEN")
  PATRON="swissjob-core:point5-"
  CONTENEDOR_API="swissjob-core-api-r5"
  CONTENEDOR_SALUD="$CONTENEDOR_API"
elif [[ "$SERVICIO" == bff || "$SERVICIO" == worker ]]; then
  # Ambos alias publican juntos un único artefacto inmutable por SHA.
  IMAGEN="swissjob-backend:point5-$SHA"
  COMPOSE="swissjob.configured.yml"; PROYECTO="swissjob"
  SERVICIOS=(backend worker)
  CONSTRUIR=(docker build -f backend/Dockerfile.prod -t "$IMAGEN" backend/)
  ETIQUETAR=(true)
  PATRON="swissjob-backend:point5-"
  CONTENEDOR_SALUD="swissjob-backend"
else
  IMAGEN="swissjob-frontend:point5-$SHA"
  COMPOSE="swissjob.configured.yml"; PROYECTO="swissjob"
  SERVICIOS=(frontend)
  CONSTRUIR=(docker build -f frontend/Dockerfile.prod -t "$IMAGEN" frontend/)
  ETIQUETAR=(true)
  PATRON="swissjob-frontend:point5-"
  CONTENEDOR_SALUD="swissjob-frontend"
fi

if [[ "$MODO" == "--config-only" ]]; then
  IMAGEN="$(ssh nas "$D inspect $CONTENEDOR_SALUD --format '{{.Config.Image}}'")"
  [[ "$IMAGEN" =~ ^${PATRON}[a-f0-9]+$ ]] || {
    echo "ABORTA: imagen viva inesperada para $SERVICIO: $IMAGEN" >&2
    exit 1
  }
fi

echo "== servicio=$SERVICIO  modo=${MODO:---release}  imagen=$IMAGEN  compose=$COMPOSE  proyecto=$PROYECTO  recrea=${SERVICIOS[*]}"
if [[ "$MODO" == "--dry-run" ]]; then
  echo "(dry-run: no se construye ni se toca el NAS)"
  exit 0
fi

read -r GITHUB_MAIN _ < <(git ls-remote --exit-code github refs/heads/main)
if [[ "$FULL_SHA" != "$GITHUB_MAIN" ]]; then
  echo "ABORTA: sólo se despliega el SHA exacto de github/main ($GITHUB_MAIN)" >&2
  exit 1
fi

if [[ "$MODO" != "--config-only" ]]; then
  echo "== construyendo"
  "${CONSTRUIR[@]}"
  "${ETIQUETAR[@]}"

  if [[ "$SERVICIO" == bff || "$SERVICIO" == worker ]]; then
    docker run --rm --entrypoint id "$IMAGEN" app >/dev/null 2>&1 || {
      echo "ABORTA: la imagen no tiene el usuario 'app' — ¿Dockerfile en vez de Dockerfile.prod?" >&2
      exit 1
    }
  fi
fi

TMP="$(mktemp -d)"
# R-45: con la base ya migrada, la imagen anterior no conoce la cabeza nueva: el
# núcleo queda en `not_ready` (H16) y el BFF muere en `alembic upgrade head`. El
# compose .before sólo es una vuelta atrás si las dos imágenes esperan la misma
# cabeza; si alguna no se pudo leer, se supone que hubo migración.
CABEZA_ANTES=""; CABEZA_NUEVA=""
vuelta_atras() {
  if [[ "$SERVICIO" == frontend || ( -n "$CABEZA_ANTES" && "$CABEZA_ANTES" == "$CABEZA_NUEVA" ) ]]; then
    echo "Vuelta atrás: ssh nas \"cp $E/$COMPOSE.before-$SERVICIO-$SHA $E/$COMPOSE\" && recrear ${SERVICIOS[*]}"
    return
  fi
  echo "SIN vuelta atrás por compose: con migración sólo se avanza (${CABEZA_ANTES:-desconocida} -> ${CABEZA_NUEVA:-desconocida})."
  echo "  La imagen anterior no arranca sana contra la cabeza nueva: corrige y vuelve a desplegar."
  echo "  Un downgrade, sólo a mano, con la imagen NUEVA y tras una copia: más de uno destruye datos."
}
# A-63: un fallo tras promover el compose deja la vuelta atrás a la vista. EXIT y
# no ERR: los `ABORTA ... exit 1` no disparan ERR.
trap 'rc=$?; rm -rf "$TMP"; if (( rc )) && [[ -n "${PROMOVIDO:-}${MIGRADO:-}" ]]; then
  echo "FALLÓ con el compose promovido o la migración lanzada." >&2; vuelta_atras >&2
fi' EXIT
if [[ "$MODO" != "--config-only" ]]; then
  echo "== empaquetando"
  docker save "$IMAGEN" | gzip -1 > "$TMP/imagen.tar.gz"
  echo "== enviando ($(du -h "$TMP/imagen.tar.gz" | cut -f1))"
  scp -q "$TMP/imagen.tar.gz" "nas:/share/external/DEV3301_1/apps-ssd/swissjob-deploy/$SERVICIO-$SHA.tar.gz"
  ssh nas "gunzip -c /share/external/DEV3301_1/apps-ssd/swissjob-deploy/$SERVICIO-$SHA.tar.gz | $D load && rm -f /share/external/DEV3301_1/apps-ssd/swissjob-deploy/$SERVICIO-$SHA.tar.gz"
else
  echo "== config-only: se conserva la imagen viva $IMAGEN"
fi

if [[ "$SERVICIO" != frontend ]]; then
  ALEMBIC_HEADS="alembic heads"
  [[ "$SERVICIO" == core ]] && ALEMBIC_HEADS="alembic -c jobhunt_core/alembic.ini heads"
  CABEZA_ANTES="$(ssh nas "$D exec $CONTENEDOR_SALUD $ALEMBIC_HEADS" 2>/dev/null | cut -d' ' -f1 || true)"
  CABEZA_NUEVA="$CABEZA_ANTES"  # --config-only conserva la imagen
  if [[ "$MODO" != "--config-only" ]]; then
    # shellcheck disable=SC2086  (se quiere la división en palabras)
    CABEZA_NUEVA="$(docker run --rm --entrypoint "" "$IMAGEN" $ALEMBIC_HEADS | cut -d' ' -f1)"
  fi
  echo "== cabeza de migraciones: ${CABEZA_ANTES:-desconocida} -> ${CABEZA_NUEVA:-desconocida}"
fi

echo "== copia .before y cambio de etiqueta sólo para ${SERVICIOS[*]} (trampa 4)"
# Se edita con python para tocar sólo la línea `image:` de cada servicio listado.
ssh nas "cp $E/$COMPOSE $E/$COMPOSE.before-$SERVICIO-$SHA"
# El NAS no tiene python3: se edita en local sobre una copia y se sube.
scp -q "nas:$E/$COMPOSE" "$TMP/compose.yml"
if [[ "$SERVICIO" == frontend ]]; then
  python3 scripts/ensure_swissjob_frontend.py "$TMP/compose.yml"
fi
if [[ "$SERVICIO" == core ]]; then
  # La primera adopción parte del compose vivo con un único core-worker.
  # Se clona localmente para conservar sus secretos sin imprimirlos ni
  # sustituirlos por los marcadores de la copia versionada.
  python3 scripts/split_core_workers.py "$TMP/compose.yml"
fi
python3 - <<PYEOF
import re
import sys
from pathlib import Path

ruta = Path("$TMP/compose.yml")
servicios = "${SERVICIOS[*]}".split()
contenido = ruta.read_text()
if "$SERVICIO" in {"bff", "worker"}:
    patron_cache = re.compile(
        r"(?m)^    volumes:\n"
        r"(?P<item_indent> {4,8})- type: volume\n"
        r"(?P<field_indent> {6,10})source: swissjob_hfcache\n"
        r"(?P=field_indent)target: /home/app/\.cache/huggingface\n"
        r"(?:(?P=field_indent)read_only: false\n)?"
    )
    contenido = patron_cache.sub("", contenido)
    contenido = re.sub(
        r"(?m)^  swissjob_hfcache:\n"
        r"(?:"
        r"    external: true\n    name: swissjob_hfcache\n"
        r"|    name: swissjob_hfcache\n    external: true\n"
        r")",
        "",
        contenido,
    )
    contenido = re.sub(r"(?m)^volumes:\n(?=\s*\Z)", "", contenido)
    if "swissjob_hfcache" in contenido or "/home/app/.cache/huggingface" in contenido:
        sys.exit("ABORTA: no se pudo retirar la caché local HuggingFace del Compose")
if "$SERVICIO" == "core":
    # #49: desde D5 el núcleo no emite nada a portfolio (CONSUMED_TYPES vacío)
    # y el 2026-12-10 no quedaba ninguna entrega pendiente; el destino sobra.
    # Idempotente: sin la entrada no cambia nada.
    contenido = re.sub(r'\{"portfolio": "[^"]*",\s*', "{", contenido)
lineas = contenido.splitlines()
salida = []
actual = None
etiquetadas = set()
queue_marker = "default,scraping,ai"
queue_target = "default,ai"
queue_verified = False
for linea in lineas:
    servicio = re.match(r"^  ([a-z_-]+):\s*$", linea)
    if servicio:
        actual = servicio.group(1)
    if "$SERVICIO" in {"bff", "worker"} and actual == "worker":
        linea = linea.replace(queue_marker, queue_target)
        queue_line = linea.strip()
        queue_verified = queue_verified or queue_line == f"- {queue_target}" or bool(
            re.search(rf"(?:^|\s)-Q\s+{re.escape(queue_target)}(?:\s|$)", queue_line)
        )
    if actual in servicios and re.match(r"^    image: (?:$PATRON|swissjob-worker:point5-)[a-f0-9]+\s*$", linea):
        linea = "    image: $IMAGEN"
        etiquetadas.add(actual)
    if actual in servicios and re.match(
        r"^      (?:LEGACY_DISABLED_(?:PROVIDERS|SCRAPERS)|ROUTING_CACHE_TTL_SECONDS|HF_HOME|SENTENCE_TRANSFORMERS_HOME|JOBCLOUD_PARTNER_API_KEY|LINKEDIN_PARTNER_TOKEN|INDEED_PARTNER_KEY|GLASSDOOR_PARTNER_KEY|XING_PARTNER_TOKEN|JSEARCH_RAPIDAPI_KEY|ADZUNA_APP_ID|ADZUNA_APP_KEY|JOOBLE_API_KEY|CAREERJET_AFFID):", linea
    ):
        continue
    salida.append(linea)

if etiquetadas != set(servicios):
    sys.exit(
        f"ABORTA: etiquetas incompletas; cambiadas={sorted(etiquetadas)}, "
        f"esperadas={sorted(servicios)}"
    )
if "$SERVICIO" in {"bff", "worker"} and (
    not queue_verified or queue_marker in "\n".join(salida)
):
    sys.exit("ABORTA: no se pudo retirar la cola local scraping del worker")
ruta.write_text("\n".join(salida) + "\n")
print(f"etiquetas cambiadas: {len(etiquetadas)} (esperadas {len(servicios)})")
PYEOF
CANDIDATO="$E/$COMPOSE.next-$SERVICIO-$SHA"
scp -q "$TMP/compose.yml" "nas:$CANDIDATO"
ssh nas "$C -p $PROYECTO -f $CANDIDATO config --quiet"
if [[ "$SERVICIO" == core ]]; then
  echo "== migraciones del núcleo ANTES de promover el compose y recrear (trampa 5)"
  # A-63: si la migración falla, el compose vivo sigue intacto y apunta a la
  # imagen que corre. Los contenedores vivos no notan la diferencia: también
  # antes se migraba con ellos corriendo.
  # El runtime R5 usa una base aislada. Se toma su URL exacta del contenedor
  # vivo y se ajusta sólo el nombre de base del DSN admin en ficheros efímeros;
  # así no se imprimen credenciales ni se migra por error la base genérica.
  [[ "$CABEZA_ANTES" == "$CABEZA_NUEVA" ]] || MIGRADO=1
  ssh nas bash -s -- "$D" "$CONTENEDOR_API" "$IMAGEN" <<'REMOTE_CORE_MIGRATE'
set -euo pipefail
D="$1"; API="$2"; IMAGEN="$3"
TMP_MIGRATE="$(mktemp -d /tmp/core-migrate.XXXXXX)"
trap 'rm -rf "$TMP_MIGRATE"' EXIT
LIVE_DB="$($D exec "$API" python -c 'import os; from urllib.parse import urlsplit; print(urlsplit(os.environ["CORE_DATABASE_URL"]).path.lstrip("/"))')"
[[ "$LIVE_DB" =~ ^[a-zA-Z0-9_]+$ ]] || exit 1
sed '/^CORE_DATABASE_URL=/d' /share/external/DEV3301_1/apps-ssd/swissjob-deploy/.env.core.prod > "$TMP_MIGRATE/runtime.env"
$D inspect "$API" --format '{{range .Config.Env}}{{println .}}{{end}}' \
  | grep '^CORE_DATABASE_URL=' >> "$TMP_MIGRATE/runtime.env"
sed '/^CORE_ADMIN_DATABASE_URL=/d' /share/external/DEV3301_1/apps-ssd/swissjob-deploy/.env.core.admin.prod > "$TMP_MIGRATE/admin.env"
ADMIN_LINE="$(grep '^CORE_ADMIN_DATABASE_URL=' /share/external/DEV3301_1/apps-ssd/swissjob-deploy/.env.core.admin.prod)"
ADMIN_URL="${ADMIN_LINE#CORE_ADMIN_DATABASE_URL=}"
printf 'CORE_ADMIN_DATABASE_URL=%s/%s\n' "${ADMIN_URL%/*}" "$LIVE_DB" >> "$TMP_MIGRATE/admin.env"
chmod 600 "$TMP_MIGRATE/runtime.env" "$TMP_MIGRATE/admin.env"
$D run --rm --network "container:$API" \
  --env-file "$TMP_MIGRATE/runtime.env" --env-file "$TMP_MIGRATE/admin.env" \
  "$IMAGEN" python -c 'import os; from urllib.parse import urlsplit; a=urlsplit(os.environ["CORE_DATABASE_URL"]); b=urlsplit(os.environ["CORE_ADMIN_DATABASE_URL"]); assert a.hostname==b.hostname and a.path==b.path; print("migration target validated", a.hostname, a.path)'
$D run --rm --network "container:$API" \
  --env-file "$TMP_MIGRATE/runtime.env" --env-file "$TMP_MIGRATE/admin.env" \
  "$IMAGEN" python -m jobhunt_core.migrate
REMOTE_CORE_MIGRATE
fi

ssh nas "mv $CANDIDATO $E/$COMPOSE"
PROMOVIDO=1
ssh nas "grep -n '$PATRON' $E/$COMPOSE"

ENV_PORTAL_BACKUP=""
if [[ "$SERVICIO" == bff || "$SERVICIO" == worker ]]; then
  ENV_PORTAL=/share/external/DEV3301_1/apps-ssd/swissjob-deploy/.env.prod
  ENV_PORTAL_BACKUP="$ENV_PORTAL.before-dt144-$SERVICIO-$SHA"
  ssh nas bash -s -- "$ENV_PORTAL" "$ENV_PORTAL_BACKUP" <<'REMOTE_SCRUB_PORTAL_ENV'
set -euo pipefail
env_file="$1"
backup="$2"
tmp="$(mktemp /tmp/swissjob-env.XXXXXX)"
trap 'rm -f "$tmp"' EXIT
cp "$env_file" "$backup"
sed -E '/^(JOBCLOUD_PARTNER_API_KEY|LINKEDIN_PARTNER_TOKEN|INDEED_PARTNER_KEY|GLASSDOOR_PARTNER_KEY|XING_PARTNER_TOKEN|JSEARCH_RAPIDAPI_KEY|ADZUNA_APP_ID|ADZUNA_APP_KEY|JOOBLE_API_KEY|CAREERJET_AFFID)=/d' "$env_file" > "$tmp"
chmod 600 "$tmp"
mv "$tmp" "$env_file"
for key in JOBCLOUD_PARTNER_API_KEY LINKEDIN_PARTNER_TOKEN INDEED_PARTNER_KEY GLASSDOOR_PARTNER_KEY XING_PARTNER_TOKEN JSEARCH_RAPIDAPI_KEY ADZUNA_APP_ID ADZUNA_APP_KEY JOOBLE_API_KEY CAREERJET_AFFID; do
  if grep -q "^${key}=" "$env_file"; then
    echo "ABORTA: no se retiró una credencial local de portal" >&2
    exit 1
  fi
done
echo "credenciales locales de portal retiradas del env de SwissJob"
REMOTE_SCRUB_PORTAL_ENV
fi

echo "== recreando ${SERVICIOS[*]} (con el proyecto correcto: trampa 2)"
ssh nas "cd $E && $C -p $PROYECTO -f $COMPOSE up -d --no-deps ${SERVICIOS[*]}"

echo "== salud"
if [[ "$SERVICIO" == bff || "$SERVICIO" == worker ]]; then
  estado=""
  for _ in $(seq 1 30); do
    estado="$(ssh nas "$D inspect swissjob-backend --format '{{.State.Health.Status}}'" 2>/dev/null || true)"
    [[ "$estado" == healthy ]] && break
    sleep 10
  done
  [[ "$estado" == healthy ]] || { echo "ABORTA: swissjob-backend no alcanzó healthy" >&2; exit 1; }
  respuesta=""
  for _ in $(seq 1 30); do
    respuesta="$(ssh nas "$D exec swissjob-worker celery -A celery_app inspect ping --timeout 5" 2>/dev/null || true)"
    [[ "$respuesta" == *pong* ]] && break
    sleep 10
  done
  [[ "$respuesta" == *pong* ]] || { echo "ABORTA: swissjob-worker no responde al ping Celery" >&2; exit 1; }
  for contenedor in swissjob-backend swissjob-worker; do
    ejecutada="$(ssh nas "$D inspect $contenedor --format '{{.Config.Image}}'")"
    [[ "$ejecutada" == "$IMAGEN" ]] || { echo "ABORTA: $contenedor corre $ejecutada" >&2; exit 1; }
  done
else
  for _ in $(seq 1 30); do
    estado="$(ssh nas "$D inspect $CONTENEDOR_SALUD --format '{{.State.Health.Status}}'" 2>/dev/null || true)"
    [[ "$estado" == healthy ]] && break
    sleep 10
  done
  [[ "$estado" == healthy ]] || { echo "ABORTA: $CONTENEDOR_SALUD no alcanzó healthy" >&2; exit 1; }
fi
ssh nas "$D ps --format '{{.Names}}\t{{.Status}}\t{{.Image}}' | grep -E 'swissjob-(frontend|backend|worker|core-api|core-worker|core-harvest-worker|core-ops-worker)'"
if [[ "$SERVICIO" == core ]]; then
  echo "== coherencia de release remota"
  release="$(ssh nas "$D exec $CONTENEDOR_API python -c 'import json,urllib.request; d=json.load(urllib.request.urlopen(\"http://127.0.0.1:8000/v1/ready\",timeout=5)); assert d.get(\"status\")==\"ready\" and d.get(\"authoritative\") is True; print(d.get(\"release\",\"\"))'")"
  [[ "$release" == "$SHA" ]] || { echo "ABORTA: /v1/ready publica $release, esperado $SHA" >&2; exit 1; }
  for contenedor in swissjob-core-api-r5 swissjob-core-worker-r5 swissjob-core-harvest-worker-r5 swissjob-core-ops-worker-r5; do
    ejecutada="$(ssh nas "$D inspect $contenedor --format '{{.Config.Image}}'")"
    [[ "$ejecutada" == "$IMAGEN" ]] || { echo "ABORTA: $contenedor corre $ejecutada" >&2; exit 1; }
  done
  # I-G7: /v1/ready sólo mira la API. Un worker puede morir al arrancar (kombu,
  # 2026-11-26) con la API sana; se exige `ready.` sin ningún CRITICAL.
  for contenedor in swissjob-core-worker-r5 swissjob-core-harvest-worker-r5 swissjob-core-ops-worker-r5; do
    registro=""
    for _ in $(seq 1 30); do
      registro="$(ssh nas "$D logs $contenedor 2>&1" || true)"
      [[ "$registro" == *CRITICAL* || "$registro" == *" ready."* ]] && break
      sleep 10
    done
    [[ "$registro" != *CRITICAL* && "$registro" == *" ready."* ]] || {
      echo "ABORTA: $contenedor no arrancó limpio (I-G7): $(grep -m1 CRITICAL <<<"$registro" || echo 'sin ready.')" >&2
      exit 1
    }
  done
fi
if [[ -n "$ENV_PORTAL_BACKUP" ]]; then
  ssh nas "rm -f '$ENV_PORTAL_BACKUP'"
fi
echo "== listo: $IMAGEN"
vuelta_atras
# R-46: $TMP/compose.yml es el que se acaba de promover. Sólo escribe en el árbol
# local; si no puede, el despliegue ya está hecho y sigue siendo bueno.
echo "== copia versionada de la topología"
if ! python3 scripts/sync_nas_compose.py "$TMP/compose.yml" "deploy/nas/$COMPOSE"; then
  echo "AVISO: deploy/nas/$COMPOSE no se ha sincronizado; el despliegue NO está afectado" >&2
fi
