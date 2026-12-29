# Contenedores

Vista de contenedores (C4, nivel 2): los procesos y directorios en que se reparte el
sistema cuando corre. Contexto en [contexto](contexto.md); sus partes internas en
[componentes](componentes.md).

```mermaid
C4Container
    title agentic-system: containers
    Person(owner, "Owner", "Writes issues and answers escalations")
    System_Boundary(machine, "Owner machine") {
        Container(cli, "agentic CLI", "Python, argparse", "run, resume, land, merge, close, poll, eval")
        Container(poller, "Poller unit", "systemd --user", "One per product, runs poll.run_once every round")
        Container(stage0, "stage0 clone", "git clone", "The pinned copy of the system that executes every run")
        Container(product, "Product repository", "git", "Code, .agentic/stack.yaml, worktrees and checkpoints")
        ContainerDb(state, "Run state", "SQLite and JSON files", "Checkpoint per task, run lock, registry, check ledger")
    }
    System_Ext(github, "GitHub", "Issues, PRs, CI")
    System_Ext(claude, "Claude Agent SDK", "Role sessions")
    System_Ext(langfuse, "Langfuse (local)", "Traces and scores")
    Rel(owner, cli, "Runs by hand")
    Rel(poller, cli, "Spawns detached run, resume, land, merge, close")
    Rel(stage0, cli, "Provides the code that runs")
    Rel(cli, product, "Edits in worktrees, reads the stack")
    Rel(cli, state, "Reads and writes")
    Rel(cli, github, "gh")
    Rel(cli, claude, "One session per role")
    Rel(cli, langfuse, "OTLP")
```

## La CLI `agentic`

Es el adaptador de entrada: `agentic/cli.py:main` arma el árbol de comandos con
`agentic/cli.py:build_parser`, carga el `.env`, compone los puertos reales con
`agentic/composition.py:default_ports` y despacha al verbo. Los verbos (`run`, `resume`,
`close`, `merge`, `land`, `eval`, `stack`, `scores`, `dashboards`, `poll`, `reflect`,
`perf`) están descritos, uno por uno, en la [referencia de la CLI](../reference/cli.md).
`run` y `resume` compilan el grafo de roles con el checkpointer SQLite
(`agentic/composition.py:checkpointer`) y lo invocan; el grafo es
`agentic/composition.py:graph` y su diagrama está en el
[grafo de roles](generated/role-graph.md).

Antes de invocar el grafo, cada verbo que corre una tarea toma el lock de la tarea en
`.agentic/runs/` (`agentic/core/process/adapters/filesystem/lock.py:FilesystemRunLock`) y se
anota en el registro de corridas
(`agentic/core/process/adapters/filesystem/run_registry.py:FilesystemRunRegistry`). El mismo
registro guarda `flakes/<producto>.lock`, el lock por producto que el archivado de issues de flake
toma, con espera acotada, solo cuando una clave pasó el umbral
(`FilesystemRunRegistry.flake_lock`, ADR-0085); con `--detach` la CLI se vuelve a ejecutar en una sesión propia
(`agentic/cli.py:_spawn_detached`) y el padre sale.

## Las unidades del poller

Hay un poller por producto, como servicio de usuario de systemd. Se instala con
`scripts/install-poller.sh`, que renderiza la plantilla
`scripts/systemd/agentic-poll.service.in`; la unidad corre `agentic poll --product-dir <dir>`
desde el stage0 (`Restart=on-failure`, `KillMode=process`). Una corrida ubicada vive en un scope
de `agentic.slice`, fuera de la unidad del poller
(`agentic/core/process/adapters/shell/cpu_placement.py:SystemdCpuPlacement`, ADR-0128);
`KillMode=process` cubre a las que no se pudieron ubicar, para que reiniciar el poller no las
mate. El bucle es `agentic/cli.py:_poll`: una ronda de
`agentic/core/process/application/poll.py:run_once` cada cierto intervalo, bajo un lock por
producto. Cada ronda lee `upstream()` una sola vez (un fetch) y, antes de `run_once`, compara
el checkout del producto con esa punta, solo leyendo (`Workspace.fast_forward_view`,
`rules.fast_forward_blocked`): si no puede avanzar con fast-forward (`diverged` o
`would_overwrite`) avisa con una línea, una sola por cambio de estado, porque el stack que se
lee de ese checkout queda viejo. Una ronda reúne lo que hay que hacer (lanzar tareas nuevas, reanudar las
pausadas, aterrizar y mergear pull requests, cerrar) y lo decide en
`agentic/core/process/domain/rules.py:poll_plan`. El poller no corre ningún rol: lanza
procesos hijos con `agentic/cli.py:SpawnLauncher`, y cada hijo es una invocación de la CLI.

**El corte.** Con SIGTERM, SIGHUP o SIGINT, el handler de `_signal_guarded` (`agentic/cli.py`) llama
primero a `_StopRequest.ask`, que solo pone un booleano, sin locks. Lo leen entre fases `_poll` y
`_reexec` (`agentic/cli.py`) y `run_once`, `_round` y `execute`
(`agentic/core/process/application/poll.py`). La acción en curso termina y no empieza ningún hijo
nuevo, `reflect` incluido. Límites: no promete salir antes de los 90 s de `systemd`. Una sola acción con
GitHub colgado o esperando su turno de escritura (`FilesystemWriteGate.take`), o un heal que ya está
corriendo, puede pasarlos.

`agentic poll --product-dir <dir> --dry-run --once` es la ronda de prueba (GH-622): lee todo y
no escribe nada. `--once` solo se acepta junto con `--dry-run`, y `--dry-run` se rechaza con
`--detach` (salida 2). En ese modo `_poll` no toma el lock por producto, no crea un
`SpawnLauncher`, no pide el archivo de log (`_log_file_for`) ni duerme: llama a
`agentic/cli.py:_dry_round`, que envuelve los puertos, el registro y el lock con
`agentic/core/process/application/dry_run.py:read_only_ports`. Cada puerto queda detrás de un
`ReadOnly`: una lectura de la tabla `READS` delega, una escritura clasificada solo se anota
(`DryRunLog.writes`, la línea `would <puerto>.<método>`) y devuelve un valor neutro, y un
nombre sin clasificar se anota en `DryRunLog.refused` y levanta `DryRunRefused`. La única
excepción declarada es `Workspace.upstream()` (el fetch), que es una lectura.
`run_once(dry_run=True)` no ejecuta los siete barridos (`close_issues.sweep`,
`split_sweep.sweep`, `scratch_sweep.sweep`, `ci_ref_sweep.sweep`, `poll.flag_stranded` en
`agentic/core/process/application/poll.py`, que avisa una tarea `tracker_only` varada tras una
reanudación de estimación (GH-798), `board_sync.mirror` y
`worktree_sweep.sweep`: una línea `dry-run: skipped <barrido>` cada uno), ni `execute`, ni `reflect_lines`; en lugar de lanzar
imprime `would <tipo> issue <N>` por cada acción del plan. Por eso un bloqueador que el barrido
de cierre cerraría en esa ronda sigue abierto y su dependiente no se lanza (GH-348). La salida
es el aviso inicial, las líneas de la ronda, las notas `would ...` y una línea
`dry-run: unclassified <Puerto>.<nombre>` por cada rechazo. Termina con 0; con 1 si hubo algún
rechazo o si el tracker falló (`TrackerCallFailed`, `round ended early`).

Cada ronda de `agentic/cli.py:_poll` que corre (una ronda saltada por el límite de GitHub, más abajo, no
imprime la línea ni corre el paso) termina, en un `finally` (también tras `TrackerCallFailed` o
cualquier otra excepción) y antes del sleep, con la línea `agentic: poll: graphql budget: ...` (GH-939).
La arma `agentic/core/process/application/budget_round.py:budget_round`: drena el registro de
llamadas `gh`, lee `gh api rate_limit` con `agentic/composition.py:budget_read` (acotada a
`BUDGET_READ_TIMEOUT_S` = 5 s y nunca contada en ningún `GhCallLog` real) y calcula los puntos de
la ronda con `agentic/core/process/domain/github_budget.py:round_points`. Solo corre si `main` pasa `budget_read` y
`gh_calls`; sin alguno de los dos, `_poll` no imprime ni drena nada. La lectura es síncrona y puede
frenar el lazo hasta unos 5 s, igual que las demás llamadas `gh` de la ronda.

Límite de GraphQL de GitHub (GH-1214): `gh issue list` imprime `GraphQL: API rate limit already
exceeded`, y `agentic/core/process/adapters/github/run.py:_retryable_kind` lo clasifica como
`rate_limited` junto al mensaje REST, con la tupla `GH_RATE_LIMIT_MARKERS` (minúsculas). La política
de reintento espera el reset y, pasado su tope, levanta `TrackerRateLimited(resets_at=...)`.

Espera por límite de GitHub (GH-988): una ronda de `_poll` es limitada si termina en esa excepción o
si `RateLimitWatch.take()` dice, después de ella, que una llamada tragada tocó el límite. El lazo
fija entonces su local `wait` con `agentic/core/process/domain/rate_limit_wait.py:advance`: el fin
sale de un recurso `core` o `graphql` de `gh api rate_limit` en cero, si no del `resets_at`
declarado (ambos más `rate_limit.reset_offset`), si no del retroceso `min(60 * 2**consecutive, 900)`;
tope 3600 s. Mientras `waiting(wait, ahora)`, cada vuelta solo corre `_reexec` y escribe los latidos
`start` y `end`, y duerme `interval_s`: no llama a `gh`, ni a `upstream()`, ni a `run_once`, ni al
paso del presupuesto, y el lazo imprime una sola línea al empezar la espera. La espera viaja en
`AGENTIC_RATE_WAIT` a través de un re-exec de stage0 (`encode`/`decode`; `_poll` la saca de
`os.environ` antes de cualquier spawn). El local vive solo en memoria (fila en
`tests/test_poll_inventory.py`): perderlo cuesta una ronda limitada.

Al final de cada ronda, `poll.run_once` corre el barrido de worktrees (GH-824): borra los
checkouts bajo `.agentic/worktrees` de las tareas cuyo documento dice `split` o cuyo issue está
CLOSED, nunca las ramas. Lo decide
`agentic/core/process/domain/worktree_sweep.py:eligibility`; una tarea `split` se toma por
`TaskDocuments.status`, sin ninguna llamada a `gh`, y ese estado se vuelve a leer con el lock de
la tarea tomado (`agentic/core/process/application/worktree_sweep.py:_task`). Deja
la tarea entera si alguno de sus checkouts tiene cambios sin commitear o archivos sin seguimiento
no ignorados, si su estado no se puede leer o si su HEAD no está en ninguna ref (de esta última
regla están exentos `merge-GH-N` y `slice-GH-N`). Qué retiene un checkout lo decide
`agentic/core/process/domain/worktree_sweep.py:checkout_fate`. La lista tomada bajo el lock de la
tarea la juzga `agentic/core/process/application/worktree_sweep.py:_judge`, y
`agentic/core/process/application/worktree_sweep.py:_record` escribe una línea en stderr por cada
checkout que quitó. Corre
después de `execute` y antes de `board_sync.mirror`, fuera de `registry.exclusive()`, y solo si la
ronda no está retenida, no es dry run y hay un `worktree_sweep.SweepCarry`: el lazo de
`cli._poll` crea uno como local y lo pasa en cada ronda, y `_dry_round` no pasa ninguno. El carry
guarda la memoria del barrido y `held_said`; reiniciar el poller los pierde. La función
`agentic/core/process/application/worktree_sweep.py:busy_tasks` arma el conjunto de tareas que el
barrido deja para la ronda siguiente: las corridas vivas de este producto (`registry.live()`
fresco) y la tarea de toda acción de la ronda, cierres incluidos. Una ronda retenida con carry
dice una sola vez por proceso
`agentic: poll: worktrees: not swept while held`.

Justo después del barrido y antes de `board_sync.mirror` (GH-1296), también fuera de
`registry.exclusive()` y nunca en dry run, `poll.run_once` sirve la curación de los objetos de git
del checkout del producto, solo si recibe un `poll.HealCarry`: el lazo de `cli._poll` crea uno como
local por proceso y lo pasa en cada ronda como `heal_carry`, y `_dry_round` no pasa ninguno;
reiniciar el poller lo pierde (fila en `tests/test_poll_inventory.py`). El carry nace con `due`
verdadero, así que la primera ronda del proceso llama a `Workspace.heal_objects()`; después `due`
solo vuelve a subir en `HealCarry.observe` cuando la ronda pasa de no fallar a fallar, de modo que
un episodio de fallo cuesta una curación. Que la ronda falló lo decide `poll.round_failed` con tres
hechos estructurados, nunca con el texto de una nota: el `fetch_failed` del `Upstream` que la
ronda leyó (el local `read_upstream` de `run_once` lo recuerda; no usa `cache_info`),
`ParentMemo.origin_failed` del juicio del padre apilado y `StackMemo.fetch_failed`, que
`poll._adr_collision` levanta solo cuando `fetch_commit` lanza `GitError` (un `False` no cuenta).
`poll._heal_checkout` nunca escala: ante `CheckoutCorrupt`, o un resultado `unreachable` o
`no_space`, imprime por stderr una sola vez por proceso y causa
`agentic: poll: checkout objects unhealed (<causa>)`, con una palabra cerrada de `HealNote` (o el
nombre del resultado) y nunca una ruta ni la cola de fsck. La escalada de setup es de los checkouts
y del aterrizaje, no del poller.

La admisión por huella (GH-1291, ADR-0115) corre dentro de la misma ronda, en dos tiempos. Antes
de `registry.exclusive()`, `poll.run_once` llama a `footprint_round.read_round` (vía
`poll._read_footprints`): las lecturas de git (`changed_paths`) y de documentos van todas antes
del candado, solo en una ronda que puede lanzar y solo si algún candidato puede tener huella
(`poll._footprint_matters`); un fallo deja `admission_off` con la causa `stack_unreadable` y la
ronda sigue. Dentro del candado, y antes de `rules.poll_plan`, `footprint_round.assemble` arma el
`Admission` sin ningún llamado a git ni a gh: la clase de cada tarea en vuelo la decide solo
`footprint_round.holder_of` con los `HolderFacts` que arma `poll._holder_facts`. El
`footprint_round.FootprintCarry` es un local por proceso de `cli._poll`, pasado en cada ronda como
`footprint_carry`; `_dry_round` no pasa ninguno y reiniciar el poller lo pierde (la ronda siguiente
relee los diffs). Las líneas nuevas son tres y cerradas, con palabras de `FootprintCause` o de
`footprint_overlap`, nunca el texto de una excepción: `launch #N waiting (footprint_overlap #M)`,
`footprints unknown (<causas>)` y `footprints off (stack_unreadable|admission_refused)`. Con
`footprint_admission: false` la ronda no lee ni imprime nada y el plan es el de siempre.

## El clon stage0

El sistema que ejecuta una corrida no es el que la corrida edita (ADR-0017). Por eso
`scripts/stage0.sh <ref>` clona el repo y lo fija a un sha, normalmente en
`~/.agentic-stage0`, y `agentic/shared/stage0.py:CHECKOUT` dice dónde está el checkout desde el
que se importó el paquete. Actualizarlo es un acto explícito. El preflight se niega a
correr un producto que sea el propio checkout
(`agentic/core/process/application/preflight.py:refuse_its_own_checkout`).

## Los repos de producto y sus worktrees

Un producto es un repo aparte con su `.agentic/stack.yaml`. El sistema le escribe en
tres lugares:

- el documento de la tarea, bajo `.agentic/tasks/`
  (`agentic/core/process/adapters/filesystem/documents.py:FilesystemTaskDocuments`), y a su
  lado el `.lock` con el que se escribe un cierre sin pisar otro
  (`agentic/core/process/adapters/filesystem/documents.py:FilesystemTaskDocuments.record_closure`);
- los worktrees de git, en `.agentic/worktrees/`: uno por tarea y uno por subtarea, sobre
  ramas `agentic/<tarea>` (`agentic/core/process/adapters/git/workspace.py:WORKTREES`,
  `agentic/core/process/adapters/git/workspace.py:GitWorkspace`);
- el checkpoint de la tarea, un archivo SQLite que espera la reanudación
  (`agentic/composition.py:checkpointer`, ADR-0003).

`agentic/core/process/adapters/git/workspace.py:GitWorkspace.exclude_system_files` deja todo
eso fuera de lo que git versiona. Los scratch de los chequeos viven fuera del repo
(`agentic/core/process/adapters/filesystem/scratch.py:FilesystemScratch`, ADR-0072).
