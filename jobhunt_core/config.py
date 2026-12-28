"""Configuración del core — AISLADA de la del backend legacy (ADR-08 / §15bis).

Solo variables CORE_* (sin colisión con las del legacy). Sin env_file: los
valores llegan por entorno (compose); los defaults sirven solo para dev.
En prod (CORE_ENV=prod) el validador EXIGE el aislamiento del DoD: rol
jobhunt_core, esquema jobhunt, broker/backend en redis-core y sin credenciales
de dev — la configuración muere al arrancar si no se cumple.
"""

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings

# Credenciales que SOLO valen en dev; en prod el arranque falla si siguen presentes.
_DEV_PASSWORD = "jobhunt_core_dev"
_DEV_REDIS_PASSWORD = "core_redis_dev"
# Marcadores de plantilla sin rellenar: también se rechazan en prod (rev. #3).
_PLACEHOLDER_RE = re.compile(r"CAMBIA|CHANGE_?ME|PLACEHOLDER|EXAMPLE", re.IGNORECASE)


def _bad_secret(value: str | None) -> bool:
    return (
        not value
        or value in (_DEV_PASSWORD, _DEV_REDIS_PASSWORD)
        or bool(_PLACEHOLDER_RE.search(value))
    )


class CoreSettings(BaseSettings):
    # Literal: un valor desconocido ("production", "PROD"...) NO desactiva las
    # guardas en silencio — la configuración no valida (rev. #3).
    CORE_ENV: Literal["dev", "prod"] = "dev"

    # Backend de inferencia del cross-encoder (A-67): es parte de la CLAVE del
    # motor y de la receta, y `matching.py` rechaza una receta con otro backend.
    # Se queda con el defecto histórico; en el NAS el único viable es onnx-cpu
    # (`requirements.txt`), así que promover una política CE exige fijarlo ahí.
    # Literal: un valor mal escrito no arranca en vez de fallar al puntuar.
    CE_BACKEND: Literal["torch-cpu", "onnx-cpu"] = "torch-cpu"

    # Postgres COMPARTIDO con el legacy, pero esquema propio + rol de mínimo
    # privilegio (el rol del core no tiene grants sobre `public`).
    CORE_DATABASE_URL: str = f"postgresql+asyncpg://jobhunt_core:{_DEV_PASSWORD}@postgres:5432/swissjobhunter"
    CORE_DB_SCHEMA: str = "jobhunt"

    # Redis DEDICADO para broker/locks (ADR-08), con auth y en red propia
    # (core-net). NUNCA el Redis de caché legacy: su allkeys-lru puede expulsar
    # mensajes Celery/locks bajo presión de memoria.
    CORE_BROKER_URL: str = f"redis://:{_DEV_REDIS_PASSWORD}@redis-core:6379/0"
    CORE_RESULT_BACKEND: str = f"redis://:{_DEV_REDIS_PASSWORD}@redis-core:6379/1"
    # DT-148 B4 (2026-10-21): CORE_LOCK_PREFIX se retiró. Prometía un namespace
    # propio de locks y no lo daba: los locks del núcleo son `pg_advisory_xact_lock`
    # sobre claves hasheadas en su propio esquema, y el aislamiento del broker lo
    # da el Redis DEDICADO de arriba (ADR-08). Nadie lo leía.

    # Credenciales de proveedores. Adzuna sólo la necesita en el worker de
    # cosecha; JSearch también la recibe en el API Core porque preserva la
    # búsqueda en vivo de Portfolio sin devolver el secreto al BFF.
    CORE_ADZUNA_APP_ID: str = ""
    CORE_ADZUNA_APP_KEY: str = ""
    CORE_JSEARCH_RAPIDAPI_KEY: str = ""

    # D10 — traducción de títulos al inglés UNA vez, en el núcleo
    # (`title_translation`), y sólo cuando el usuario la pide: la usa la API
    # (`POST /v1/title-translations`), así que la clave va en `core-api`. Sin
    # ella el endpoint responde que no está disponible.
    # El modelo es el que usaba el BFF para traducir (`GROQ_RERANK_MODEL`):
    # Groq decomisa modelos sin avisar, compruébalo contra el catálogo vivo
    # (GET /openai/v1/models). El esfuerzo de razonamiento se envía sólo si no
    # está vacío (qwen razonaba por defecto y quemaba max_tokens).
    CORE_GROQ_API_KEY: str = ""
    CORE_TITLE_TRANSLATION_MODEL: str = "qwen/qwen3.8-27b"
    CORE_TITLE_TRANSLATION_REASONING_EFFORT: str = "none"

    # Embeddings (A-06, ADR-02): modelo multilingüe 384d.
    # DT-148 B4: CORE_EMBEDDING_MODEL_NAME se retiró y era ACTIVAMENTE engañoso.
    # El backend carga `(name, version)` de CADA encoder REGISTRADO en la base
    # (`embeddings.SentenceTransformerBackend`, rev. A-06 #3), nunca este valor:
    # podía nombrar un modelo distinto del que de verdad embebe.
    CORE_EMBEDDING_BATCH_SIZE: int = 32

    # Cadencias nativas. Un tick por debajo de 60 s convertiría una vigilancia
    # o recuperación acotada en un martillo sobre el worker.
    CORE_MATCHING_RECOVERY_EVERY_S: int = Field(default=300, ge=60)
    CORE_DELIVERY_HEALTH_EVERY_S: int = Field(default=300, ge=60)
    CORE_DELIVERY_DISPATCH_EVERY_S: int = Field(default=300, ge=60)  # outbox
    # Transfer searches only after legacy drain and an inbox projection proof.
    # Off means no beat entry and manual tasks perform no database work.
    CORE_SAVED_SEARCH_EXECUTION_ENABLED: bool = False
    # Destinos HTTP por consumer. Vacío deja la entrega sin transporte; los
    # destinos no mapeados fallan y nunca se marcan delivered.
    CORE_DELIVERY_HTTP_DESTINATIONS: dict[str, str] = Field(default_factory=dict)
    CORE_DELIVERY_HTTP_TOKEN: str = ""
    CORE_DELIVERY_HTTP_TIMEOUT_S: float = Field(default=10.0, gt=0, le=120)
    # C-API-W 2º análisis: barrido de idempotency_records caducados (acota la
    # retención del cv_text guardado en response al TTL de 24h).
    CORE_IDEMPOTENCY_PURGE_EVERY_S: int = Field(default=3600, ge=60)
    # Barrido de archivado ADR-07 (F-2, 2026-08-22) — la SALIDA del corpus.
    # GRACE: días tras cerrar la última encarnación antes de archivar la
    # vacante muerta (amortigua flaps cierre→reapertura). STALE: los 120 d
    # "sin visto y sin adjunto" del contrato ADR-07.
    CORE_ARCHIVE_GRACE_DAYS: int = 3
    CORE_CORPUS_STALE_DAYS: int = 120
    # Vigilancia de la salud de la COSECHA (G9 P2-C, jobhunt_core/harvest/health.py):
    # `consecutive_failures` y `last_complete_at` no los leía nadie. FAILURES=3 se
    # inspira en el kill-switch de compliance del legacy (3 bloqueos seguidos = fuente
    # rota), pero OJO A LA UNIDAD (auditoría G10 P3-3): aquí se cuentan INTENTOS DE
    # TAREA, no barridos. Un fallo blando (sobre roto en la página k>1) suma 1 por
    # barrido, pero uno duro (fallo en la página 1, cuerpo no-JSON) suma 1 y dispara
    # `self.retry(max_retries=1)`, que suma otro: un solo fallo lógico avanza el
    # contador 2. La dirección es segura —avisa antes, no después—, pero 3 significa
    # «dos fallos duros seguidos», no «tres cosechas rotas». Un BLOQUEO del portal
    # (403/429/503 o desafío) no se reintenta y suma 1 por ventana (R-06).
    # STALE_ALERT=7 d avisa con MESES de margen sobre los 120 d a partir de los
    # cuales el archivado ADR-07 empieza a retirar vacantes todavía publicadas.
    CORE_HARVEST_MAX_CONSECUTIVE_FAILURES: int = 3
    # DT-144: el portero que el motor legacy tenía y Core no. Tres bloqueos
    # SEGUIDOS del portal (403/429/503) apagan el scope — el mismo umbral que
    # `COMPLIANCE_BLOCK_THRESHOLD` del BFF. Se cuenta aparte de los fallos
    # genéricos a propósito: una caída de red y un 429 no son lo mismo y no
    # deben apagar la misma fuente. Volver a encenderlo es decisión de un
    # operador: sondear sola a una fuente que nos está bloqueando es
    # exactamente lo que no se debe automatizar.
    CORE_HARVEST_BLOCK_THRESHOLD: int = 3
    CORE_HARVEST_STALE_ALERT_DAYS: int = 7
    # G-T11 §3: fracción de altas descartadas por falta de fecha a partir de
    # la cual la fuente se considera rota. 0.5 = pierde más de la mitad.
    CORE_HARVEST_MISSING_DATE_ALERT_RATIO: float = Field(default=0.5, ge=0.0, le=1.0)
    # DT-148 E1: misma idea para los items que el provider no puede leer. Un
    # anuncio-publicidad permanente no debe congelar `last_complete_at` —eso
    # dejaba el scope «parcial para siempre» y, de paso, impedía que el
    # kill-switch reseteara su contador de bloqueos—, pero una fuente que de
    # pronto no entiende la mitad de su propio feed SÍ está rota. Se vigila por
    # RATIO en vez de por presencia, como las fechas. 0.5 = más de la mitad.
    CORE_HARVEST_INVALID_RATIO_MAX: float = Field(default=0.5, ge=0.0, le=1.0)
    # T9: toda credencial del core nace con caducidad. 90 d es el periodo de
    # rotación; el solape que deja de serlo se alerta a los 7.
    CORE_CREDENTIAL_TTL_DAYS: int = Field(default=90, ge=1)
    CORE_CREDENTIAL_OVERLAP_ALERT_DAYS: int = Field(default=7, ge=0)
    CORE_HARVEST_HEALTH_EVERY_S: int = Field(default=3600, ge=60)  # check_health
    # Dedup semántico nivel 3 (F-5): generador de candidatos cross-source.
    # SIM_MIN hereda el umbral del dedup semántico legado (0,95) como punto
    # de partida operativo — B.3 dejó los SIM_* abiertos y la precisión
    # medida contra el oráculo dirá si hay que subirlo. KNN acota vecinos por
    # vacante nueva; WINDOW = ventana incremental. 50 h = dos noches +
    # 2 h de margen (R-13): `dedup_nightly` se salta la noche si la cosecha no ha
    # acabado, y con 26 h lo creado en ese hueco no se escaneaba nunca. Coste:
    # cada vacante se escanea dos veces, unos 941 s/día de PostgreSQL frente a
    # la mitad (medido con 48 h el 2026-11-26, D2). El ON CONFLICT lo hace
    # idempotente. Dos noches SEGUIDAS saltadas siguen dejando hueco.
    CORE_DEDUP_SIM_MIN: float = 0.95
    CORE_DEDUP_KNN: int = 5
    CORE_DEDUP_SCAN_WINDOW_H: int = Field(default=50, ge=1)
    # D2: interruptor de la fusión diaria (dedup_merge.py). La detección sigue
    # aunque se apague.
    CORE_DEDUP_MERGE_ENABLED: bool = True
    # Generador LÉXICO cross-portal (TRACK R.2b, medido en development-2:
    # 9/9 dup, 0 FP con trgm>=0.65; el ANN a 0.95 daba 0/9 en ese caso)
    CORE_DEDUP_LEX_TRGM_MIN: float = 0.65
    # Brazo INTRA-fuente (fase 2): umbral PROPIO más duro — el 94 % de los
    # FP históricos del legacy eran intra; se fija con development-3
    CORE_DEDUP_LEX_TRGM_INTRA_MIN: float = 0.90
    CORE_DEDUP_LEX_TOKEN_MAX_FREQ: int = 50
    # P1 rev. externa C-API-W: cota de ESPERA del INSERT-reserva de idempotencia
    # sobre el índice único. Sin ella, si el handler del dueño se cuelga, un
    # reintento de la MISMA key bloquea indefinidamente (no es deadlock que
    # Postgres detecte) y agota workers. Al superarse ⇒ 409 idempotency_in_progress.
    # gt=0 OBLIGATORIO (2ª rev. externa): Postgres interpreta lock_timeout=0 como
    # DESACTIVADO — un 0 reintroduciría la espera infinita que este setting cierra.
    # Cota superior operativa (le=60s): más allá no acota nada útil.
    CORE_IDEMPOTENCY_LOCK_TIMEOUT_MS: int = Field(3000, gt=0, le=60_000)
    # RETENCIÓN de las tablas de trabajo terminado (O-4, jobhunt_core/
    # retention.py). Medido 2026-08-27: 28,9 MB en 28 días sin cota alguna
    # ⇒ ~377 MB/año. Con 30 días el estado estacionario se queda donde está.
    # Las evaluaciones llevan retención PROPIA y más larga porque el gate las
    # cuenta por ciclo (_coste_row) y solo se borran las SUPERADAS.
    # gt=0 en todas: un 0 significaría "borra lo de hoy mismo".
    CORE_OUTBOX_RETENTION_DAYS: int = Field(30, gt=0)
    CORE_EVAL_RETENTION_DAYS: int = Field(90, gt=0)
    # Tope de filas por tabla y pasada: la purga no coge un lock largo sobre
    # tablas que el dispatcher y el matching están usando. Lo que sobre se lo
    # lleva la pasada siguiente.
    CORE_RETENTION_MAX_ROWS: int = Field(20_000, gt=0)
    # Filtros de admisión compartidos (#106-#107). Apagado: la lista se puede
    # declarar y previsualizar, pero ni la descarga ni lo almacenado cambian.
    CORE_ADMISSION_FILTERS_ENABLED: bool = False
    # Purga física de vacantes archivadas (#105, `vacancy_purge.py`).
    # `dry_run` sólo cuenta y registra; `on` borra hasta
    # CORE_RETENTION_MAX_ROWS vacantes por noche. Por defecto en ensayo: no
    # borra nada y deja en el log, cada noche, lo que borraría.
    CORE_VACANCY_PURGE_MODE: Literal["off", "dry_run", "on"] = "dry_run"

    model_config = {"extra": "ignore"}

    @model_validator(mode="after")
    def _enforce_isolation_in_prod(self) -> "CoreSettings":
        """El DoD de aislamiento se IMPONE, no se asume (revisión externa A-01 #2)."""
        if self.CORE_ENV != "prod":
            return self

        db = urlsplit(self.CORE_DATABASE_URL)
        if db.scheme != "postgresql+asyncpg":
            raise ValueError(
                f"en prod CORE_DATABASE_URL debe ser postgresql+asyncpg:// ({db.scheme!r})"
            )
        if db.username != "jobhunt_core":
            raise ValueError(
                "en prod CORE_DATABASE_URL debe conectar como el rol jobhunt_core "
                f"(recibido: {db.username!r}) — nunca con el usuario legacy/admin"
            )
        if _bad_secret(db.password):
            raise ValueError(
                "en prod CORE_DATABASE_URL necesita contraseña real (no la de dev "
                "ni un marcador de plantilla sin rellenar)"
            )
        if self.CORE_DB_SCHEMA != "jobhunt":
            raise ValueError(
                f"en prod CORE_DB_SCHEMA debe ser 'jobhunt' ({self.CORE_DB_SCHEMA!r})"
            )

        for name, url in (
            ("CORE_BROKER_URL", self.CORE_BROKER_URL),
            ("CORE_RESULT_BACKEND", self.CORE_RESULT_BACKEND),
        ):
            u = urlsplit(url)
            if u.scheme != "redis":
                raise ValueError(f"en prod {name} debe ser redis:// ({u.scheme!r})")
            if u.hostname != "redis-core":
                raise ValueError(
                    f"en prod {name} debe apuntar al Redis DEDICADO redis-core "
                    f"(recibido host: {u.hostname!r}) — nunca al Redis de caché legacy"
                )
            if _bad_secret(u.password):
                raise ValueError(
                    f"en prod {name} necesita contraseña real de redis-core "
                    "(no la de dev ni un marcador de plantilla)"
                )
        # requirepass es único por instancia: broker y result backend DEBEN
        # llevar la misma contraseña (rev. 3ª #3 — si difieren, Celery falla
        # auth en uno de los dos aunque la API parezca ready).
        if (
            urlsplit(self.CORE_BROKER_URL).password
            != urlsplit(self.CORE_RESULT_BACKEND).password
        ):
            raise ValueError(
                "CORE_BROKER_URL y CORE_RESULT_BACKEND deben llevar la MISMA "
                "contraseña de redis-core (requirepass es único por instancia)"
            )
        if self.CORE_DELIVERY_HTTP_DESTINATIONS and _bad_secret(
            self.CORE_DELIVERY_HTTP_TOKEN
        ):
            raise ValueError(
                "CORE_DELIVERY_HTTP_TOKEN es obligatorio y no puede ser un "
                "placeholder cuando hay destinos HTTP"
            )
        return self


settings = CoreSettings()
