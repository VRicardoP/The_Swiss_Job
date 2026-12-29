# Topología real de producción (NAS) — versionada sin secretos

`core.configured.yml` y `swissjob.configured.yml` son **copias literales** de los
composes que Container Station ejecuta en el NAS
(`/share/external/DEV3301_1/apps-ssd/swissjob-deploy/compose/`), con cada valor
sensible o identificador personal sustituido por `${VARIABLE}`. El del Portfolio
vive en su propio repositorio (`ReactPortfolio/backend/deploy/nas/`).

Hasta el 2026-09-28 (A19-04) esta topología **no estaba en ningún repositorio**:
la única copia era la que corría. Cualquier deriva entre lo que se creía
desplegado y lo desplegado sólo se descubría al desplegar (pasó con A19-21).

## Cómo se usan

No se ejecutan tal cual. Para reproducir el fichero real se rellena un `.env.nas`
(NO versionado, `chmod 600`) con las variables que cada fichero declara, y se
renderiza:

```bash
docker compose --env-file .env.nas -f deploy/nas/core.configured.yml config
```

Variables que exige cada fichero: `grep -oE '\$\{[A-Z_]+\}' deploy/nas/*.yml | sort -u`.

## Cómo se mantienen honestas

- `scripts/check_no_secrets.py` falla si cualquier clave con nombre de secreto
  lleva un literal, o si aparece un literal largo con pinta de token. Corre en CI
  (`compose-config`). Control negativo ejecutado el 2026-09-28: una contraseña
  literal de 28 caracteres lo pone en rojo.
- `scripts/deploy_nas.sh` termina llamando a `scripts/sync_nas_compose.py`, que
  regenera `core.configured.yml` o `swissjob.configured.yml` desde el compose que
  se acaba de promover. **Escribe en el árbol local y no commitea**: revisa el
  `git diff` y haz commit. Donde la copia dice `${VARIABLE}` se queda la variable;
  si aparece un valor que la copia no conoce (una clave nueva que no sea un
  booleano, un número o una etiqueta de imagen), no escribe nada y nombra la
  clave: añádela aquí a mano, con `${VARIABLE}` si es sensible, y repite. Un fallo
  de la sincronización no invalida el despliegue.
- `containerstation-swissjob*.yml` y `rehearsal-r5.yml` no los toca ningún
  despliegue: se siguen copiando a mano.

## Qué difiere a propósito del compose vivo

Variables sin ningún lector en el código, retiradas de estas copias el 2026-12-29
(R-46). En el NAS siguen puestas hasta que el propietario autorice quitarlas; la
sincronización las omite y avisa de que están:

- BFF y worker: `CORE_FEEDBACK_ENABLED`, `POSTGRES_USER`, `POSTGRES_PASSWORD` y
  `POSTGRES_DB` (la conexión sale de `DATABASE_URL`).
- `postgres`: `CORE_API_BASE_URL`, `CORE_CONSUMER_KEY` y
  `CORE_HTTP_TIMEOUT_SECONDS`.

`swissjob-redis-core-r5`, el Redis del núcleo, sólo está definido en
`rehearsal-r5.yml` (servicio `redis-core`).

## Qué NO es esto

No es el `docker-compose.qnap.yml` del repo: aquél es la fuente de la que se
generaron estos, y desde entonces han divergido (etiquetas de imagen por
servicio, redes con nombre de proyecto, límites). Este directorio es **lo que
corre**; `qnap.yml` es **lo que se diseñó**. Cuando difieran, manda éste.
