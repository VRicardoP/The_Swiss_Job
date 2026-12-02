#!/bin/sh
# Supervisor de contenedores del NAS — A19-17 / T13 §2.
#
# El 2026-09-23 los 42 contenedores del NAS se pararon por un reinicio del
# daemon de Docker y `restart: unless-stopped` no levantó ninguno. Nadie se
# enteró hasta desplegar. Un healthcheck de compose no cubre eso: mide un
# contenedor que CORRE; uno parado no tiene salud que medir.
#
# Este script corre desde el crontab del host (no desde Docker: si el daemon
# está caído, es precisamente cuando tiene que hablar). Cada 5 minutos:
#   1. si `docker ps` no responde → alerta;
#   2. si falta alguno de los contenedores esperados, o no está `running`,
#      o está `unhealthy` → alerta con la lista;
#   3. si todo vuelve a estar bien tras una alerta → aviso de recuperación.
# Anti-ruido: sólo escribe correo en los CAMBIOS de estado, y un recordatorio
# cada 6 h mientras siga mal. El estado vive en $ESTADO.
#
# Correo: /usr/sbin/sendmail si existe (ssmtp del QTS, probado el 2026-09-28
# con un correo real); si no —dentro del contenedor supervisor—, SMTP directo
# con curl y las variables SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD.
#
# Dónde corre: el crontab del QTS exige suid y sin root no se puede armar, así
# que el script vive en un contenedor mínimo con `restart: always` y el socket
# de Docker en solo lectura (scripts/nas/Dockerfile.supervisor). `always`, no
# `unless-stopped`: el 23-09 los contenedores quedaron «parados» tras el
# reinicio del daemon y `unless-stopped` no los levantó; `always` sí vuelve.
# La entrada del crontab queda además en /etc/config/crontab por si algún día
# se arma. OJO (medido el 2026-10-07): los dos caminos compartiendo el fichero
# de estado SÍ duplican correos, y a lo grande. Cada uno leía el estado que
# acababa de escribir el otro, lo tomaba por un CAMBIO y avisaba: 3.729 correos
# en 24 h, la mitad «caídos» (la copia del cron tenía una lista vieja y pedía un
# `swissjob-redis-r5` retirado) y la otra mitad «recuperado». La regla es UN
# supervisor; el guard de abajo lo impone aunque alguien rearme el otro camino.
#
# EXTRA_ESPERADOS: nombres adicionales (para el control negativo sin editar).
#
# Deliberadamente sin healthchecks nuevos por contenedor (A19-25): esta máquina
# ya arranca ~60 procesos por minuto sólo para comprobarse a sí misma.

D="${DOCKER_BIN:-/share/CACHEDEV1_DATA/.qpkg/container-station/bin/docker}"
[ -x "$D" ] || D=docker
DESTINO="${SUPERVISOR_EMAIL:-lotharsan@gmail.com}"
# Disco interno a propósito (2026-11-25): el SSD USB guarda PostgreSQL y Redis;
# si se desconecta caen todos los contenedores, y un supervisor alojado en él
# callaría justo entonces.
DIR="${SUPERVISOR_DIR:-/share/homes/Ricardo/swissjob-supervisor/supervisor}"
ESTADO="$DIR/estado"
LOG="$DIR/supervisor.log"
RECORDATORIO_S=21600
ESPERADOS="swissjob-backend swissjob-worker portfolio_worker swissjob-core-api-r5 swissjob-core-worker-r5 swissjob-core-harvest-worker-r5 swissjob-core-ops-worker-r5 swissjob-postgres swissjob-redis swissjob-redis-core-r5 swissjob-frontend portfolio_backend portfolio_db portfolio_ngrok ${EXTRA_ESPERADOS:-}"

mkdir -p "$(dirname "$ESTADO")"
ahora=$(date -u +%s)
fecha=$(date -u +%FT%TZ)

# GUARD de ejecución única (2026-10-07). Dos supervisores a la vez se avisan el
# cambio de estado el uno al otro, así que como mucho se corre una vez cada
# MIN_INTERVALO_S. Con un solo supervisor cada 5 min nunca dispara; con dos,
# el segundo se va en silencio y lo deja anotado una vez por hora.
MIN_INTERVALO_S=240
ULTIMO="$DIR/ultimo_run"
anterior=$(cat "$ULTIMO" 2>/dev/null || echo 0)
case "$anterior" in *[!0-9]*|'') anterior=0 ;; esac
if [ "$((ahora - anterior))" -lt "$MIN_INTERVALO_S" ]; then
  # Una línea por hora, para que se vea que hay un duplicado sin volver a
  # llenar el log (que es justo lo que pasó).
  if [ "$((ahora % 3600))" -lt 300 ]; then
    echo "$fecha OMITIDO: otro supervisor corrió hace $((ahora - anterior))s (¿cron y contenedor a la vez?)" >> "$LOG"
  fi
  exit 0
fi
echo "$ahora" > "$ULTIMO"

problemas=""
if ! salida=$($D ps -a --format '{{.Names}}|{{.State}}|{{.Status}}' 2>&1); then
  problemas="docker no responde: $salida"
else
  for c in $ESPERADOS; do
    linea=$(printf '%s\n' "$salida" | grep "^$c|" || true)
    if [ -z "$linea" ]; then
      problemas="$problemas
  - $c: NO EXISTE"
    else
      estado=$(printf '%s' "$linea" | cut -d'|' -f2)
      status=$(printf '%s' "$linea" | cut -d'|' -f3)
      if [ "$estado" != "running" ]; then
        problemas="$problemas
  - $c: $estado ($status)"
      elif printf '%s' "$status" | grep -q unhealthy; then
        problemas="$problemas
  - $c: unhealthy ($status)"
      fi
    fi
  done
fi

# La copia diaria (scripts/nas_backup_daily.sh) deja este marcador al acabar
# bien. Una copia que deja de correr no da ningún otro síntoma hasta que hace
# falta restaurar. Sólo se vigila donde la copia está instalada.
COPIA="${BACKUP_OPS:-/share/CACHEDEV1_DATA/homes/Ricardo/jobhunt-backups/e13-erasure}"
if [ -d "$COPIA" ]; then
  marca=$(stat -c %Y "$COPIA/last-backup-success" 2>/dev/null || echo 0)
  if [ $((ahora - marca)) -gt 93600 ]; then  # 26 h: una copia diaria con margen
    problemas="$problemas
  - copia diaria: sin éxito en las últimas 26 h ($COPIA/last-backup-success)"
  fi
fi

previo_estado=$(sed -n '1p' "$ESTADO" 2>/dev/null || echo ok)
previo_ts=$(sed -n '2p' "$ESTADO" 2>/dev/null || echo 0)

enviar() {
  asunto="$1"; cuerpo="$2"
  mensaje=$(printf 'To: %s\nFrom: %s\nSubject: %s\n\n%s\n\n-- supervisor_contenedores.sh, %s\n' \
    "$DESTINO" "${SMTP_FROM:-$DESTINO}" "$asunto" "$cuerpo" "$fecha")
  if [ -x /usr/sbin/ssmtp ]; then  # el sendmail del QTS es ssmtp; el de busybox (alpine) NO sirve
    # El error se registra: sin esto caía a la rama SMTP y anotaba «sin sendmail
    # ni SMTP_HOST», que ocultó durante seis semanas que sendmail SÍ existía y fallaba.
    error_sendmail=$(printf '%s\n' "$mensaje" | /usr/sbin/sendmail -t 2>&1) \
      && echo "$fecha ENVIADO (sendmail): $asunto" >> "$LOG" && return
    echo "$fecha NO ENVIADO (sendmail: $(printf '%s' "${error_sendmail:-falló sin mensaje}" | head -1 | cut -c1-200)): $asunto" >> "$LOG"
    return
  fi
  if [ -n "${SMTP_HOST:-}" ]; then
    # El motivo del fallo va al log: «sin SMTP_HOST» y «Gmail rechazó la
    # credencial» son problemas distintos con dueños distintos (A19-31), y el
    # mensaje anterior los confundía.
    error_smtp=$(printf '%s\n' "$mensaje" | curl -sS --ssl-reqd --url "smtp://${SMTP_HOST}:${SMTP_PORT:-587}" \
      --user "${SMTP_USER}:${SMTP_PASSWORD}" --mail-from "${SMTP_FROM:-$DESTINO}" --mail-rcpt "$DESTINO" -T - 2>&1) \
      && echo "$fecha ENVIADO (smtp): $asunto" >> "$LOG" && return
    echo "$fecha NO ENVIADO (smtp ${SMTP_HOST}: ${error_smtp:-curl falló}): $asunto" >> "$LOG"
    return
  fi
  echo "$fecha NO ENVIADO (sin sendmail ni SMTP_HOST): $asunto" >> "$LOG"
}

if [ -n "$problemas" ]; then
  echo "$fecha MAL:$problemas" >> "$LOG"
  if [ "$previo_estado" != "mal" ]; then
    enviar "[NAS] contenedores caídos o insanos" "Detectado a las $fecha:$problemas"
    printf 'mal\n%s\n' "$ahora" > "$ESTADO"
  elif [ $((ahora - previo_ts)) -ge $RECORDATORIO_S ]; then
    enviar "[NAS] SIGUE mal (recordatorio)" "Desde hace $(( (ahora - previo_ts) / 3600 )) h:$problemas"
    printf 'mal\n%s\n' "$ahora" > "$ESTADO"
  fi
else
  if [ "$previo_estado" = "mal" ]; then
    enviar "[NAS] recuperado: todos los contenedores esperados corren" "Comprobado a las $fecha."
  fi
  printf 'ok\n%s\n' "$ahora" > "$ESTADO"
fi
