---
status: accepted
date: 2026-12-01
---

# El poller sirve de una caché las lecturas de issues que no cambiaron y vuelve a juzgar en vivo a cada candidato

GH-1239. Cada ronda del poller leía `issue_state` de todo issue en cola y de sus bloqueadores,
aunque nada hubiera cambiado: es la lectura que más llamadas a GitHub cuesta en una ronda
quieta. Este ADR fija una caché de esas lecturas entre rondas, qué clave la valida, quién puede
usarla y qué diferencia con una ronda sin caché se acepta a propósito. No reemplaza a ningún
ADR. Código: `application/issue_reads.py` (`CachedIssueStates`), `domain/issue_cache.py`
(`ttl_for`, `served`, `entry_of`, `rejudge_due`, `pruned`) y `FilesystemIssueReadCache`.

## Decisión

- **La clave es el `updatedAt` del propio issue**, el de la lectura `queue_entries` de esa
  ronda. Una entrada se sirve solo si ese sello no está vacío, es igual al guardado y la entrada
  es más joven que su TTL. Nunca es evidencia sobre otro issue: que el padre cambie no vale para
  el hijo ni al revés.
- **TTL escalonado**: `ttl_for(n)` = 30 minutos menos `n % 10` minutos, de 21 a 30. Sin
  escalón, todas las entradas de un arranque vencerían en la misma ronda. El TTL acota lo único
  que el sello no cubre: `blocked_by` (la dependencia nativa) no mueve el `updatedAt` del issue
  que la declara, y `labels` sí.
- **Alcance solo del poller**: únicamente `composition.poll_wiring` pone `issue_cache`;
  `default_ports`, `offline_ports` y `evaluation_ports` lo dejan en `None`. Así `land`, `merge`
  y `resume` leen siempre en vivo.
- **Solo entradas `OPEN`**: `entry_of` no guarda un issue cerrado ni uno sin sello, y una lectura
  viva que ya no es `OPEN` borra su entrada. Un `CLOSED` nunca sale del archivo.
- **Archivo versionado**: `issue-cache/<producto>.v1.json`, junto al registro de corridas
  (`cfg.run_registry_dir.parent`). Un archivo ilegible o de otra versión es una lectura nueva,
  no un error. Cambiar `IssueCacheEntry` sube `ISSUE_CACHE_VERSION` y el nombre; las versiones
  viejas quedan huérfanas y nadie las borra.
- **Solo `_blocked` se sirve**: `run_once` arma `CachedIssueStates` y se lo da únicamente a la
  primera llamada a `_blocked` de `gather_launches` y de `gather_orphans`. `_needs_human`,
  `gather_merges`, `stack_hold`, `_stacked_parent` y la carga de documentos usan los puertos
  vivos; en particular `_needs_human` decide con las etiquetas vivas.
- **Nuevo juicio en vivo (`rejudge_due`)**: si a un candidato no retenido se le sirvió su
  propio issue o alguno de sus bloqueadores, `_blocked` se vuelve a ejecutar sobre
  `ports.tracker` y las lecturas vivas de la ronda, nunca sobre el decorador ni su memo. El
  informe vivo reemplaza al guardado en `reports`, `by_issue`, `blockers_of` y en el
  `LaunchCandidate`, así que ningún lanzamiento se decide con un `blocked_by` guardado. Un
  candidato retenido conserva el informe guardado: solo alimenta su peso y su línea de
  retención.
- **`queue_entries` se lee una vez por ronda** dentro de `run_once` cuando hay caché: esa lectura
  da los números, los sellos y la bandeja. El piso medido sin `issue_state` en el paso 0 fue 227
  (`issue_list` 4 + `issue_view` 151 + `api_graphql` 72), muy por encima de 15, así que la regla
  del issue manda fijarla. El barrido de cierres previo conserva su propia lectura.
- **Rondas sin caché**: un `dry_run` o un `starts_nothing` ni construyen el decorador ni guardan
  ni podan el archivo. Sin `issue_cache`, nada cambia.
- **Guardado**: al final de la ronda se guarda `pruned(entradas, números en cola)` y solo si
  difiere de lo cargado, así que una ronda quieta no escribe. Un `OSError` imprime
  `agentic: poll: issue cache not saved (<ExcName>)` y la ronda sigue.

## Diferencia declarada (escenario 7)

Un `blocked_by` nativo quitado de un issue retenido, con su sello igual, sigue en su entrada
hasta el TTL. Ese borde viejo pesa en el orden de lanzamiento de otros candidatos, así que
dentro de los 30 minutos el pase de lanzamientos puede dar el cupo libre a otro candidato
lanzable que el de una ronda sin caché. Cota: 30 minutos (`ttl_for` no pasa de ahí). Lo que
no cambia: lo que se lanza es un subconjunto de lo desbloqueado sin caché y ningún issue
retenido se lanza. Pasado el TTL, las dos rondas coinciden. Los otros seis escenarios
(etiqueta cambiada con otro `updatedAt`, bloqueador cerrado con el candidato igual, bloqueador
en cola que sale de ella, archivo corrupto, dependencias 404 y 500) dan las mismas `Actions`,
`BlockerReport`, `by_issue` y `launch_edges` con y sin caché; los prueba el diferencial en
`run_once`.

## Costo y límite del 404

Las cifras salen de `ttl_for` o del desglose por `GhCallKind[GhCaller]` del test contado
(`tests/core/process/application/test_poll_issue_cache.py`, fixture del issue: 200 en cola, 162
retenidos, 36 entregados con PR abierto, 1 candidato bloqueado por un issue en cola, 1 sin
bloqueo, 12 retenidos con 3 bloqueadores abiertos fuera de la cola).

- Cada lectura viva de un candidato cuesta 2 REST: del test contado, sin caché `api_rest
  [launch_blockers]` es 328 para 164 candidatos.
- Con caché, escalón del peine: hasta 2 × ⌈N/10⌉ REST en una ronda (de `ttl_for`: cada resto
  `n % 10` vence en su minuto). Arranque en frío o archivo corrupto o de otra versión: hasta
  2 × N REST en una ronda. Promedio estable: del orden de N/25 issues por minuto (de `ttl_for`:
  el TTL medio es 25,5 minutos; es un promedio, no un ritmo parejo).
- Ronda quieta, caché tibia, test contado (total de llamadas: sin caché 669, con caché 348 con
  dependencias 200; 676 y 354 con 404): `api_rest[launch_blockers]` baja de 328 a 4 (las lecturas vivas de los
  candidatos no retenidos juzgados de nuevo). La diferencia, 321 y 322, es mayor que los 162
  retenidos que el test exige como mínimo.
- Con 200 casi no cambian `api_graphql[other]` 72, `api_rest[needs_human]` 72 y `api_rest
  [other]` 36 (los PR y comentarios de los 36 entregados, siempre vivos); suben `issue_view[other]`
  de 151 a 152 (con 404: de 164 a 166) y `api_rest[blocker_verdict]` de 6 a 8 (del desglose
  contado; no es una lectura de `issue_state` servida). `issue_view[other]` son lecturas del
  cuerpo de respaldo.

**Límite del 404**: cuando la lectura de dependencias da 404, el respaldo lee el cuerpo del
issue por `Inbox` (`issue_view`), fuera de esta caché; el desglose de arriba lo cuenta. Una
dependencia nativa vacía se lee igual que `None` y tiene el mismo respaldo, así que 150 de los
151 `issue_view` de la ronda sin caché son cuerpos de respaldo.

## Fuera de alcance

La meta original del issue (menos de 20 llamadas de clase GraphQL y menos de 20 REST en la
ronda quieta) no se alcanza con una caché de `issue_state`: lo que la excede son los cuerpos de
respaldo y las lecturas de los PR entregados. La decisión del dueño la movió al issue #1312,
que cachea el respaldo del cuerpo y las lecturas de los PR entregados. La invariante «solo
`_blocked` se sirve» y el alcance de la caché se mantienen.

## Adenda (GH-1320): el cuerpo se guarda como números

- `IssueState` y `IssueCacheEntry` ganan `body_blocked_by`: los números que `rules.blockers_from_body`
  saca del cuerpo del mismo payload REST que `issue_state` ya descarga. Se guardan solo números,
  nunca el texto del cuerpo, y los cubre el sello `updatedAt` (como las etiquetas); `blocked_by`
  sigue cubierto solo por el TTL.
- Un cuerpo ausente, nulo o en blanco da `None`: el lector lee en vivo por `Inbox.task`, que lanza
  `ValueError` si el cuerpo está en blanco, y eso sigue siendo duda. `None` nunca significa «sin
  bloqueadores». Esa lectura de respaldo corre ahora bajo `launch_blockers`, no bajo `other`.
- `ISSUE_CACHE_VERSION` pasa a 2 y el archivo a `issue-cache/<producto>.v2.json`, con el nombre
  derivado de la versión en un solo lugar (`composition.py`). El `.v1.json` viejo no se borra:
  un stage0 viejo y uno nuevo nunca se pisan el archivo, tampoco en una reversa.
- Tras una rotación de stage0 o una reversa, la primera ronda es en frío: hasta 2 × N REST por
  producto (N = issues en cola).
- Ningún lanzamiento descansa en un valor guardado: `_judged` vuelve a juzgar en vivo a todo
  candidato no retenido al que se sirvió una entrada, así que un `body_blocked_by` guardado solo
  pesa en el cupo y en la línea de un issue retenido.

## Adenda (GH-1333): el CI se lee en lote, vivo, cada ronda

- La lectura de respaldo del cuerpo corre bajo el llamador `launch_blockers` (GH-1320), no bajo
  `other`.
- El informe de CI nunca se sirve de una ronda anterior. `gather_merges` arma un `CiRound`, local
  de la ronda y nunca en el arrastre del bucle, en un objeto ni en un memo, con una sola llamada
  `ci_reports` bajo `pr_ci` para las referencias de los candidatos evaluables cuya compuerta nombra checks (sin
  llamada si no hay ninguna: un producto sin `ci:` no paga lecturas de más). Una referencia que el lote no trae o que vuelve `CiUnreadable` se lee en vivo, sola,
  con `ci_report` bajo `pr_ci`. Los abandonados y los rechazados antes del CI siguen en el lote:
  ensanchan la única llamada, no la multiplican. `land`, `merge`, `resume` y `restore` no reciben
  `CiRound` y leen en vivo.
- Tras un reinicio del poller la primera ronda es en frío y paga la cuenta completa: las cachés de
  esta decisión están vacías.
- La cota de menos de 20 llamadas por ronda rige desde la segunda ronda, con la cola sin cambios y
  sin lecturas fallidas.
