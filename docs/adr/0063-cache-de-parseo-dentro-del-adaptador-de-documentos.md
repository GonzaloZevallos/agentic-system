---
status: accepted
date: 2026-10-24
---

# Un cache de parseo dentro del adaptador de documentos, para que una ronda ociosa no reparsee la historia

GH-338. El poller ocioso quemaba un núcleo entero: cada ronda reparseaba con `yaml.safe_load`
todos los documentos de tarea, cinco veces (`gather_closes`, `gather_resumes`,
`awaiting_merge` desde `cli._round_eval_set` y desde `run_once`, `reflect_run._documents`).
Los logs no se leen por ronda, `_recent_spend` solo hace `stat` y `registry.spend` lee JSON
chicos: el costo era el parseo.

## Qué se decide

1. **Un cache de parseo dentro de `FilesystemTaskDocuments`**, en memoria del proceso. El
   puerto `TaskDocuments`, todos los llamadores y `MemoryDocuments` no cambian. Los puertos se
   construyen una vez por `agentic poll`, así que el cache dura entre rondas.
2. **La clave sale del descriptor abierto.** `load` hace `os.open`, `os.fstat(fd)` y compara
   `(st_ino, st_size, st_mtime_ns, st_ctime_ns)` con la entrada. Si coincide, devuelve una
   copia sin leer. Si no, lee desde el mismo descriptor, hace `fstat` otra vez y guarda solo
   si las dos claves coinciden. Es la regla de git para archivos "racily clean".
3. **Ventana de carrera de 2 s.** Solo se cachea un documento cuyo ctime es al menos 2 s más
   viejo que el reloj del adaptador (`clock`, ns, argumento solo por palabra; `composition`
   nunca lo pasa). Un ctime futuro, un archivo joven o un `open`/`fstat` fallido no se
   cachean: falla del lado seguro, que es el camino de siempre. La corrección depende de que
   el sistema de archivos local mueva el ctime en cada escritura; en un montaje remoto o con
   reloj roto ese supuesto puede no valer.
4. **Copia al leer.** `load` devuelve una copia que el llamador puede mutar sin cambiar lo que
   devuelve el siguiente `load`. Ver la medición: `copy.deepcopy` era todo el costo de un
   acierto, así que la copia es `_clone`, que reconstruye dicts y listas y comparte los
   escalares inmutables. Mantiene la garantía completa sin auditar a los ~50 llamadores y sin
   imponerles una regla.
5. **Presupuesto de admisión, sin desalojo.** 64 MB de bytes de archivo (`BUDGET`). Un
   documento entra solo si `admitidos + tamaño <= BUDGET`; si no cabe se lee y parsea como
   hoy y no desaloja a otro. No hay LRU: todos los escaneos recorren el mismo orden, y un LRU
   menor que N tendría 0 % de aciertos.
6. **Un `threading.Lock`** protege el dict y el contador de bytes, nada más: ningún `open`,
   `read` ni `fstat` corre con el lock tomado. La poda toma una foto de las claves bajo el
   lock, decide fuera de él y borra bajo el lock saltando las entradas cuya clave cambió.
7. **Poda.** `ids()` suelta las entradas de los ids que ya no lista; `load` de un archivo que
   no existe suelta la suya. `save`, `record_closure` y `write_into` no tocan el cache: el
   siguiente `fstat` decide, porque toda escritura mueve el ctime.
8. **Los errores no cambian.** Un archivo ausente da `None`; un `ValueError` de `parse` nunca
   se cachea y se vuelve a lanzar en cada `load`.

## Medición

Copia de `.agentic/tasks` de este repo: 138 documentos, 16 364 947 bytes. Una ronda ociosa de
`poll.run_once` (`gh` y git de los fakes), CPU de `time.process_time`, reloj del adaptador
adelantado una hora:

| | ronda 1 | ronda 2 |
|---|---|---|
| antes (`BUDGET = 0`: nada se admite, el camino de hoy) | 38,2 s | 41,1 s |
| después | 10,4 s | **0,12 s** |

- Antes, bajo `cProfile`: 552 `load` (4 pasadas de 138), 97,6 % del tiempo en `parse`, y casi
  todo en `yaml.safe_load`.
- Con `copy.deepcopy` como copia, la ronda 2 bajaba a ~0,55 s y `deepcopy` era el 97 % del
  perfil (835 052 llamadas): por eso `_clone`. Con `_clone`, bajo `cProfile` (que infla): 0,70 s
  en total, `_clone` 65 %, `ids()` 8 %, cada escaneo ~0,17 s.
- Memoria (`tracemalloc`) con todo el corpus cacheado: 36,5 MB residentes para 16,4 MB de
  archivo, **2,23 bytes por byte de archivo**: ~21,0 MB son strings de secciones y ~15,5 MB
  objetos del frontmatter. 64 MB de archivo implican ~143 MB de RAM, bajo el límite de 400 MB:
  `BUDGET` queda en 64 MB y el corpus entero cabe (100 % servido desde el cache).

La ronda 1 sigue pagando un parseo por documento (10 s); ocurre una vez por proceso.

## Forma del costo

Por ronda, el parseo pasa de O(N) por escaneo a O(documentos cambiados en los últimos 2 s más
los no admitidos). `stat` y la copia siguen siendo lineales en N: el punto 3 del issue (costo
plano al crecer la historia) se cumple para el parseo y no para el `stat` ni la copia. Memoria:
O(min(bytes del corpus, presupuesto) × 2,23), retenida durante la vida del poller.

## Lo que queda fuera del adaptador

En la ronda 2 del perfil (0,70 s inflado por el perfilador), cada ítem es un seguimiento con
alcance `outside`: `reflect_run.gather` (`gh pr list` y dos `git show`: no se midió, los
fakes no lo ejercitan), `decision_count` (0,002 s), `_closed_escalations` (≈0 s) y `lock.read` en
`gather_retakes` (≈0 s). Ninguno es hoy significativo frente a la copia y el `stat`; el
siguiente costo real sería memoizar `ids()` (8 %) o dar a los escaneos un resumen en vez del
documento completo.

## Consecuencias

- El guardián de regresión cuenta llamadas a `document.parse` (nunca segundos):
  `tests/core/process/application/test_poll_idle_parses.py`, para N = 50, 150 y 200 y por
  escaneo.
- Solo los tests que envejecen sus archivos con el reloj inyectado toman el camino de acierto;
  el resto de la suite escribe archivos frescos y sigue probando el camino de hoy.

## Addendum (GH-1498): un resumen por documento para `LiveTasks`

El cache de parseo no alcanza cuando el corpus supera `BUDGET`: lo que no entra se reparsea en
cada pasada, y una ronda recorre el corpus varias veces. El puerto `LiveTasks` (`ports.py`)
responde tres preguntas sin cargar cada documento: cuáles están vivos, cuáles tienen una clave y
qué asignación tienen. Lo implementa `FilesystemTaskDocuments.snapshot`, al lado del cache de
parseo: `load` e `ids` no cambian y todavía nadie en producción lee el puerto.

- **Resumen.** `document.summarize` recorre el frontmatter línea por línea, con el mismo cerco
  `_FRONTMATTER` que `document.parse`; solo el bloque `assignment` pasa por `yaml.safe_load`, y
  si no alcanza se usa `document.parse`. El adaptador lo memoiza con la misma tupla de `fstat`
  y la misma ventana de carrera que `load`, fuera de `BUDGET`, y lo poda junto con los ids.
- **Vivo por defecto.** Un documento se informa cerrado solo con exactamente una línea
  `closed_at` en la columna 0, sin continuación y con una fecha y hora. Cualquier otra forma es
  viva. Una línea de columna 0 que el recorrido no reconoce, o un salto de línea que solo YAML
  lee (`\x85`, U+2028, U+2029), deja el documento vivo y presente en `ids_with` de toda clave.
  Uno que no se puede resumir, además, hace que `assignments` levante
  su error (`snapshot` no levanta); no se memoiza, así que se vuelve a abrir en cada snapshot.
  Equivocarse cuesta una lectura de más, nunca una tarea perdida.
- **Costo.** Un `os.stat` por documento por snapshot (lineal en N); un documento sin cambios no
  se vuelve a abrir. El arranque en frío es una lectura por documento; solo pasan por YAML los
  bloques `assignment`, y un documento opaco o con un bloque que no alcanza se parsea
  entero (el corpus medido no tiene asignaciones).
- **Fuera de la garantía.** El recorrido no valida YAML: texto a mano en la columna 0 dentro de
  un escalar entre comillas de varias líneas se lee como una clave. Un YAML roto fuera del bloque
  `assignment` hoy levanta en `_arm_counts` (`poll.py`) y no levanta en `assignments`.
  `security_surfaces: null` se cuenta como vacío aunque `from_frontmatter` lo convierte en la
  lista completa de áreas.

### Medición

`uv run python -m tests.live_tasks_corpus` (`tests/live_tasks_corpus.py`): 30 documentos vivos y
390 cerrados de ~174 KB, 73 099 452 bytes. Antes del cambio, una ronda ociosa bajo `cProfile`:
129,20 s la primera (595 parseos) y 45,59 s la estable (210 parseos), casi todo en
`yaml.safe_load`. Después, el mismo corpus, sin perfilador (`--compare`):

| | en frío | estable |
|---|---|---|
| recorrida `ids()` + `load` | 25,07 s (420 parseos) | 2,17 s (35 parseos) |
| `snapshot()` | 0,68 s (0 parseos) | 0,013 s (0 aperturas) |

Los tiempos de las dos mediciones no son comparables entre sí (la primera va perfilada y es una
ronda entera). Los números de ronda con el puerto en uso llegan en la parte 2.

## Addendum (GH-1499): la ronda lee un snapshot

`poll._round` toma un solo `ports.live.snapshot()` al empezar, antes de `gather_closes`, y lo pasa
como `snapshot: LiveSnapshot | None = None`, el patrón de `reads: RoundReads | None`. El snapshot
solo elige candidatos: cada gatherer que carga un documento le aplica las mismas condiciones de
antes. `poll._arm_counts` no carga ninguno: lee las asignaciones del snapshot.

- **`live_ids()`** (`poll._walked`): `gather_closes`, `awaiting_merge`, `_landing_candidates`,
  `gather_resumes`, `hold_format_failures` y `rate_limit_escalations`.
- **`ids_with("format_hold")`**: `format_release.release_fixed_holds`, cerrados incluidos; sigue sin
  mirar `closed_at`.
- **`assignments(declaration.id)`**: `poll._arm_counts`; un documento de la cola ya cargado gana.
- **`snapshot=None`**: cada gatherer recorre `ports.documents.ids()` como antes; es lo que pasa
  fuera de la ronda, en `landing.py` (`evaluate_landing_order`) y en
  `measurement/application/eval_commands.py` (`gather_resumes`). `gather_retakes` y
  `landing_lane._task_of_issue` no cambian. `cli._round_eval_set` toma su propio snapshot, porque
  llama a `awaiting_merge` fuera de `run_once`.
- **Dry run.** `dry_run.READS` clasifica `LiveTasks.snapshot` como lectura; sin eso
  `read_only_ports` rechaza la primera ronda en seco.
- **Cuándo se toma.** Un documento que otro proceso crea, reabre o retiene después se ve en la ronda
  siguiente. Uno que se cierra después es inocuo: el gatherer lo recarga y vuelve a mirar.
- **Lo que reabre la propia ronda.** `release_fixed_holds` guarda sin `closed_at` después del
  snapshot; anota los ids liberados en `released` y `poll._reopened` los marca vivos, sin tomar otro
  snapshot, así que se retoman en la misma ronda.

### Lo que cambia y lo que sigue lineal

- Un documento con `closed_at` legible y YAML roto lo saltean los seis gatherers de `live_ids()`;
  con `snapshot=None` levantan como antes. Una ronda que no está retenida ni en seco todavía puede
  levantar `YAMLError` en `poll.reflect_lines`, después de sus efectos (`ValueError`, `KeyError` y
  `TypeError` ya se atrapan ahí: en esos casos solo no se lanza reflect). `scratch_sweep`,
  `close_issues` y `ci_ref_sweep` pueden levantar antes, así que no siempre falla al final.
- `reflect_run.pending` todavía carga todos los documentos: una ronda normal sigue siendo lineal en
  la historia. `footprint_round._in_flight` también carga documentos cerrados en algunas rondas (las
  que calculan footprints, si el issue sigue abierto o no se pudo leer la lista de abiertos).

### Medición con el puerto en uso

`uv run python -m tests.live_tasks_corpus`, mismo corpus que GH-1498, rondas ociosas bajo
`cProfile`; "antes" es la misma corrida sin cablear `live`:

| ronda ociosa | antes | con el snapshot |
|---|---|---|
| primera | 182,45 s (2520 aperturas, 595 parseos) | 81,91 s (990 aperturas, 420 parseos) |
| estable | 59,30 s (2520 aperturas, 210 parseos) | 10,03 s (570 aperturas, 35 parseos) |

De los 10,03 s estables, 9,85 s son `reflect_run.pending`. Son números de una máquina y no una
aserción: el guardián cuenta aperturas y parseos (`tests/core/process/application/test_poll_live.py`).

## Addendum (GH-1650): un error en `pending` ya no calla a reflect

Donde arriba dice que ante `ValueError`, `KeyError` y `TypeError` «solo no se lanza reflect»:
`poll.reflect_lines` ahora lanza `reflect --all` y dice que no pudo leer las pendientes
(adenda de ADR-0043). Un `yaml.YAMLError` suelto sigue escapando de `reflect_lines`.
