# Cotas aceptadas y decisiones deliberadas

> **Para qué existe.** Nueve ciclos de auditoría (G1–G8 + C9) y una fase de optimización
> dejaron ~150 limitaciones **aceptadas a propósito**, cada una con su motivo medido,
> repartidas entre docstrings, comentarios, mensajes de commit y nueve informes de
> 20–70 KB. Este fichero es el índice: **qué está acotado, por qué, y dónde vive la
> versión larga.** No sustituye al código — lo apunta.
>
> **Regla de lectura.** Una cota que aparece aquí es una decisión, no un descuido: antes
> de "arreglarla", lee su motivo. Varias se intentaron cerrar y el intento fue peor que la
> cota (están marcadas **VÍA MUERTA**).
>
> **Estado de verificación.** Marco `[V]` lo que he comprobado ejecutando o leyendo el
> código al escribir este fichero (2026-08-27), y `[I]` lo que viene de un informe y **no**
> he vuelto a medir. Ninguna cifra `[I]` debe citarse como hecho sin re-medirla.
>
> **Pasada del 2026-08-27 por la tarde.** A los nueve ciclos internos se sumó una
> **auditoría externa independiente** (veredicto NO-GO con cinco condiciones) que encontró
> cuatro hallazgos, ya corregidos, y dos hipótesis más que resultaron ciertas. Además se
> ejecutaron las dos maniobras que §9 listaba como pendientes. **§9 está reescrita entera**;
> §9.1 cuenta el caso en que un arreglo mío cerró un falso rojo y abrió el falso verde
> opuesto — el ejemplo canónico de §0.

> **Actualización 2026-09-04.** Este fichero sigue siendo la autoridad de las cotas aceptadas,
> pero §9 ya no es la fotografía operativa vigente. Para estado y camino crítico manda
> `/home/lothar/Public/SwissJob/docs/unificacion/ESTADO_Y_HOJA_DE_RUTA.md` §24 (2026-09-06); para deuda abierta manda
> `/home/lothar/Public/SwissJob/docs/unificacion/DEUDA_TECNICA.md` §0. No conviertas una cota aceptada en trabajo ni cites un
> pendiente de §9 sin revalidarlo.

---

## 0bis. Cota metodológica ganada el 2026-09-06 — el número de desarrollo MIENTE si el
## conjunto de evaluación solapa el de entrenamiento

Medido, no argumentado: la candidata `xenc-ranknet:v1` daba **0.9872/0.8604** en desarrollo
y **0.5856/0.7438** en el examen sobre pares NO VISTOS. La diferencia (≈0.40 en P1) era
MEMORIZACIÓN: 9 de cada 10 ofertas de su top-10 eran vacantes cuyos juicios habían entrado
en el entrenamiento (el muestreo de las rondas dev toma del top de los rankings, así que el
solape crece solo). La baseline mostraba 8-9/10 del mismo solape: no es un defecto del
modelo, es del INSTRUMENTO.

**Regla que queda:** antes de cualquier examen, medir el solape del top-K con el conjunto de
entrenamiento y, si es ≥3/10, evaluar sobre el universo restringido a NO VISTOS —
para todos los sistemas por igual. La regla se sella ANTES de mirar el diagnóstico
(`docs/unificacion/FREEZE_EXAMEN_2026-09-06.md`, commit b080559), nunca después. Corolario: ningún número de
desarrollo de la campaña 2026-09 debe citarse como calidad.

## 0. La regla de oro del proyecto

**Un documento puede afirmar por escrito una garantía que el código no da.** Es el hallazgo
transversal de los nueve ciclos, y se formuló dos veces:

- G5: «el commit que los introduce **declara por escrito una garantía que su código no da**».
- G6: «el código hace algo distinto de lo que **su commit, su docstring o su test de
  regresión** afirman».

Dos corolarios que los ciclos convirtieron en método:

1. **Toda guarda que fije una cota tiene que afirmar el NÚMERO literal**, y probarse por
   **mutación** (degradar la constante al valor previo y exigir rojo). Un test que lee la
   cota del módulo que audita (`getattr(mod, "_COTA", 5)`) no mide nada.
2. **Toda guarda de una propiedad de carrera se escribe con dos sesiones entrelazadas y
   ≥2 filas**, y toda guarda de un contrato cliente-servidor tiene que ejercitar el camino
   que el cliente real recorre — si nadie lo recorre, **eso es el hallazgo**.

---

## 1. Parser de salarios — `backend/services/data_normalizer.py`

Rompió **cuatro veces por el mismo sitio** (la regla de desempate). Las cuatro versiones se
validaron contra el mismo material: los **637 valores** de `jobs.salary_original`, todo
ASCII generado por máquina. Ese corpus **no puede refutar nada**: no contiene ni una
referencia, ni un año, ni una escala salarial, ni un `bis`. De ahí
`backend/tests/test_g8_corpus_prosa_salarios.py`, con 62 anuncios de prosa realista.

### La regla única vigente `[V]`

Compiten tres patrones y **gana el primero del texto**. `plain` (el que no lleva divisa, y
por tanto el único que puede casar ruido puro), si va primero **y hay otro candidato**,
debe superar **las dos** pruebas: MAGNITUD (`_low_looks_like_salary`) **Y** ANCLA LÉXICA
(abrir el texto, o ir tras una palabra de sueldo dentro de `_ANCLA_VENTANA` = 28 caracteres).

### Las cuatro cotas `xfail(strict=True)` `[V]`

Estrictas **a propósito**: un `pytest.xfail()` imperativo cortocircuita el test y jamás
avisaría de un XPASS, que es justamente la señal que se quiere.

| id | Cota (literal del código) |
|---|---|
| **A7** | «cota aparcada G5/P3-5: sin rango que casar, `single` es leftmost y se queda con el numero de escala de dos digitos (12)» |
| **A8** | «la escala mete el importe entre parentesis y `to` une los DOS parentesis, no los dos importes» |
| **D10** | «cota declarada del ancla lexica (G8/P2-1): un `plain` en medio de la prosa y sin palabra de sueldo delante pierde ante un candidato con divisa, aunque ese candidato sea una glosa entre parentesis» |
| **J3** | «el rango va invertido por pensum y el parentesis de porcentaje corta el patron; `normalize_salary` haria el swap, pero no llega» |

**D10 es la única que introduce el fix de G8**; las otras tres son preexistentes.

### Otras cotas del parser

| Cota | Motivo |
|---|---|
| «y hay otro candidato» no es cosmética `[V]` | Exigirle magnitud+ancla a `plain` **siempre** rompe tres filas reales: `12-42508 EUR`, `21-42508 EUR`, `720-2400 EUR` |
| **VÍA MUERTA** `[V]` | «un candidato con divisa y FUERA de paréntesis gana a `plain`» recupera las nueve formas y es neutra sobre el corpus vivo, **pero rompe un caso ya fijado en la suite** (`Salaire annuel 90 000 - 110 000, soit 7 500 - CHF 9 200 par mois` → `(7500, 9200)`): la glosa no siempre va entre paréntesis. **No repetirla.** |
| Moneda desconocida ⇒ importe descartado `[I]` | Mejor sin salario que un salario ×100: los factores reales medidos eran ZAR ≈ ×21, INR ≈ ×106, y había **107 filas ya corruptas** en `jobgether` |
| `_MAX_SALARY_TEXT = 200` `[V]` | Es la cota de la columna `String(200)`, y contiene un O(n²) medido en **37 s** con `'9'*16000` |
| `_MAX_CHF_INTEGER = 2**31 - 1` `[I]` | `salary_*_chf` son INT4 y el multiplicador de periodo puede desbordar partiendo de un valor que sí cabía |

> **Regla general para TODO scraper** (y la más cara de olvidar): deja `salary_*_chf = None`
> y pasa `salary_original` + `salary_currency` + `salary_period`. `DataNormalizer` convierte.
> **Prellenar los `_chf` con una divisa que no sea CHF los guarda sin convertir** —
> `normalize_salary` tiene early-return si ambos `_chf` están puestos — y eso es corrupción
> de ~2000× en €/hora.

---

## 2. Deduplicación

### 2.1 La cota estructural que condiciona todo lo demás `[I]`

`paraphrase-multilingual-MiniLM-L12-v2` tiene **`max_seq_length = 128` tokens** (medido en
vivo) y `build_job_text` no trunca ⇒ el encoder ve el arranque de la descripción, que suele
ser **boilerplate del empleador**. Con umbral 0,95 el coseno deja de medir identidad y mide
**cuánto boilerplate comparten**:

```
boilerplate x0 (  0 chars) -> coseno=0.4502
boilerplate x2 (344 chars) -> coseno=0.9757  DUPLICADO
boilerplate x4 (688 chars) -> coseno=1.0000  vectores IDENTICOS
```

…entre «Sachbearbeiter Finanzbuchhaltung» y «Gärtner Grünflächenunterhalt». **Subir el
umbral no sirve.** El vector está persistido en pgvector y lo consumen matching **y** dedup:
cambiar el texto embebido exigiría **re-embeber el corpus entero**.

### 2.2 Cross-idioma: RETIRADO `[V]`

La excepción que se saltaba la puerta léxica cuando los idiomas diferían se **retiró entera**
(`0465681`). Tres motivos medidos con el encoder real:

1. **La separación estaba invertida**: una maestra de primaria (DE) y un contable (FR) del
   mismo municipio puntúan **0,8220**, por encima del duplicado real (**0,8195**). No existe
   umbral que recoja el segundo sin el primero.
2. **No servía de nada**: a umbral 0,95 el prefiltro SQL mata el par una capa antes. Sobre
   200 activas, los pares cross-idioma son **0 a los cuatro umbrales** probados.
3. **El precio de equivocarse no es cosmético**: `mark_duplicate` escribe `duplicate_of`
   **y `is_active=False`**. Este proyecto ya perdió **664 vacantes reales** así.

**Cota aceptada:** la misma vacante publicada en dos idiomas **no** se deduplica por esta
vía. Lo cubre `fuzzy_hash` cuando el título coincide. Es el lado seguro: un duplicado que
sobrevive se ve en el catálogo; una vacante real desactivada, no.

**Si alguna vez hace falta reabrirlo, NO basta con bajar el umbral.** El discriminante que
sí cruza idiomas es el **coseno de los títulos solos** (sin boilerplate): medido sobre 8
pares reales DE/FR y 8 falsos del mismo municipio, separa en el sentido correcto —
`min(reales)=0,6067 > max(falsos)=0,5033` — al contrario que el coseno del texto completo.
Haría falta ese discriminante **Y** su propio umbral **Y** abrir el prefiltro; y por (2) hoy
no tendría ningún par sobre el que actuar.

> ⚠ **El docstring del método sigue diciendo lo contrario.** Ver §8.

### 2.3 Otras cotas de dedup

| Cota | Motivo |
|---|---|
| Exclusión `Job.source != source` `[V]` | Deliberada; los reposts intra-fuente los cubre la identidad exacta (`hash` / índice único de `url`) |
| `_SEMANTIC_CANDIDATE_LIMIT` por antigüedad `[I]` | Puede dejar fuera al duplicado real; falso negativo aceptado |
| Caída al barrido exacto por saturación HNSW `[V]` | Si **todas** las filas devueltas por el índice caen dentro del radio, el conjunto puede estar truncado y el canónico podría cambiar. Se compara contra **lo que el índice devolvió de verdad**, no contra el tope pedido: `hnsw.ef_search` (40) manda sobre el `LIMIT` |
| Falso positivo entre vacantes del mismo empleador `[V]` | La puerta es LÉXICA: dos títulos que comparten un tercio del léxico pueden casar si además comparten cantón y no declaran salario |
| `find_same_source_clone` NO escribe nada `[I]` | Solo `select`; el llamante cuenta y loguea. «La lección de las 664 vacantes recuperadas está respetada» |
| `fuzzy_hash` sin versión ni backfill automático `[I]` | Cambiar la fórmula obliga a ejecutar el script de backfill a mano; nada lo hace cumplir |
| El superviviente de la canonización conserva SU contenido `[I]` | En 254 de 305 grupos el clon es más reciente; se autocura en la primera cosecha posterior |
| Reemisión con id nuevo NO es canonizable `[I]` | Medido en las 17 fuentes con grupos gemelos: la decisión de no canonizar más fuentes está medida, no supuesta |

> **La maniobra de canonización ya NO es hipotética: se ejecutó el 2026-08-27** (commit
> `2462717`). Las dos cotas de arriba describen ahora el estado real de la base, no un plan.
> Cifras y verificaciones posteriores en **§9**.

---

## 3. Matching, LLM y embeddings

El matcher del BFF (tres etapas, seis pesos, re-ranking LLM, umbral) se retiró el
2026-10-13 y sus cotas se fueron con él (historia: `git log -p` de este fichero,
antes del 2026-12-29). El matching vive en `jobhunt_core/matching.py`; sus cotas
están en §O («sólo `cosine-baseline:v1` activa»), en DT-144/DT-145 del ledger y en
`docs/unificacion/CONTRATOS_FASE_A.md`.

| Cota | Motivo |
|---|---|
| Alerta de profesor **sobre-inclusiva a propósito** `[I]` — VIGENTE, con fuente nueva (2026-10-20) | «esta alerta es opt-in y su razón de ser es NO perder la vacante». Lo que cambió es de DÓNDE lee: ya no consulta `jobs.category='H'` de la tabla legacy —congelada desde el corte, que la dejó devolviendo cero candidatas EN VERDE durante semanas— sino `GET /v1/vacancies?category=H&since=…` del núcleo (DT-148 A1). El filtro fino de NIVEL primaria sigue siendo local y sigue siendo sobre-inclusivo a propósito |

---

## 4. Crawler y scraping

| Cota | Motivo |
|---|---|
| **El incremental gatea LISTADOS, no DETALLES** `[I]` | `_collect_page_jobs` baja el detalle de todos los stubs **antes** de evaluar `_page_all_known`. Con `RATE_LIMIT_SECONDS=2.0` y `PAGE_SIZE=20`, una página íntegramente conocida cuesta **20 peticiones + 40 s diarios para no aprender nada**. Afecta a `schuljobs`, `myscience`, `gastrojob`. Aparcado con evidencia — y **contradice la premisa declarada** del cursor incremental |
| **Los 15 scrapers corren EN SERIE** `[I]` | Paralelizarlos bajaría 321 s → ~140 s (2,3×), pero **15 conexiones simultáneas desde una IP son una huella distinta de 15 secuenciales**. Es una llamada de criterio del dueño, no una optimización que un auditor deba dar por buena. **No aplicado** |
| Degradación parcial = `ok` `[I]` | Política declarada. `adzuna` mete tres sub-fuentes (DE/AT/GB) bajo un `source_key`: sale `ok` si una de las tres trae ofertas |
| Prioridad `error > None > known_page` `[I]` | `_stop_reason` solo toma esos tres valores en todo el backend (verificado con `grep` sobre los 5 ficheros que lo asignan), así que no puede colapsar un cuarto estado |
| `jobicy.py` NO se borra pese a estar desactivado `[I]` | Tiene 21 menciones en 5 ficheros de test como fixture genérica de «un provider cualquiera» |
| `restricted.py` — gating doble real `[V]` | Sin credencial de partner **no se instancian**: 0 peticiones, nunca scraping público. Verificado en G1, G3 y G5 |
| `Retry-After` se ignora `[I]` | Siempre backoff exponencial propio. «Sin medir → no lo priorizo» |

### El bug de autolimitación del presupuesto (cerrado, pero léelo antes de tocarlo) `[I]`

El presupuesto se derivaba de una media móvil **cuyo insumo estaba capado por el propio
presupuesto**: la EMA nunca podía aprender una demanda mayor que el techo que ella misma
fijaba. Con cosecha *newest-first*, lo que quedaba bajo el horizonte se hundía y **no se
recuperaba jamás** — y nada lo contaba: ni `window_skipped` (nunca se descargó) ni error
(el run fue «correcto»). Pérdida silenciosa.

El arreglo usa la señal que ya existía (`_stop_reason`): si el run agotó el presupuesto
**SIN** early-stop, terminó «con hambre» y la pasada siguiente **reabre el bootstrap**.
Caso agudo: `tes`, donde el servidor impone **una oferta por página**, así que el margen de
seguridad de «una página» era **UNA OFERTA**.

---

## 5. Redacción de secretos — `backend/utils/redact.py`

Vive en **un solo sitio** y se aplica en las **dos raíces** —el filtro de logging sobre los
handlers del root, y `fetch_diagnostics.record()`—, no parcheando cada llamada: «alguien
tiene que acordarse» es exactamente la fragilidad que se está cerrando.

| Cota | Motivo |
|---|---|
| **La credencial en el PATH sin nombre NO se cubre** `[V]` | jooble (`/api/<clave>`) es indistinguible de un segmento de ruta cualquiera. Se tapa **en origen**, con el `diag_url` que el provider ya pasa |
| **Falso positivo conocido y aceptado** `[V]` | Barrido sobre 18.025 líneas del journal vivo: **36 líneas cambian y 31 son el banner de arranque de Celery** (`key=ai` es una *routing key*, no una credencial). Se acepta porque no pierde información — la misma línea sigue mostrando el nombre de la cola dos veces. Un umbral de longitud lo taparía **y dejaría fuera las credenciales cortas**: no se pone |
| **Percent-encoding: fuga residual** `[I]` | La guarda `if valor.startswith(("%", "{"))` —que existe para no romper el `msg % args` de una plantilla sin formatear— **no puede distinguir `%s` de `%2F`**. Un secreto que empiece por `+` o `/` percent-codificado (`%2B…`, `%2F…`) sale entero. Alcanza a `signature`/`sig`/`hmac`, que están en la lista **precisamente por ser base64**: ~3 % de los secretos base64, y es fuga **TOTAL, no parcial** |
| El filtro puede reventar a su llamante `[I]` | Llama a `record.getMessage()` dentro del filtro, y las excepciones de un `Filter` no las captura `Handler.handle`. Invierte el contrato «logging nunca revienta a su llamante». Prevalencia medida: **0** |
| `jobhunt_core/` **no tiene redacción alguna** `[I]` | Su autenticación va por cabecera (`HTTPBearer`), no por query string |

---

## 6. Sombra, gate y entrega (core)

| Cota | Motivo |
|---|---|
| **Gracia del gate = EVIDENCIA POSITIVA** `[V]` | La ausencia de evidencia **nunca** concede la gracia (*ausencia de evidencia ≠ evidencia de ausencia*). Costó **cuatro reinterpretaciones**, cada una con su falso VERDE o falso ROJO reproducido; la última la fabricaba sola la purga de retención. El docstring lo dice en su encabezado: «lleva cuatro ciclos reinterpretándose» |
| `perdida == 0` y `outbox_dead == 0`, estrictos `[I]` | Un solo dead pinta el ciclo en rojo y resetea la racha de 7. Deliberado |
| **El deadlock entre sentencias EXISTE y se decide NO tocarlo** `[I]` | Se reprodujo, «su dirección de fallo es benigna y su frecuencia medida es cero» (0 en 600 ciclos). Solo se unifica el orden de lock **dentro** de cada sentencia, que es gratis. Razón escrita: «forzar el orden dentro de `retire_poisoned` es lo que rompió esta zona en G5, G6 y G7» |
| El modelo de locks descansa sobre una invariante **del llamador** `[I]` | «un solo mark por iteración». Ningún sitio del módulo la enuncia. Se acepta hoy; Fase C la rompería |
| `lease_overrun` puede contar una fila dos veces `[I]` | «es un contador de alarma, no una métrica de gate» |
| El espejo del criterio de la gracia es exacto **fila a fila**, aproximado **entre filas del mismo lote** `[I]` | Precondición inalcanzable con el esquema legacy actual: `is_active` está presente en 5.972/5.972 filas |
| `job_ref` identifica al **SLOT, no a la vacante** `[I]` | Medido: 569 `source_listings` `legacy:*` con más de una vacante. Riesgo **DIFERIDO**: el fix real (ref por `vacancy_id`) es otro trabajo |
| El código de cutover de un solo uso **NO se refactoriza** `[I]` | `_classify_expected` (CC 66) y `verify_migration` (CC 41): «con la maniobra de migración pendiente, tocarlos ahora es exactamente lo que no hay que hacer. Anotar y dejar» |
| El `commit` por entrega del dispatcher se conserva `[I]` | ~13 s/día. «Es un intercambio deliberado que compra corrección» y toca un camino crítico recién estabilizado tras ocho ciclos |
| Los INSERT por par del dedup core siguen uno a uno `[I]` | 0,064 ms de ida y vuelta, 2.549 candidatos/mes; y `rowcount` de un `executemany` **no es fiable** para el contador que el gate lee |

### `ensayo_c2`: el único ejemplar del corpus del holdout de agosto `[V]`

Descubierto por la auditoría G9 (P3-E) y **verificado aquí con `SELECT`**: la base
`ensayo_c2` del clúster local (169 MB, 27.723 vacantes) es la **única** copia del corpus
sobre el que se muestreó y etiquetó el holdout `holdout-dedup-2026-08-23`. Los 115
`vacancy_id` del `holdout_map.csv` están **todos** allí y **ninguno** en el corpus vivo:
el holdout nunca se midió sobre este corpus, y por eso no hay nada que restaurar —hay que
volver a muestrear (protocolo intacto, semilla nueva, excluyendo los pares que ya viven en
`labeled_dedup_pairs`, incluidos los 187 de `positive-stratum-v1`).

- **No estaba en ningún inventario** y convive con tres bases de ensayo desechables
  (`jobhunt_cap_*`, `jobhunt_rehearsal_pf_*`, `swissjobhunter_migration_smoke`): cualquier
  limpieza rutinaria la habría borrado sin que nadie lo notara. Queda declarada aquí.
- **Respaldada fuera del clúster por el propietario el 2026-08-27.** No la borres ni la
  reutilices como base de ensayo: es un **archivo histórico**, no un desecho.
- El resultado del holdout (precision 0.636 / recall 0.259) se conserva como medición
  histórica **sobre otro corpus**; la cohorte se declara retirada.

### `claims` y la retirada por veneno `[V]`

- `attempts` = transportes **EJECUTADOS**; se consume en el **resultado**, nunca en el
  claim (garantía: *no gastar intentos sin transporte*).
- Eso abría un agujero: un payload que **mata al proceso** del dispatcher nunca marca, no
  consume `attempts`, el dead-letter por agotamiento **jamás llega**, y como el claim ordena
  por `next_attempt_at NULLS FIRST` ocupa la **cabeza de la cola**.
- `claims` = **reclamos consecutivos SIN resultado**, a 0 en cuanto la entrega produce uno.
- **Por qué 25**: con el beat cada 5 min son ~2 h de crash-loop ininterrumpido sobre el
  MISMO mensaje, y como **triplica** `MAX_ATTEMPTS` (8), un destino simplemente caído
  siempre muere antes por la vía normal.
- Backfill `claims = attempts`: cota **inferior honesta** que jamás mete una fila sana en el
  umbral de veneno.

---

## 6bis. Búsqueda por subcadena del catálogo — el suelo de los 3 caracteres `[I]`

**Medido en producción el 2026-10-21** (DT-148 A18-01), sobre 227.053
revisiones y un NAS con loadavg 6,5 en 2 CPUs:

| Consulta | Resultados | Tiempo |
|---|---|---|
| `q=python` (6 car.) | 116 | **0,6 s** |
| `location=zur` (3 car.) | 610 | **0,3 s** |
| `location=Zürich` | 2.571 | **2,1 s** |
| `location=Remote` | 2.534 | **2,0 s** |
| `location=zzz-no-existe` | 0 | **0,1 s** |
| `q=py` (2 car.) | 440 | **20,5 s** |
| `q=a` (1 car.) | 93.897 | **30,2 s** |
| `location=a` (1 car.) | 52.540 | **34,9 s** |

**La cota: por debajo de 3 caracteres el índice trigrama NO SIRVE.** Un
trigrama son tres caracteres; con uno o dos no hay ninguno que buscar, así que
Postgres vuelve al escaneo secuencial con recheck. No es un fallo del índice ni
de la consulta: es cómo funciona `pg_trgm`.

**Qué NO es esta cota.** No es deuda nueva: `q` se comporta así desde
`core0045` y lleva semanas en producción. DT-148 A18-01 añadió `location` con
EL MISMO perfil de coste —no peor— y de paso bajó el caso normal de **86,4 s a
2,0 s** con `core0057`, porque antes la condición era `position()`, que ningún
índice puede servir.

**La mitigación obvia y por qué NO se aplicó sola**: exigir 3 caracteres antes
de disparar la búsqueda quitaría los casos de 20-35 s de los dos campos. Son
pocas líneas en el frontend, que ya debounce. Pero cambia el comportamiento de
`q`, que lleva semanas en producción y puede estar en uso con dos caracteres, y
«no busco hasta que escribas tres» es una decisión de producto que debe VERSE
en la interfaz, no ocurrir en silencio. **Queda propuesta al propietario**, no
ejecutada.

## 7. Tests e infraestructura

| Cota | Motivo |
|---|---|
| `EXISTS` en la misma transacción, **y no `pg_stat_user_tables`** `[V]` | Las estadísticas del recolector van con retraso y una tabla sucia que llegara tarde contaminaría el test siguiente |
| El esquema a ámbito de sesión no pierde fidelidad `[V]` | `create_all` y los DDL son idempotentes: «si estuviera mal, estaría mal también la primera vez» |
| `tests_live/` **fuera de `testpaths`** `[V]` | Único autorizado a gastar dinero y depender de la red. Comprueba contra el proveedor real las mismas propiedades de forma que finge el doble, **y quien juzga es el MISMO parser que usa producción**: es lo que impide que el doble y la realidad diverjan en silencio |
| El doble de LLM sustituye **solo la llamada saliente** `[V]` | Prompt, parseo, saneo, batching, caché y elección de fallback siguen siendo código real y **siguen pudiendo fallar**. Mockear aquí **aumenta** lo que la suite puede refutar |
| `NullPool` se CONSERVA en la suite `[I]` | El pool normal ahorraría ~150 s más **pero rompe 85 de 85 tests** (`pytest-asyncio` en modo `auto` crea un bucle por test), y hay tests que dependen del comportamiento del pool. «Se aborda después, nunca a la vez» |
| ⚠ **Dos `pytest` concurrentes se pisan** `[I]` | El teardown hace `TRUNCATE ... CASCADE` de todas las tablas de `swissjobhunter_test`: dos corridas simultáneas = deadlocks y falsos rojos. Un rojo de 8F+2E se cerró como artefacto de concurrencia |
| Cada test del core sigue creando **su** BD desechable y migrándola desde cero `[V]` | La optimización de `run_alembic` quita el `fork` y el `import`, no la fidelidad. No se comparte base, ni esquema, ni estado de Alembic |
| ⚠ **Los tests del core exigen el override de desarrollo** `[V]` | Desde `ae7fbf2` el compose base **no monta** `./jobhunt_core`. `docker compose run --rm core-migrate python -m pytest …` **a secas prueba el código de la IMAGEN**, no el árbol de trabajo, y puede salir verde sobre código que no es el que acabas de editar. El comando correcto lleva `-f docker-compose.yml -f docker-compose.dev.yml` |

**Contadores vigentes al 2026-08-27** (los aporta el propietario, no re-medidos en esta
pasada — `[I]`): core **689** (675 + 14 regresiones de G9), backend legacy **2.280** (+4 xfailed), backend de portfolio
**1.823** (+1 skip), frontend **330**.

**Protocolo de sondas** que las auditorías siguieron y conviene mantener: escrituras **solo**
contra `swissjobhunter_test`, en transacción revertida; contra producción **solo `SELECT` y
`EXPLAIN (ANALYZE, BUFFERS)` sobre `SELECT`**; claves Redis con prefijo, borradas al
terminar; **ningún servicio reiniciado, recreado ni reconstruido**; árbol del repo intacto.

> **Trampa de instrumento, medida:** el muestreo de `pg_stat_*` debe hacerse **desde
> conexiones distintas**. Dentro de una misma transacción, `stats_fetch_consistency = cache`
> sirve una instantánea cacheada — la primera medición de la auditoría de optimización dio
> «0 escrituras» por eso.

---

## 8. Afirmaciones falsas — RE-VERIFICADAS el 2026-08-27 por la tarde

> ⚠ **Esta sección se titulaba «Afirmaciones falsas VIVAS (no corregidas)» y era ella misma
> una afirmación falsa.** Al comprobar sus seis entradas **una a una contra el código**,
> **cinco ya estaban corregidas** — dos de ellas por `de56ae0`, minutos después de que se
> escribiera esta sección; las otras tres el 2026-08-26, o sea **antes**. El registro de
> cotas se convirtió en el ejemplo de §0 aplicado a sí mismo. Es exactamente por eso que
> una entrada `[V]` tiene que re-verificarse cada vez que se cita, no heredarse.

### Cerradas — comprobadas hoy en el código `[V]`

| Dónde | Qué afirmaba | Comprobación de hoy |
|---|---|---|
| `backend/services/deduplicator.py`, docstring de `find_semantic_duplicates` | «la puerta se SALTA cuando los idiomas declarados difieren» | ✅ **Corregido** (`de56ae0`). El docstring habla ya en pasado de «la excepción que **saltaba** la puerta léxica», y el comentario del cuerpo explica que `a63745c` la retiró |
| `backend/services/scheduler.py`, log de resumen | «URL check weekly Sun 03:00» | ✅ **Corregido** (`de56ae0`). `grep -n "weekly\|Sun" backend/services/scheduler.py` no devuelve **ni una línea** |
| `backend/scrapers/irishjobs.py`, docstring | Los dos hosts «se deduplican por ese `id` de plataforma» | ✅ **Rectificado** el 2026-08-26 (`319fbe7`). El docstring dice ahora que los ids compartidos entre hosts son **0**, que las descripciones idénticas tienen ids distintos y que `_dedupe_new` **nunca** ha deduplicado cross-host |
| `backend/services/groq_service.py` | «Este es el único borde por el que entra la respuesta del LLM» | ✅ **Rectificado** el 2026-08-26 (`c056837`). El comentario lo declara FALSO y explica el segundo borde (la caché); `_get_cached` re-sanea lo que lee y la clave lleva versión de esquema |
| `jobhunt_core/delivery.py`, pre-SELECT de `mark_delivered` | «las filas que va a tocar el UPDATE son **exactamente éstas**» | ✅ **Rectificado** el 2026-08-26 (`4fe2378`). La frase ya no está en el fichero |

### Abierta — y no se puede cerrar

| Dónde | Qué afirma | Qué es en realidad |
|---|---|---|
| **`fbe22f0`**, mensaje del commit de consolidación `[V]` | «1.083 escrituras/s, 42 GB de WAL al día» | Medido con **dos instrumentos independientes que coinciden dentro del 0,6 %**: **559–979 UPDATE/s** (48,3 M/día) y **228 GB/día**. **Un mensaje de commit es inmutable**: esta entrada no se cierra nunca, solo se anota. Las cifras válidas son las del informe de optimización. ⚠ `PROMPT_AGENTE_EXTERNO_2026-08-27.md` propagó la cifra refutada |

---

## 9. Estado operativo — lo que está pendiente y NO es código

> **Actualizado el 2026-08-27 por la tarde.** Las dos maniobras que esta tabla listaba
> como pendientes **se ejecutaron esa misma mañana**. Lo que sigue abierto está abajo,
> en «Sigue pendiente».

### Ya hecho el 2026-08-27

| Qué | Estado verificado |
|---|---|
| **Migración legacy `b3c7d1a95e42`** | ✅ **APLICADA** `[V]`. `SELECT version_num FROM alembic_version` → `b3c7d1a95e42`, y los tres defaults leídos de `information_schema.columns` **en la base real** son `clock_timestamp()`: `jobs.first_seen_at`, `jobs.last_seen_at`, `match_results.created_at`. 37 regresiones de marcas de agua en verde. Copia previa en `/home/lothar/Documents/swissjob_pre_b3c7d1a95e42_20260827.sql.gz` |
| **Scripts de canonización de identidad** | ✅ **EJECUTADOS** contra `swissjobhunter` (local), commit `2462717`, autorizados por el propietario `[V]`. Ensayo en seco y ejecución dieron cifras **idénticas**. g3 (arbeitnow + jobgether): 5.419 identidades reescritas, 406 clones fusionados, 30 `match_results` descartados y **0 con señal del usuario**, 5.263 slots de sombra reapuntados + 371 de clones. g6 (irishjobs): 879 reescritas, 40 clones, 0 descartes, 879 slots reapuntados + 40 de clones. Copia previa en `/home/lothar/Documents/swissjob_pre_canonizacion_20260827.sql.gz` (117 MB, incluye el esquema `jobhunt`). **Los ficheros del repo siguen terminando en `ROLLBACK`: seguros por defecto** |
| **La otra mitad: `shadow/canonical_refs.py`** | ✅ **EJECUTADA** en la misma parada `[V]`. 6.298 filas canonizadas en el mapa; 10 juicios y 162 pares re-mapeados |
| **Comprobación posterior — huérfanos** | ✅ `[V]` re-medida hoy con la consulta literal del PASO 7 del script: **1.335** slots huérfanos en las tres fuentes canonizadas (arbeitnow 1.274 + jobgether 21 + irishjobs 40) = los **924** previos + 371 + 40, **exactamente lo previsto**. NO los 7.477 que habrían delatado el fallo que el PASO 7c evita |
| **Comprobación posterior — etiquetas** | ✅ `[V]` re-medida hoy: **91 de 91** juicios siguen resolviendo contra `source_listings` de fuentes `legacy:%` → **cero etiquetas perdidas**. De los 779 pares de `seed_duplicate_of`, **261** tienen sus DOS refs resueltos (la medición previa a la maniobra, del 2026-08-26, daba 260 mapeables y anticipaba perder 1; no se perdió ninguno). 0 pares quedaron con `job_ref_a = job_ref_b` |
| **Comprobación posterior — sombra drenada** | ✅ `[V]`: `jobhunt.shadow_change_log` con **0** filas sin aplicar (`applied_at IS NULL`) sobre 16.173, y el slot `jobhunt_shadow` activo con retención de pocos KB. El GATE-SOMBRA **no** se invalidó: no hubo que soltar el slot ni re-sembrar el snapshot |
| **Imagen operativa inmutable del core** | ✅ **DESPLEGADA** `[V]` (`f728518` + `ae7fbf2`). Los tres procesos publican `release=ae7fbf2` (comprobado con `printenv RELEASE_SHA` en `core-api`, `core-worker` y `core-capture`), `/v1/ready` responde `authoritative: true` y `core-api` reporta *healthy*. `docker inspect` confirma **0 mounts** en `core-api`. Ver §9.1 |
| **`core-capture`** | ✅ **YA reiniciado** `[V]` desde el 2026-08-26; la avería O-1 está cerrada |
| **NO reiniciar `worker`/`worker-ai`/`backend`** | ✅ **REGLA LEVANTADA** `[V]`. Existía solo para proteger la canonización, que los paró ella misma en su paso 1 y ya terminó. Los tres corren desde el rearranque de hoy |

### 9.1 El arreglo que abrió el fallo simétrico (léelo antes de citar `bf3fbfd`)

`bf3fbfd` (2026-08-26) **no es el cierre definitivo** de la avería de `/v1/ready`, y
cualquier documento que lo presente así está desfasado. Es el caso didáctico de la regla
de oro de §0, encontrado por una auditoría **externa** el 2026-08-27 (P1-3):

| Versión | Qué hacía `_expected_head()` | Fallo |
|---|---|---|
| Antes de `bf3fbfd` | `@lru_cache` sin clave: expectativa fijada para toda la vida del proceso | **Falso ROJO** — dos días de 503 con la BD sana |
| `bf3fbfd` | Releía la cadena del volumen montado, en caliente | **Falso VERDE** — el proceso sirve la release A mientras ficheros y esquema van por la B |
| `f728518` + `ae7fbf2` (vigente) | `_EXPECTED_HEAD` se lee **una vez al importar**, de la misma imagen que trae los handlers; si no se puede leer, el proceso **no arranca** | — |

Lo que cierra la incoherencia no es la lectura sino el **despliegue**: el perfil operativo
ya no monta el código, así que cambiar la cadena exige cambiar la imagen, y eso recrea el
proceso. `/v1/health` publica además `release` + `alembic_expected`, y **las dos sondas** llevan
`authoritative` (G9 P2-A: solo lo tenía `/v1/ready`, y health es la primera del ritual de
verificación). Es **false** en el perfil de desarrollo —código montado: verde
**informativo**, no autorización para operar— y también con `RELEASE_SHA=unknown`, porque
una release que el proceso no sabe nombrar no verifica nada (G9 P2-B). `[V]` — leído en
`jobhunt_core/api/main.py:158-235` y comprobado contra los tres procesos vivos.

### Sigue pendiente

| Qué | Estado verificado |
|---|---|
| **Rotar `GEMINI_API_KEY`** | ✅ **RIESGO ACEPTADO por decisión expresa del propietario (2026-08-29)**. NO se rotará y **deja de ser bloqueante de nada**: ni del despliegue, ni del cutover, ni del merge a `main`. Lo que sí está cerrado `[V]`: el canal que la publicaba, desde `7ef7d89` (2026-08-26) — verificado en vivo, no hay exposición NUEVA. Lo que queda es lo ya publicado en el journal del host, que cerrar el canal no borra. Alcance real del riesgo: quien tenga acceso al host puede usar la clave contra la cuota de Gemini del propietario; no da acceso a datos del proyecto. **Los auditores NO deben volver a elevarlo**: si aparece en un informe futuro, es una cota aceptada, no un hallazgo |
| **`core-api` sin healthcheck en producción** | ✅ **CERRADO** (comprobado el 2026-09-24 y otra vez el 2026-12-10): `prod` y `qnap` llevan healthcheck de `core-api` contra `/v1/ready`. |
| **`RELEASE_SHA` sin hornear en producción** | ✅ **CERRADO**: `docker-compose.prod.yml` hornea `RELEASE_SHA` como build arg, `scripts/deploy_nas.sh` construye con el SHA exacto de `github/main` y `check_core_release.py` verifica que la release sea nombrable. |
| **El NAS** | ✅ **SUPERADO**: el NAS corre el núcleo y el BFF de producción (`point5-9f2bf4b` / `point5-7d117f5` al 2026-12-10); la canonización se aplicó en el corte del punto 4. |
| **Carga y congelado de la cohorte de dedup** | 🔄 **EN CURSO** por otro agente al cierre de esta pasada. `jobhunt.labeled_dedup_cohorts` estaba **vacía** al medirlo `[V]`. **Resultado no documentado aquí: no se conocía al escribir esto.** Va DESPUÉS de la canonización, que ya está hecha, así que el bloqueo que lo retenía ha desaparecido |

---

## 10. Dónde está la versión larga

| Tema | Documento |
|---|---|
| Los once ciclos, por ciclo y por repo | Retirados del árbol tras consolidarse aquí. Recuperables del historial del repo de documentación: `git log --diff-filter=D --name-only -- 'AUDITORIA_GLOBAL_*' 'AUDITORIA_BUGS_C*'`. **No son estado actual**: varias de sus cifras fueron refutadas después por quien las implementó |
| La fase de optimización | `/home/lothar/Public/OPTIMIZACION_{CORE,LEGACY,PORTFOLIO}_2026-08-27.md` |
| Estado y contadores vigentes | `/home/lothar/Public/SwissJob/docs/unificacion/ESTADO_Y_HOJA_DE_RUTA.md` **§20** (§19 es la foto previa al 2026-08-27) |
| Decisiones ratificadas del propietario | `/home/lothar/Public/SwissJob/docs/unificacion/ACTA_DECISIONES_2026-08-26.md` |
| Operación de la sombra y la maniobra de canonización (ya ejecutada) | `jobhunt_core/shadow/RUNBOOK.md` §7 |
| La auditoría externa del 2026-08-27 (veredicto NO-GO, 5 condiciones) | `/home/lothar/Public/AUDITORIA_EXTERNA_BUGS_2026-08-27.md` y `AUDITORIA_EXTERNA_DISENO_2026-08-27.md` |
| Contratos del core | `/home/lothar/Public/SwissJob/docs/unificacion/CONTRATOS_FASE_{A,B,C}.md` |


## §N. Cotas del traspaso de productores (punto 4, 2026-09-22)

Medidas contra producción durante el corte. Acta: `docs/audits/POINT4_CUTOVER_2026-09-22.md`.

| Cota | Por qué se acepta |
|---|---|
| **La fuente legacy y la nativa conviven** hasta que `archive.py` retire la rancia (`CORE_CORPUS_STALE_DAYS=120`) | Cerrar las encarnaciones legacy en el corte se PROBÓ (28.767 cerradas) y se revirtió el mismo día: con `admission_window_days=7` el nativo **no readmite** lo que el portal publicó antes, así que cerrar restaba cobertura viva en vez de solo evitar duplicados (arbeitnow 19.523 cerradas frente a 2.780 nativas). Duplicado temporal < pérdida de catálogo |
| **El `canton` del histórico legacy no se repara** | ~4.500 canónicas por un campo que hoy consume UNA búsqueda semanal (canton=GE sobre organismos internacionales, que vienen de globaljobs). Lo NUEVO sí lo lleva: los cuatro normalizadores suizos nativos lo exponen. **MATIZADO el 2026-10-21 (DT-148 A18-01)**: esos cuatro lo exponen, pero son cuatro de 41 productores, así que a escala del corpus `canton` aparece en el **8,5 %** de las canónicas creadas los últimos 14 días y en el 9,8 % de 5.000 activas muestreadas. La cota se queda —repararlo sigue sin merecer la pena—, pero NO autoriza a filtrar por cantón: hacerlo escondería el 90 % del corpus. El filtro de ubicación de la búsqueda vive sobre `location` (100 % de cobertura) |
| **`myscience`, `gastrojob` y `tes` no se portan** | 15, 7 y 4 ofertas en 7 días. `gastrojob` además usa Playwright. Su histórico se conserva; reabrirlo exige una decisión, no un olvido |
| **`stelle_admin` y `schuljobs` quedan fuera** | Sin altas desde el 27-08 y el 25-08. Portar una fuente que no produce sería trabajo sin lector; declararlas sanas sería falso |
| **`jobicy` no se activa** | El worker R5 nunca lo cosechó (`LEGACY_DISABLED_PROVIDERS=["jobicy"]` se puso para conservar cobertura). Activarlo sería cobertura NUEVA, no un traspaso |
| **irishjobs lee 3 páginas por host, no 8** | El portal se ralentiza progresivamente: 1,3 s una página suelta, 105 s ocho seguidas, >40 s la novena. El scraper que se retira nunca lo nota porque su cursor incremental para antes; el nativo siempre empieza en la 1. Se declara el presupuesto para que el barrido cuente como completo en vez de dejar `last_complete_at` en NULL para siempre |
| **Jobgether descarta los anuncios de identidad ambigua** | El portal republica una misma oferta como varias plazas con el mismo título, empresa y slug canónico (3 de 139 identidades). No se arbitra por orden. El productor que se retira pierde esas mismas filas por choque con `ix_jobs_url`: descartarlas ES paridad. El recuento viaja en `next_cursor["ambiguous"]`, no como fallo del barrido |

**Regla que estas cotas dejan escrita:** antes de culpar a un portal, comparar
nuestro patrón de petición con el del productor que se retira. Los cuatro
bloqueos que frenaban el traspaso (429 de NAV, 403 de Jobgether, ReadTimeout de
irishjobs, 4% perdido en Jobgether) eran nuestros, no suyos.

### Punto 5 (2026-09-22/23) — decisiones y NO-cotas

> ⚠ **Una entrada de esta tabla fue RETIRADA por falsa.** Decía que el p95
> residual era saturación del host y que «el trabajo propio son ~0,4 s, que es
> el mínimo observado». **Ni el loadavg ni un mínimo separan trabajo de
> espera**, y al trazar una petición completa resultó que el cuello dominante
> era nuestro: detectar el idioma de cada oferta servida, ~90 s por petición.
> Se deja escrito el error porque su forma se repite: *atribuir al entorno lo
> que no se ha separado* es una hipótesis disfrazada de cota.

**Lo que hoy NO es una cota aceptada, sino un incumplimiento abierto:**

| Hecho | Estado |
|---|---|
| Ninguna lectura habitual baja del p95 de 2 s (catálogo 2,420 s; feed 20 3,040 s; pantalla principal 2,554 s) | **ABIERTO.** No se acepta como cota: el contrato vigente es el sellado, y lo que falta está identificado y es medible (§10 del acta) |
| La primera carga de la pantalla principal cuesta 10,196 s contra un presupuesto de 5 s | **ABIERTO.** Recorrer el feed una vez por cambio de versión es inevitable; que lo pague el usuario, no |
| La cola de latencia de las rutas de 20 sigue sin atribuir | **ABIERTO.** Con n=20 el p95 es el máximo: un solo pico decide. Exige observación correlacionada |

**Decisiones deliberadas que SÍ deben respetarse:**

| Decisión | Por qué |
|---|---|
| **El recorrido del feed se cachea por VERSIÓN declarada por el core, nunca por tiempo** | Recorrerlo era el 87-89 % del coste (47,5 s frío / 11,5 s caliente). Una caché por TTL podría servir un feed rancio; una por versión no, porque si el feed servido cambia, la versión cambia. Sin versión fiable **se recorre**: degradar el rendimiento es aceptable, devolver datos viejos no |
| **Un `If-None-Match` NO era la solución** | El ETag se deriva del payload, así que el core construye la página igual para contestar 304: ahorra transferencia, no cómputo. Si quieres ahorrar CÓMPUTO, el validador no puede depender del cómputo. **Vía muerta**, no volver a intentarlo |
| **Sólo se cachea el recorrido COMPLETO; el estado de usuario está en la VERSIÓN y las escrituras invalidan** | Uno cortado por `needed` no puede responder a quien pida más. La fila anterior de esta tabla decía «sólo la parte inmutable, el estado se relee siempre»: era **falsa** con `CORE_FEEDBACK_ENABLED=True`, porque `state.feedback` viaja en el payload del core y se cacheaba (regresión viva el 23-09, retirada el mismo día). Hoy el digest incluye `s.updated_at` y `v.primary_incarnation_id`, el BFF relee la versión al terminar el recorrido y `CoreFeedback._write` invalida tras el ACK. El overlay LOCAL (candidatura, urgencia, borrador) se sigue releyendo |
| **`feed()` NO excluye vacantes sin revisión canónica; recuento y versión SÍ** | `shadow/metrics.py` mide el nDCG del gate sobre `feed()`: ponerle la cláusula bajó dos nDCG a 0,0 en la suite. Su semántica no se toca desde un arreglo de caché. La página omite esas filas en `_vacancy_dtos`; recuento y versión las excluyen para describir lo servido. **Vía muerta** meterlo en `feed()` |
| **La versión sólo se pregunta si `needed > 100`** | Esa consulta recorre las mismas filas que el recuento (0,3-1,2 s medidos). Pedirla para servir 20 ofertas —que el corte temprano ya resuelve en UNA petición— cambiaría una petición barata por dos |
| **El total del feed se cuenta en cada primera página; no se cachea POR SEPARADO** | ~300 ms frente al riesgo de una invalidación propia. Cuando la caché del recorrido acierta, el total viaja con él y con su versión, así que no puede desincronizarse |
| **El idioma se deriva UNA vez por título y se persiste fuera de la canónica** | La canónica guarda lo que dijo la FUENTE; lo deducido vive donde se ve que es deducido (`job_title_languages`). Evita reescribir 46.000 revisiones y evita que una deducción no determinista mueva el `content_hash` y fabrique revisiones en cada cosecha |
| **`language = ''` significa «resuelto como DESCONOCIDO»** | Sin ese tercer estado, un título indecidible sería trabajo repetido para siempre |
| **La memoización de `_detect_language` se queda, pero es de segundo orden** | Una caché en proceso NO cubre la primera carga: cada arranque o expulsión la vacía. Lo que resuelve la primera carga es la persistencia |
| **PostgreSQL sigue con `shared_buffers=128 MB` y `work_mem=4 MB` (valores de fábrica)** | Sobre una base de 2.753 MB parecen bajos, pero no hay evidencia de que sean el limitante y subirlos compite por la memoria del resto del NAS. Observación medida, no defecto |

### Panel de ofertas (2026-09-23)

| Cota / decisión | Por qué |
|---|---|
| **`jobgether` no tiene descripción, en ninguna fuente** (491/1.800 del feed, 27 %) | Su endpoint de búsqueda no la trae; el legacy y el nativo escriben `""` a propósito. Tenerla exige descargar la página de cada oferta: **decisión B pendiente del propietario**, es tráfico contra el portal |
| **El resumen LLM sólo existe con texto fuente ≥ 80 caracteres; `''` es terminal** | Con menos no hay dos frases honestas; y sin el estado «resuelto como nada» un texto indecidible sería trabajo repetido para siempre. La tarjeta dice «esta fuente no publica la descripción» en vez de dejar un hueco |
| **Servir NUNCA llama a un LLM** (Portfolio y SwissJob) | Detectar idioma al servir costó 90 s por petición; traducir/resumir al servir serían ~1.500 llamadas en la primera carga. Todo lo derivado se resuelve una vez en segundo plano y se persiste |

**Defecto ABIERTO, no cota:** `arbeitnow` nativo guarda HTML crudo en la
canónica (111/111 revisiones) porque `jobhunt_core/harvest/providers/arbeitnow.py`
no limpia como hacía el legacy (`strip_html_tags`). La paridad del traspaso
comparó identidad y cabeceras, no la forma del texto. Bloque A del diagnóstico.

### Complejidad ciclomática (T16, 2026-09-28) — COTA SIN OBJETO desde el 2026-10-18

**La cota amparaba siete funciones de grado E/F de las herramientas de corte de
la Fase E** (`import_portfolio_manifest._classify_expected` F 66,
`import_portfolio_durables.migrate_applications` F 43,
`import_portfolio_verify.verify_migration` F 41,
`import_swissjob_searches.prepare_plan/apply_plan` E 35/40 e
`import_swissjob_feedback.prepare_plan/apply_plan` E 40/39): de un solo uso, ya
ejecutadas, y reescribirlas no protegía nada que corriese. **Esas herramientas
se RETIRARON en P3 de DT-145** (`1f415d3`, 2026-10-18), así que la cota se quedó
sin objeto. Cerrada el 2026-10-20 al comprobar el árbol (DT-148 F1).

**Lo que hay HOY, medido el 2026-10-20:** dos grados E en código vivo, los dos
`fetch_new` de `native_myscience` y `native_schuljobs` (32 cada uno), y 23
funciones en grado D. Son providers de cosecha, no herramientas: su complejidad
está en el bucle de barrido y la aborda DT-148 C1 al extraer el transporte. El
estándar de CC ≤ 10 para código NUEVO sigue vigente (`radon cc -s -n C`).

## §O. Decisiones de eficiencia (2026-11-26)

Tomadas por el propietario sobre `docs/PLAN_ACCION_EFICIENCIA_2026-11-26.md`, fase 4.

| Decisión o cota | Por qué |
|---|---|
| **Sólo existe `cosine-baseline:v1`** (el código de las demás se retiró el 2026-12-29, R-15) | La híbrida v4 no pasó su gate (NO-GO del 2026-09-02) y evaluaba en sombra: 27 % del tiempo de PostgreSQL |
| **Se fusiona, no se borra, un duplicado** (`merged_into`, `merge_log`, `merge_transfers`) | Borrar perdía el estado del usuario y dejaba sin destino ids que guardan los clientes |
| **Sólo se fusiona `rule:merge-exact-v1`** (mismo `text_hash` y ubicación, sin salario ni `remote` contradictorios); lo demás sigue `pending` | El coseno mide plantilla (§2.1) y ningún acta midió la precisión de fusionar por similitud. Un par `rejected` no se fusiona ni por transitividad |
| **Gana la vacante con encarnación nativa activa**, no la más antigua (se aparta de ADR-04) | La más antigua sería la copia `legacy:*`, que el archivado retira a los 120 días |
| **No hay «deshacer fusión»** | Los datos para hacerlo están en `merge_transfers` |
| **Cierre por ausencia sólo en barridos `exhaustive`** (arbeitnow, ostjob, zentraljob, stelle_admin, swissdevjobs, tes), tras 3 barridos | `complete` no vale: también lo es un barrido con `max_pages` o ventana de fechas. Las incrementales siguen en 120 días. **financejobs queda fuera (decisión del 09-12-2026):** su scope lleva `max_pages: 10` (100 ofertas) y, desde R-54, emite `exhaustive=False` fijo: no cierra por ausencia aunque el scope pierda ese tope |
| **Un portal exhaustivo que trunque en silencio** cerraría lo ausente tras 3 barridos | No hay tope de proporción: el primer cierre legítimo ya era el 83 % de arbeitnow. No es el caso de `stelle_admin`: ese portal anuncia un total y el barrido sólo es exhaustivo si recibió al menos ese número (R-05) |
| **`legacy:*` no se cierra por ausencia** | Sigue vigente la cota de §N |
| **Portfolio sólo resume lo que muestra** | La cuota de Groq da para unos 230 resúmenes al día |
| **`PermanentDeliveryError`**: un 4xx distinto de 408 y 429 muere en el primer intento | Reintentar ocho veces un rechazo permanente no lo arregla |
| **Los receptores ignoran campos desconocidos** | Permite añadir campos al contrato sin ordenar despliegues. Un campo conocido roto sigue dando 422 |
| **El núcleo no emite a un destino los tipos que no consume** (`delivery.CONSUMED_TYPES`) | Portfolio guardaba eventos que nada leía. Si empieza a consumirlos, hay que darlos de alta ahí |

## §P. Decisiones del 2026-12-09

Tomadas por el propietario al cerrar el apartado C de la lista de pendientes.

| Decisión o cota | Por qué |
|---|---|
| **El borrado GDPR en las copias de seguridad se cumple por caducidad, no por certificación**: un sujeto borrado desaparece de todas las copias como mucho a los 7 días | La copia diaria (`nas_backup_daily.sh`, cron 02:20) retiene 7 días y lo verifica cada noche (`BACKUP_OK`); certificar el borrado copia a copia exigiría reescribir archivos cerrados. `backup_erasure=not_confirmed` sigue visible en el recibo durante esa ventana, como pide `BORRADO_COORDINADO_E13.md` |
| **El teléfono se publica** en `/cv/json-resume`, `/cv/html` y `/cv/pdf` de Portfolio | Decisión del propietario: es un dato de contacto profesional que quiere visible |
| **`financejobs` no cierra por ausencia** | Su scope lleva `max_pages: 10` y emite `exhaustive=False` fijo (R-54); ver la fila de §O |

## §Q. Decisiones del 2026-12-10

| Decisión o cota | Por qué |
|---|---|
| **`ix_offrev_search_document` se conserva** aunque marque 0 scans (295 MB) | Es el prefiltro GIN de `o.search_document @@ …` en `saved_search_query.py` (texto `q` de una búsqueda guardada). Marca 0 porque ninguna búsqueda guardada lleva hoy texto. Si se borra, la primera que lo lleve recorrerá `offer_revisions` entera |

## §R. Decisiones del 2026-12-18

| Decisión o cota | Por qué |
|---|---|
| **La identidad de arbeitnow, `swiss_schools_hautlac` y `swiss_schools_iscs` depende del título** (#40, VD.15) y NO se arregla | Ninguna ofrece otro identificador. La API de arbeitnow sólo da `slug` y `url`, y los dos llevan el título dentro (`digital-communitymanagerin-lietzow-425939`). Haut-Lac e ISCS no tienen enlace por vacante: el título es lo único que las distingue, y su ancla sintética (`#<título>`) existe porque compartir la URL dejó una sola vacante viva por colegio (VD.1). Editar un título en el portal crea una oferta nueva; la vieja desaparece del portal y la cierra la fusión exacta (mismo texto y ubicación) o, en arbeitnow, el cierre por ausencia (`exhaustive`). Coste: un duplicado transitorio por edición, no una pérdida. Inventar un identificador (p. ej. el hash del texto) lo rompería con cada retoque de la descripción. |

## §S. Decisiones del 2026-12-29 (DT-151)

| Decisión o cota | Por qué |
|---|---|
| **Jobgether no se cosecha sin su permiso** | Apagada en producción el 2026-12-29 por decisión del propietario. Su buscador (`/astroapi/offer/search?…`) responde 403 con un desafío de Cloudflare y su `robots.txt` veta las URL con parámetros. La API que sí permite (`/astroapi/ai/jobs.json`) se declara para asistentes de IA que responden a búsquedas de usuarios, no para una cosecha programada. ZIS e ISB también dan 403 por Cloudflare, pero sólo a ratos, y cambiar de nombre no lo evita: R-58 de DT-151 |
| **La cosecha se presenta como Chrome 131 y no se cambia** (R-58) | Decisión del propietario: las fuentes que funcionan siguen igual y sólo cambia la que lo necesite. Firmar como `SwissJobHunter/1.0` dejó a ISP en 1 cosecha de 6 (6 de 6 como Chrome) y no evitó los 403 de ZIS e ISB. No se añaden más señas de navegador para pasar un desafío |
| **Una ganadora sin anuncio se releva, no se archiva** (R-02) | Si su portal la retira y una perdedora sigue publicada, ésta pasa a ganadora con su enlace y el estado del usuario. No es «deshacer fusión»: el grupo sigue unido. Conservar la ganadora sin más la servía con el enlace muerto. Hasta el barrido de las 05:35 puede verse así; si una cosecha bloquea parte del grupo, se deja para la noche siguiente |
| **La lista de filtros de admisión es global y no tiene rol propio** | Escribirla exige `profiles:write` y, en el BFF, vínculo de operador. Un cambio no puede retirar más del 10 % de las activas (las cinco reglas de diciembre sumaban el 3,5 %); varios cambios seguidos sí pueden sumar más. Rol y scope propios esperan al fin de la pausa de rotaciones |
| **Los filtros se declaran como lista entera** (R-25) | El cliente la relee justo antes del `PUT`; queda la carrera entre las dos si dos usuarios editan a la vez. La cerraría un `If-Match` |
| **Una oferta cuya URL ya es de otro slot de su fuente se salta en cada cosecha** (R-08) | Lo impone la UNIQUE por fuente. 320 avisos entre el 16 y el 29-12, de 5 a 13 por ventana. Se cuenta en `source_scope_state.cursor->'_url_conflicts'` y alerta por encima del 50 % del lote. Liberar el slot sin encarnación activa exige diseño propio |
| **Una noche sin dedup deja un hueco** (R-13): la ventana es de 26 h | No se ha saltado ninguna noche en los logs vigentes. Subirla a 50 h dobla el coste nocturno (~941 s/día de PostgreSQL): se probó y se revirtió |
| **`embedding.run_pending` y `matching.run_profile` se conservan** sin llamador en producción | Nueve ficheros de tests entran por ellas; quitarlas son 17 líneas a cambio de reescribirlos |
| **El guard de destinos internos de la cosecha no cubre DNS rebinding** | Comprueba antes de conectar y httpx vuelve a resolver. Cerrarlo exige un transporte propio |
| **`check_no_secrets.py` no ve una contraseña corta escrita a mano en `test_*.py`**, ni el defecto dentro de `${VAR:-valor}` | En tests sólo cuenta lo que parece generado; lo demás eran falsos positivos |
| **`sync_nas_compose.py` aborta ante un cambio legítimo de texto libre** en el compose vivo | Se escribe a mano en la copia. Es preferible a dejar pasar un valor sin reconocer |
| **El Portfolio nombra en su CSP pública el host de administración** | Inevitable mientras `/dashboard` viva en el mismo bundle; no da acceso. Se cerraría con un build aparte |
| **Las altas de usuario son de operador** (`REGISTRATION_ENABLED=False` por defecto) | Una cuenta autoservida podía agotar la cuota de Groq que comparten cuatro aplicaciones. Para un alta se enciende el ajuste y se apaga después; en local va en el `.env` |
| **La gracia del refresh recorre como máximo 10 eslabones** (R-17) | Más allá se trata como reutilización y cae la familia |
| **Una invalidación durante la lectura del feed repite la página una sola vez** (R-21) | Las páginas ya recorridas en esa respuesta pueden ser anteriores al cambio; lo repetido no se cachea |
| **Groq va sin reintentos del SDK en el BFF** (R-22) | Un 429 falla al momento y entra el respaldo, en vez de retener un hilo del pool que comparte con bcrypt |
| **Un conflicto de identidad en un recibo de borrado no se acusa** (R-23) | Los demás recibos sí se aplican; ése deja error en cada pasada y mantiene cerrada la barrera de restauración hasta que alguien lo resuelva |
| **Delimitar la oferta en el prompt reduce la inyección, no la elimina** | El usuario lee el resultado, que no dispara herramientas ni escrituras |
| **Portfolio: 40 mensajes de chat y 40 resúmenes de oferta al día** (R-33) | La clave de Groq da 100 peticiones/día por modelo y la comparten cuatro aplicaciones |
| **Portfolio: el panel de fuentes puede servir una copia de hasta 7 días** mientras se recalcula (R-32) | Va fechada. Recorrer las 20 fuentes en línea bloqueaba la primera visita del día |
| **Portfolio: la tabla colegio → fuentes del núcleo se mantiene a mano** (R-31) | Son doce colegios. Un slug renombrado en el núcleo da 409 en ese colegio y no corta los demás |
| **Portfolio: una entrega que nunca se intentó no se purga** (R-36) | Es trabajo pendiente, no un resto; sólo se borran las que ya no pueden entregarse |
| **Portfolio: FastAPI se queda por debajo de 0.118** (R-35) | Desde esa versión las dependencias con `yield` se cierran al terminar la respuesta, y el SSE retendría una conexión de base por panel abierto |
| **Portfolio: una oferta recuperada tarda hasta una hora en volver al panel de bolsas** (R-38) | El panel se sirve de una copia que se rehace cada hora. En AI Match vuelve en segundo plano y en la búsqueda, al momento |
| **Portfolio: si el núcleo aplica un descarte y la respuesta se pierde, la copia guardada sigue mostrando la oferta** hasta el siguiente refresco (R-38) | Repetir el descarte es seguro y lo corrige antes |
| **Portfolio: la búsqueda en vivo de JSearch no admite descarte** (R-38) | Son resultados del proveedor, sin vacante en el núcleo |
