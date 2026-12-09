# Comprobaciones B (puntos 10-16) — 2026-12-09, solo lectura

Medido en producción el 09-12 ~14:00 CET. `pg_stat_statements` se reinició el 26-11 06:29 UTC (13,3 días).
Sin datos personales ni secretos. Las cifras de la tabla «antes/después» mezclan las fases 1-4 (desplegadas el mismo día): no se atribuye a una tarea concreta.

## 10. Tabla antes/después

| Indicador | Antes (25-11) | Ahora (09-12) |
|---|---|---|
| Tiempo de PostgreSQL | 135.695 s en 375.042 s (36 % de un núcleo) | 36.404 s en ~1.150.000 s (**~3,2 %**) |
| Consulta híbrida | 170 llamadas, 214 s de media | **0** (no se ejecuta) |
| `enable_indexscan = off` | 85 | **0** |
| Facetas del feed | 9.905 llamadas, 2,3 s | 24 llamadas, 1,6 s (muestra pequeña: ¿cambió la firma de la consulta?) |
| Versión del feed | 29.963 llamadas, 0,44 s | 393 llamadas, 0,71 s (misma duda) |
| Ofertas sin embedding | 1.139 llamadas, 8,5 s | 393 llamadas, 7,2 s |
| Peticiones al núcleo en 24 h | 23.879 (17.128 `profile-erasures`) | 3.578 (576 `profile-erasures`) |
| Errores `portfolio_worker` 24 h | 2.456 (1.132 × 429, 193 timeouts) | 0 `Rate limit reached`, 0 `Retrying request`; sin errores reales |
| Resúmenes pendientes Portfolio | 8.010 | **0** (11.449 con valor, 452 vacíos) |
| Títulos Portfolio (`title_en`) | 15.839 vacíos | sin filas: ya los sirve el núcleo (D10) |
| Calentador del BFF | `traducidos: 200` en 282/284 pasadas | sin líneas: retirado (D10) |

**Nuevo cuello de botella (no estaba en la línea base):** `INSERT INTO title_translations … SELECT DISTINCT left(btrim(o.content->>…)` = 8.619 s en 196 llamadas (44 s de media), la consulta nº 1 hoy. Le siguen `DELETE FROM vacancies WHERE id = ANY` (369 llamadas, 19 s de media) y el `SELECT DISTINCT ON (o.text_hash)` (393 × 7,2 s).

## 11. Fusión nocturna — OK
- `merge_log`: 15.291 filas, de 26-11 23:36 a 08-12 23:38 UTC (corre cada noche).
- `dedup_candidates`: confirmed `rule:merge-exact-v1` 28.321; rejected 979 + 271 + 268 + 5; pending 218.582.

## 12. Cierre de desaparecidas — parcialmente distinto de lo esperado
- Sellos exhaustivos (3 barridos) en arbeitnow, ostjob, stelle_admin, swissdevjobs, zentraljob. **Falta financejobs** (el plan esperaba seis).
- `cerradas_desaparecidas` por noche: 50 (03-12), 824, 1.706, 843, 577, 877, 979 (09-12). **El «primer cierre grande de ~48.000» no ha ocurrido**; el ritmo es ~0,6-1,7 k/día.

## 13. `title_translations`
- 123.907 títulos; 57.689 en inglés (no se traducen); 38.150 con `title_en`; **28.068 pendientes** (no inglés, sin traducir), 25 con intentos fallidos.
- Ritmo observado: 50-75 títulos por pasada de 15 min con pasadas intermedias a 0 → ~3-4 k/día. Al ritmo actual faltan ~7-9 días, no «unos 6 días desde el 26-11».

## 14. Portfolio
- 24 h: `Rate limit reached` 0, `Retrying request` 0, `Daily match report` 0 (esperado: sin traza tras las 06:00 UTC).

## 15. JSearch
- Runs `ok` el 30-11 22:45 UTC y el 07-12 22:45 UTC (semanales). Gates 3 y 4 de DT-146 (contador de cuota y autoapagado): **sin comprobar**, el log del worker no conserva líneas de jsearch.

## 16. Cadencias 12/24 h, últimas 72 h
- 244 ok, 9 error: `jobicy` 8 (último 06-12 18:37 UTC) y `jobscout24` 1 (07-12 12:32 UTC). La tabla no guarda el motivo; no hay línea base para compararlos.

## Seguimiento (09-12, tarde)
- **financejobs nunca será exhaustivo con la configuración actual.** `native_financejobs.py` sólo declara `exhaustive` si llega a una página vacía; el scope tiene `max_pages: 10` (10 ofertas/página → tope de 100) y siempre agota el presupuesto antes (cursor: `pages: 10`). Es `complete` pero no exhaustivo, por diseño de D7. `COTAS_Y_DECISIONES.md:557` lo lista entre las fuentes con cierre por ausencia: es falso hasta que se suba `max_pages` o se cambie el criterio. No se ha tocado.
- **La cifra de ~48.000 no se reproduce**: cinco fuentes sellan y el cierre es de ~0,6-1,7 k/día (≈5,9 k en 7 noches). El plan no dice de dónde sale el 48.000; tratarlo como estimación errónea salvo prueba.
- **jobicy/jobscout24:** los 9 errores fueron una ráfaga puntual (jobicy 06-12 ~18:37 UTC, jobscout24 07-12 12:32 UTC); desde entonces todas las ejecuciones son `ok` (jobicy ~2 s). El motivo no es recuperable (logs rotados, la tabla no guarda causa). Sin acción.
