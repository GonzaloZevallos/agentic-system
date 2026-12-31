# Componentes

Los tres módulos de `agentic/core/`, el código compartido y la raíz que los une. Cada módulo
es hexagonal por dentro (ADR-0007): dominio, aplicación y adaptadores; y la dirección entre
módulos es fija (ADR-0010). Un test sobre los imports vigila las dos reglas
(`tests/test_architecture.py`). El mapa de contextos con su glosario está en
[CONTEXT-MAP.md](../../CONTEXT-MAP.md).

```mermaid
flowchart LR
    root["composition.py + cli.py (root)"]
    process["core/process (central domain)"]
    knowledge["core/knowledge"]
    measurement["core/measurement"]
    shared["shared"]
    root --> process
    root --> knowledge
    root --> measurement
    root --> shared
    knowledge -->|implements ProductKnowledge, FlagVocabulary, ProductStack| process
    measurement -->|implements Telemetry| process
    process --> shared
    knowledge --> shared
    measurement --> shared
```

`core/process` no importa a los otros dos: declara en sus puertos lo que necesita del
conocimiento y del tracing, y ellos lo implementan. Solo
`agentic/composition.py:default_ports` los conoce a todos y los cablea.

## `shared`

Configuración y entorno, sin importar nada del proyecto:
`agentic/shared/configuration.py:Configuration` (qué se lee de `AGENTIC_*` y de cada
producto), `agentic/shared/environment.py:own_configuration_unset` (el entorno que se le pasa
a lo que se spawnea, sin la configuración propia) y `agentic/shared/stage0.py:CHECKOUT`
(dónde está el checkout que ejecuta).

## `core/process`

Es el dominio central: los roles, la tarea y su documento, el camino y sus reglas. El
vocabulario está en `agentic/core/process/CONTEXT.md`.

- `domain/`: funciones puras sobre `TaskState`, sin clase agregado (ADR-0009). Las reglas de
  ruteo, de tope y de reanudación viven en `agentic/core/process/domain/rules.py`, y la tabla
  del aterrizaje en `agentic/core/process/domain/landing.py:landing_step`. La declaración de
  experimento del producto y la asignación de brazo a cada tarea son puras y viven en
  `agentic/core/process/domain/experiment.py`; el brazo asignado llega a la `Configuration` de
  cada nodo por `configuration_from` (`agentic/core/process/adapters/langgraph/graph.py`), que
  lee la asignación del estado (ADR-0081). Qué pantallas debe un diff según `design.visual` lo
  decide `agentic/core/process/domain/visual.py:due`, puro: recibe los cambios, las declaraciones
  de la base y de la cabeza y los archivos de la base, y compara globs con
  `agentic/core/process/domain/master_gain.py:matches` (ADR-0124). Todavía no lo llama nadie.
  Cuando el CI rojo de `full_checks` reabre a un Developer,
  `agentic/core/process/domain/ci_rerun.py` decide desde los logs ya leídos cuáles de los tests
  que fallaron se pueden correr acá con las formas de `rerun_checks` (`due`, `reads_logs`,
  `build_plan`), juzga la fila de cada comando (`judge`), arma el registro final (`verdict`) y
  sus líneas (`section_lines`); no corre nada ni lee puertos. Lo usa
  `agentic/core/process/application/ci_rerun.py`: `excerpt_and_plan` arma el plan con los
  mismos logs que el extracto del Developer, leídos una sola vez por
  `agentic/core/process/application/ci_excerpt.py:developer_excerpt_and_logs`, y `run_ids`
  corre un comando por chequeo, solo con esos ids. La puerta de entrega
  (`agentic/core/process/application/presubmit.py:CheckoutPresubmit`) los corre bajo su cupo,
  después de los chequeos declarados, también si salieron rojos, y no los corre si el testigo
  del checkout no coincidió; `run_check` no los corre. Después de la entrega, `recorded` anota
  los conteos en la corrida del Developer y saca de ese mismo registro las líneas que abren su
  sección. Nada de esto bloquea una entrega. Las palabras cerradas y la forma del registro,
  solo de conteos, están en `agentic/core/process/domain/ci_rerun_record.py`, que no importa
  ni `task` ni `rules` para que `RoleRun.ci_rerun` lo tipe sin ciclo.
- `application/`: un caso de uso por nodo (`classify`, `define`, `plan`, `develop`, `review`,
  `integrate`, `deliver`, `escalate`...), más `poll`, `landing`, `merge` y `resume`. Reciben
  `Configuration` y `Ports`. La ronda del lote de aterrizaje (ADR-0121) es
  `agentic/core/process/application/landing_batch_round.py`, en tres pasos (`read`, `decide`,
  `launch`), con la lectura del veredicto en `agentic/core/process/application/landing_batch_verdict.py`;
  recibe `BatchGit` y `RunLock` como argumentos y lo llama el poller (`agentic/core/process/application/poll_batch.py:BatchStep`)
  ([Lote de aterrizaje](flujos/lote-de-aterrizaje.md)).
- `adapters/`: implementan los puertos. `langgraph/` arma el grafo
  (`agentic/core/process/adapters/langgraph/graph.py:build_graph`); `claude_sdk/`, `git/`,
  `github/`, `shell/` y `filesystem/` hablan con el mundo.

Los puertos están en `agentic/core/process/application/ports.py`, agrupados en el
dataclass `Ports` (`agentic/core/process/application/ports.py:Ports`):

| Puerto | Qué pide | Adaptador real |
|---|---|---|
| `RoleRunner` | correr un rol y devolver su resultado | `agentic/core/process/adapters/claude_sdk/runner.py:ClaudeSdkRunner` |
| `TaskDocuments` | leer y escribir el documento de la tarea | `agentic/core/process/adapters/filesystem/documents.py:FilesystemTaskDocuments` |
| `LiveTasks` | ver qué tareas siguen vivas, sus claves y asignaciones sin cargar cada documento | `agentic/core/process/adapters/filesystem/documents.py:FilesystemTaskDocuments` |
| `Prompts` | el prompt de cada rol, con overlay del producto, y el bloque de spec constante por nombre (`spec_block`, `spec_block_names`; GH-718, ADR-0096): una instantánea tomada al construir el adaptador, que lee `.agentic/prompts/spec/<nombre>.md` del producto (gana) o `prompts/spec/<nombre>.md` del sistema, y nunca otro directorio, porque el nombre debe pasar `block_name_ok` | `agentic/core/process/adapters/filesystem/prompts.py:FilesystemPrompts` |
| `Workspace` | ramas, worktrees, commits y upstream | `agentic/core/process/adapters/git/workspace.py:GitWorkspace` |
| `Tracker` | pull requests, comentarios, etiquetas (con `note`, `drop_label` y `put_label` como escrituras de mejor esfuerzo que devuelven el fallo), reescritura del cuerpo de un issue (`update_issue_body`, GH-619: re-apunta las líneas `Blocked by:` de los dependientes de una partida), lectura del CI y despacho del workflow de la rama base (`dispatch_ci`, `dispatched_ci`, GH-462) | `agentic/core/process/adapters/github/tracker.py:GhTracker` |
| `CiLogs` (opcional, `None` sin adaptador) | los logs de los jobs rojos de la cabeza de un pull request y, para la cabeza que se juzga (`flake_block`, GH-464), las líneas `agentic-flakes:` de los últimos 4 MiB del log de los jobs que nombra el `ci:` del stack y, para un job colgado (`cancelled` o `running`) que el registro de `full_checks` nombra (GH-1420), el final del log entero (`job_log_tail`: los últimos `CI_LOG_JOB_BYTES`, desde la primera línea completa), que `agentic/core/process/application/ci_excerpt.py:_hung_lines` usa para sumar una línea `<CiLog>` por job colgado al extracto del Developer reabierto; `Ports.master_ci_logs` (GH-1344) es un segundo `GhCiLogs` solo del poller (`agentic/composition.py:poll_wiring`, `ci_report=tracker.watched_branch_ci`, lectura con tope de 10 s) que lee el paso de salud del master para la cobertura de flakes | `agentic/core/process/adapters/github/ci_logs.py:GhCiLogs` |
| `ExperimentFile` (opcional, `None` sin adaptador) | la declaración de experimento del producto, el archivo experiment.yaml de .agentic | `agentic/core/process/adapters/filesystem/experiment_file.py:FilesystemExperimentFile` |
| `SpecReader` (opcional, cableado en `agentic/composition.py:_ports` con `GitSpecReader` sobre la raíz del producto; sólo lo llama `agentic/core/process/application/spec_guard.py`, también para el intake de `classify.spec_intake`, que sólo lee cuando están los dos puertos (`spec_delivery.honoured`); inerte sin `state["spec"]`, GH-594) | leer una spec del repo del producto en un commit completo, nunca del worktree; sólo `docs/specs/<nombre>.md`, un blob de a lo sumo 64 KiB en UTF-8, y si no, `SpecUnreadable` con el motivo y nada más | `agentic/core/knowledge/adapters/git/spec_reader.py:GitSpecReader` |
| `SpecValidator` (opcional, cableado en `agentic/composition.py:_ports` con `DomainSpecValidator`; sólo lo llama `agentic/core/process/application/classify.py:spec_intake`, y únicamente cuando están los dos puertos, `spec_delivery.honoured`; GH-594) | decidir si el texto de una spec leída es un contrato aprobado para una rebanada: devuelve el `SpecContract` o la causa que lo detiene, sin I/O y sin lanzar | `agentic/core/knowledge/adapters/spec_validator.py:DomainSpecValidator` |
| `PendingPaths` (opcional, cableado en `agentic/composition.py:_ports` con la misma instancia de `GitWorkspace` que `workspace`; nadie lo lee hasta #1096; GH-1093) | las rutas que el árbol de trabajo de un checkout tiene pendientes contra su HEAD (preparadas, sin preparar, sin seguimiento, borradas y ambos lados de un renombre o copia; nunca las ignoradas); lanza `GitError` cuando git no puede decirlo | `agentic/core/process/adapters/git/workspace.py:GitWorkspace` |
| `BatchGit` (`Ports.batch_git`, que `agentic/composition.py` construye; lo lee `agentic/core/process/application/batch_cover.py:BatchCover` (`merge_step`, `tree_of`), a la que llama `agentic/core/process/application/merge.py:merge_task`, también en el modo `batch_only` del hijo `agentic merge --batch`, que nada en producción lanza todavía. La ronda de un lote, a la que llama el poller, lo recibe como argumento: `agentic/core/process/application/landing_batch_round.py` llama `merge_step`, `tree_of`, `fetch_commit` y `publish_batch`, y `agentic/core/process/application/landing_batch_verdict.py` llama `tree_of` y `fetch_commit`) | lo que una ronda de landing por lote necesita de git: un paso del merge acumulado sobre la base de objetos (limpio con árbol y commit de prefijo determinista, conflicto o no leído) y el árbol de un commit, los dos leídos sólo de la base de objetos local (`merge_step`, `tree_of`: un commit que falta es no leído), la bajada acotada de un commit de `origin` como paso aparte (`fetch_commit`) y la publicación de la cabeza del lote en una ref de dispatch fuera de `refs/heads/`; nunca toca un checkout ni una rama local | `agentic/core/process/adapters/git/batch_git.py:GitBatch` |
| `BudgetStore` (opcional, GH-1071; GH-1098; GH-1085) y `GithubBudget` (`Ports.github_budget`, opcional; GH-1134: `agentic/core/process/application/deliver.py:deliver` y `agentic/core/process/application/split.py:split` llaman a `agentic/core/process/application/github_budget.py:fence` antes de su primera escritura en GitHub y, ante un `Wait`, pausan con `github_rate_limit` por `TrackerRateLimited`; sin puerto o con presupuesto desconocido, no frena) | el presupuesto de pedidos de la cuenta de GitHub, compartido por los procesos de la máquina y guardado por la clave de la cuenta (`github.com-` más 16 hex del hash del token, nunca el token): `load` lo lee, `claim` reserva con un `flock` acotado la única lectura de `gh api rate_limit` por minuto, `put` guarda lo leído salvo que otra reserva más nueva ya lo haya hecho y `observe` mezcla lo que dicen los encabezados de una respuesta con un único intento de `flock`, sin crear nada ni tocar `read_at`; nada de lo que no puede leer o escribir lanza, queda como desconocido. `GithubBudget` da `current` (con la lectura de `rate_limit` que `budget_for` permite) y `stored` (sólo `load`) | `agentic/core/process/adapters/filesystem/budget_store.py:FilesystemBudgetStore`; la clave sale de `agentic/core/process/adapters/github/account.py:AccountKeys`, y `AccountBudget` (el mismo archivo) cumple `GithubBudget` y `BudgetObserver` |
| `GhCallLog` (cableado, GH-990: `agentic/composition.py:process_call_log()` es el único registro por proceso; `_ports`, `system_repo` y `stage0_master_window` reciben `calls` obligatorio y `default_ports` cae a `process_call_log()` si no se le pasa; todo adaptador Gh pasa `calls` a `run_gh`/`stream_gh`, y `ci_logs` lanza por `stream_gh`; `GhLabelTimeline.label_added_at` y `composition.backfill_gh_read` quedan sin contar) | contar por clase (`issue_list`, `issue_view`, `pr_list`, `pr_view`, `api`, `other`; `agentic/core/process/domain/gh_calls.py:kind_of`) cada intento de lanzar `gh`, una vez por intento y antes de que el proceso arranque, no una petición a GitHub: `record` cuenta y `drain` devuelve las seis claves, ceros incluidos, como vista de sólo lectura y reinicia (un solo consumidor drena: `agentic/core/process/application/budget_round.py:budget_round`, una vez por ronda del poller); el registro es por proceso; sólo `run_gh` y `stream_gh` de `agentic/core/process/adapters/github/run.py` registran | `agentic/core/process/adapters/github/gh_call_log.py:InProcessGhCallLog`, construido sólo en `agentic/composition.py:process_call_log` |
| `Inbox` | la cola de issues | `agentic/core/process/adapters/github/inbox.py:GhInbox` |
| `Board` | el espejo del Project | `agentic/core/process/adapters/github/board.py:GhBoard` |
| `BoardSchema` | el esquema del Project (lo que `board migrate` lee y cambia) | `agentic/core/process/adapters/github/board_schema.py:GhBoardSchema` |
| `Commands` | correr los chequeos del producto | `agentic/core/process/adapters/shell/commands.py:ShellCommands` |
| `ProcessReaper` | matar lo que un intento dejó vivo | `agentic/core/process/adapters/shell/reaper.py:ShellReaper` |
| `CheckScheduler` | repartir los núcleos entre chequeos | `agentic/core/process/adapters/filesystem/check_ledger.py:FilesystemCheckLedger` |
| `PerfRunner`, `PerfLock` | medir y serializar la medición | `agentic/core/process/adapters/shell/perf_runner.py:PerfShellRunner`, `agentic/core/process/adapters/filesystem/perf_lock.py:FilesystemPerfLock` |
| `LoadReader` | leer la carga de la máquina (la única lectura de `os.getloadavg`) | `agentic/core/process/adapters/shell/load_reader.py:ShellLoadReader` |
| `CpuPlacement` | bajar la prioridad de CPU del proceso que corre y de lo que arranca (un scope en `agentic.slice` con peso 10, nice 10); `lower` devuelve `None` o el motivo, nunca lanza; lo llama `agentic/cli.py:_low_priority` en `run`, `resume`, `merge` y `land` (GH-1623, ADR-0128) | `agentic/core/process/adapters/shell/cpu_placement.py:SystemdCpuPlacement` |
| `PresenceReader` | decir si el dueño está en la computadora: el tiempo sin teclado ni mouse, si hay un video o una llamada, y si el micrófono está en uso; cada lectura es un valor o `Unknown` con su motivo, por separado, y `read` nunca lanza; corre `busctl --user` y `pw-dump`, y no lee inhibidores de suspensión ni guarda nombres ni títulos; hoy nada lo llama (GH-1614) | `agentic/core/process/adapters/shell/presence.py:DesktopPresence` |
| `RunLock`, `RunRegistry` | un solo proceso por tarea, quién corre; el registro guarda además los intentos de la cola exenta del poller, con clave `(producto, issue, tipo)`, y la espera exenta que publica cada producto (`exempt/attempts/`, `exempt/waiting/`; `FilesystemRunRegistry.exempt_attempts`, `FilesystemRunRegistry.publish_exempt_wait`) | `agentic/core/process/adapters/filesystem/lock.py:FilesystemRunLock`, `agentic/core/process/adapters/filesystem/run_registry.py:FilesystemRunRegistry` |
| `RunLimitStore` | los límites de corridas manual y automático de la máquina: `read` da los dos y una nota por archivo dañado, sin lanzar ni modificar el disco; `set_manual` y `clear_manual` escriben sólo el manual; `agentic/core/process/application/effective_limit.py:effective_limit` decide con ellos el límite en vigor, pero nada lo llama ni escribe en el almacén todavía | `agentic/core/process/adapters/filesystem/run_limit_store.py:FilesystemRunLimitStore` sobre `limit/` del registro de corridas, armado por `agentic/composition.py:run_limit_store` |
| `Scratch`, `FreeSpace` | el directorio temporal y el espacio libre | `agentic/core/process/adapters/filesystem/scratch.py:FilesystemScratch`, `agentic/core/process/adapters/filesystem/free_space.py:StatvfsFreeSpace` |
| `FormatFiler` (opcional, `None` sin adaptador; cableado en `agentic/composition.py:_ports`, `None` en dry-run y evaluación; GH-1011) | abrir, o comentar, el issue del repo del sistema por cada regla de rechazo de formato de un rol; nunca lanza, y publica sólo la evidencia cerrada de `agentic/core/process/domain/format_issue.py` (nunca el valor, el `error` ni el `detail`) | `agentic/core/process/application/format_issue.py:FormatFiling` |
| `StopFlag` | marcar que una señal frena la corrida | `agentic/core/process/adapters/shell/stop.py:EventStopFlag` |

`ProductKnowledge`, `FlagVocabulary` y `ProductStack` los implementa `core/knowledge`.
`Telemetry` no es un campo de `Ports`: es un puerto aparte
(`agentic/core/process/adapters/telemetry.py:Telemetry`) que la composición le pasa a
`build_graph`, y lo cumple `core/measurement` (ver abajo).

`LabelTimeline` tampoco es un campo de `Ports`: es una lectura estrecha, aparte de `Tracker`
(`agentic/core/process/application/ports.py:LabelTimeline`), que la composición le pasa solo
al cierre (`agentic/cli.py:_close_document`) y al merge del sistema
(`agentic/core/process/application/merge.py:merge_task`). Pide la última vez que se agregó una
etiqueta a un issue, y arranca el tiempo de entrega; la cumple
`agentic/core/process/adapters/github/label_timeline.py:GhLabelTimeline`, que ante cualquier
falla devuelve `None`.

`ReflectionRecord` tampoco es campo de `Ports`: guarda por producto la racha de reflexiones fallidas, que clasifica `agentic/core/process/domain/reflection_health.py`, en un JSON que escribe `agentic/core/process/adapters/reflection_record.py`; nadie lo llama todavía.

Los puertos de la rotación de stage0 (GH-632) tampoco son campos de `Ports`: los recibe
`agentic/core/process/application/stage0_rotate.py:rotate` como parámetros, y nadie lo llama
aún; los adaptadores por ahora son `agentic/core/process/adapters/git/master_window.py:GitMasterWindow`,
`agentic/core/process/adapters/github/commit_ci.py:GhCommitCi` y
`agentic/core/process/adapters/shell/stage0_candidate.py:ShellStage0Candidate` (prepara el parcial
desde el espejo, prueba un stage y, tras `promote`, `settle` reconstruye el venv en su ruta final;
cada hijo pasa por un solo ejecutor inyectado). La fuente de productos instalados es el puerto
`InstalledProducts`, que cumple `agentic/core/process/adapters/filesystem/installed_products.py:SystemdUnitInstalledProducts`:
lee el `--product-dir` de las unidades `agentic-poll*.service` de `~/.config/systemd/user`
(`$XDG_CONFIG_HOME` si es absoluto), con la gramática que emite `scripts/install-poller.sh` y
que fija `agentic/core/process/domain/poller_units.py` (los drop-ins no se leen). Su consumidor
es la fábrica `agentic/composition.py:stage0_rotation`, que lo lee una sola vez por rotación y
pasa la tupla al candidato, de modo que el smoke del candidato, el de la repetición y el de
control usan la misma lista; un directorio o una unidad ilegible da `Unreadable` antes de
construir nada, y `agentic stage0 rotate` imprime `keep: unreadable` sin rechazar nada. Sin
unidades el smoke corre solo `--help`. Por producto, el smoke corre `agentic stage0 smoke
--product-dir P` (GH-1152): el `preflight` real sobre los puertos de
`agentic/composition.py:offline_ports`, donde tracker, inbox y board son
`agentic/core/process/adapters/offline.py:NoGithub` y lanzan ante cualquier uso, de modo que no
hay ninguna llamada a GitHub. Si ese paso sale 2 (un stage anterior al subcomando), el candidato
corre el paso legado `poll --dry-run --once` y lo dice con `smoke: legacy step`; un 2 del paso
nuevo nunca es `Red` por sí solo, y un tiempo agotado es `Unavailable` con la causa
`smoke_timeout` en la línea `keep: unavailable (<causa>)`. El comando `agentic stage0 rotate` lo llama a mano. `GhCommitCi` cumple `CommitCiReader`: una sola llamada `gh api graphql` por commit,
por sha, que arma el reporte con `agentic/core/process/adapters/github/tracker.py:commit_report`;
un oid que no son 40 hex en minúscula, o cualquier falla, es `CiUnreadable`. Lo cablea la fábrica
`agentic/composition.py:stage0_master_window`, que llama `stage0_rotation`. `Stage0Store` es la raíz de rotación
(lock no bloqueante, `current`, `rejected`, `switch.json` como intención que el lector
confirma contra `current()` y que guarda `expected`, los pollers que se esperan de vuelta en el stage nuevo, como
lista ordenada —ausente o mal formada se lee como vacía—, `promote` y `switch_current`), `Stage0Users` dice qué stages se
usan (un proceso que niega `cwd` o `exe` no anula la respuesta, porque su `cmdline` sigue contando:
`agentic/core/process/adapters/filesystem/stage0_users.py:ProcStage0Users`), `MasterWindow` lee la ventana de commits de origin/master (sobre un espejo en
`<root>/.mirror`, con el CI de cada commit que entrega el puerto `CommitCiReader`, que ese adaptador
recibe inyectado y nunca lanza), `Stage0Candidate` prepara y
prueba un candidato, `Stage0Escalation` escala sin lanzar, y `FailurePolicy` decide qué hacer
ante un fallo del candidato (por defecto conserva `current` y nunca escribe `rejected`); todos
en `agentic/core/process/application/ports.py`. `Heartbeats` es el puerto de los latidos de los pollers, un archivo
`<root>/heartbeats/<producto>-<LOCK_KEY>.json` por poller de un producto; lo cumple
`agentic/core/process/adapters/filesystem/heartbeats.py:FilesystemHeartbeats`, único lector y escritor de ese directorio
(escritura atómica, con el `checkout` guardado resuelto; un archivo ilegible o con fase `stop` se lee como `Unreadable`).
`agentic/composition.py:stage0_rotation` lo construye con la misma raíz resuelta que el store y lo expone como
`Stage0Rotation.heartbeats` y `Stage0Rotation.root`; `agentic/core/process/application/stage0_rotate.py:rotate` recibe
`heartbeats`, `clock` y `root`, y su paso de reversa puede llamar a `reject` y `switch_current`. Ningún poller escribe
latidos todavía, así que la reversa no dispara.

## `core/knowledge`

Lo destilado y vigente sobre el producto. Provee al proceso lo que el proceso le pide
y no lo dirige.

- `domain/`: cómo se muestra y se edita el conocimiento
  (`agentic/core/knowledge/domain/knowledge.py`), el vocabulario de banderas
  (`agentic/core/knowledge/domain/flags.py`) y el stack del producto con sus chequeos
  (`agentic/core/knowledge/domain/stack.py`). Este último define las claves de
  `.agentic/stack.yaml` en `KEYS` y su descripción en `KEY_REFERENCE`, de donde sale la
  [referencia de `stack.yaml`](../reference/stack-yaml.md). Las decisiones del dueño
  (`agentic/core/knowledge/domain/owner_rules.py`) se leen, se anexan y se vigencian ahí:
  todo rol recibe entera la parte vigente de `decisiones-del-dueño.md`.
- `adapters/filesystem/`: `FilesystemKnowledge` implementa `ProductKnowledge`
  (`agentic/core/knowledge/adapters/filesystem/knowledge.py:FilesystemKnowledge`) y
  `FilesystemFlags` implementa `FlagVocabulary`
  (`agentic/core/knowledge/adapters/filesystem/flags.py:FilesystemFlags`).
- `adapters/git/`: `GitStack` implementa `ProductStack`, leyendo el stack del commit base
  (`agentic/core/knowledge/adapters/git/stack.py:GitStack`); `GitSpecReader` implementa
  `SpecReader`, leyendo una spec de un commit con git de bajo nivel y un entorno limpio
  (`agentic/core/knowledge/adapters/git/spec_reader.py:GitSpecReader`).

## `core/measurement`

Las métricas del sistema sobre las corridas y las trazas que las llevan.

- `domain/`: retrabajo, devoluciones, puntajes y el scorecard
  (`agentic/core/measurement/domain/metrics.py`,
  `agentic/core/measurement/domain/scorecard.py`), y las cifras de tiempo de una tarea, el
  ciclo y el tiempo activo (`agentic/core/measurement/domain/cycle.py`). Si una pausa es externa
  o humana lo decide `rules.pause_kind` (`agentic/core/process/domain/rules.py`), el único
  clasificador, que `cycle` importa como único nombre de `rules`; el scorecard importa también
  `rules.EXTERNAL_REASONS` en vez de tener una lista propia (GH-593). El brazo de una tarea
  se lee por `metrics.arm_of` (su asignación si la tiene, si no su `experiment`, ADR-0081) y, para
  el único interruptor `plan_shape` que el historial de costos necesita, por
  `experiment.plan_shape_of` (ADR-0087).
- `application/`: el caso de uso de los dashboards, con sus propios puertos `DashboardStore`
  y `WidgetData` (`agentic/core/measurement/application/dashboards.py`), y los comandos de
  `eval` (`agentic/core/measurement/application/eval_commands.py`), que `cli.py` envuelve:
  `eval score` y `eval compare` son de solo lectura; `eval run` ya no lo es, es el driver
  de las evaluaciones fijadas a una base (GH-470). Corre cada entrada del eval set una vez por
  brazo en una raíz aislada `<producto>/.agentic/eval/<id>/` con id
  `EVAL-<issue>-<sha8>-<brazo>-<k>`, cuenta cupo, esperas de land y pausa de cuenta dentro de un
  solo `registry.exclusive()` con las funciones de `rules` del poller, lanza el hijo con
  `AGENTIC_PRODUCT_DIR=<raíz>`, y al terminar copia el documento a `.agentic/eval/docs/`,
  borra la raíz y las ramas `agentic/EVAL-*`. Sus puertos propios, en
  `agentic/core/measurement/application/ports.py`: `EvalRoots` (resolver la base, crear,
  listar y quitar raíces y ramas) y `EvalSpawn` (lanzar el hijo, que devuelve un `EvalChild`).
- `adapters/git/`: `agentic/core/measurement/adapters/git/eval_roots.py:GitEvalRoots` cumple
  `EvalRoots` con `git worktree add --detach` en la base de la entrada y su limpieza
  (`worktree remove`, `prune`, `branch -D agentic/<id>`).
- Lectura del listado de GitHub (GH-802, `scores backfill`): el puerto `IssueListing`
  (`agentic/core/measurement/application/ports.py`, con `GhRead`, `Page`, `PageUnreadable`,
  `QuotaReading`, `QuotaUnreadable` y `Spend`) entrega el listado REST de issues y pull
  requests de a una página, la cuota core con `rate_limit()` y lo gastado con `spent()`;
  `read_listing` (`agentic/core/measurement/application/listing_reads.py`) lee la cuota antes
  de cada página y las páginas 1, 2, … una sola vez cada una, y devuelve `Listing` completo o
  `Stopped(causa)`: `reserve` si `remaining <= 1000` (`QUOTA_RESERVE`), `quota_unreadable`, o
  la causa de la primera página ilegible. Ambos llevan `spend` y `remaining` (la última
  lectura de cuota, o `None`); `cost_line` (dominio) da la línea de costo que imprime `cli.py`.
  `times_for` (`agentic/core/measurement/domain/issue_listing.py`) busca en él los tiempos de
  una tarea con `agentic/core/process/domain/tracker_refs.py`.
- `adapters/github/`: `agentic/core/measurement/adapters/github/issue_listing.py:GhIssueListing`
  cumple `IssueListing` sobre un `GhRead` que recibe por parámetro (no importa nada de
  `core.process.adapters`; solo las excepciones de `core.process.application.ports`, que mapea
  por tipo a la causa de la página). La composición lo arma con `composition.backfill_listing`,
  sobre `composition.backfill_gh_read`: una sola llamada por página, sin reintento ni línea
  impresa. `backfill_listing` devuelve `(listing, cache)`: la clave `owner/repo`
  (`repo_key(origin)`) se construye una vez y nombra tanto la ruta de las páginas como el
  archivo de la caché; sin clave (sin `origin` de GitHub) la caché es `NoCache`.
- `adapters/filesystem/` (GH-803): `agentic/core/measurement/adapters/filesystem/read_cache.py:FilesystemReadCache`
  cumple `ReadCache` con un archivo JSON por repositorio,
  `$XDG_CACHE_HOME/agentic/scores-reads/<owner>__<repo>.json` (`composition.backfill_cache_root`),
  que guarda solo los items crudos de cada página con su `read_at` y `open`. Escribe tras cada
  página por una única función (`_write_atomic`: archivo temporal con el pid y `os.replace`);
  un archivo ilegible, corrupto o de otra versión es una lectura nueva y se sobrescribe.
- `adapters/otel/`: spans y métricas; el módulo
  `agentic/core/measurement/adapters/otel/telemetry.py` cumple el puerto `Telemetry` de
  proceso y la composición se lo pasa a `build_graph`. Implementa también
  `Telemetry.gh_budget` (GH-939 parte 4, GH-991): el poller le manda su línea del presupuesto
  (`cli._poll_budget_wiring`) y cada hijo `merge`/`land` sus llamadas a `gh`, como el span
  `agentic.gh.budget`.
- `adapters/langfuse/`: puntajes (`agentic/core/measurement/adapters/langfuse/scores.py:LangfuseScores`)
  y dashboards (`agentic/core/measurement/adapters/langfuse/dashboards.py:PostgresDashboards`,
  `agentic/core/measurement/adapters/langfuse/widget_data.py:ClickHouseWidgetData`).

## Los diagramas generados

`scripts/docs/generate.py` dibuja las clases públicas de cada módulo y capa a partir de la
salida `dot` de pyreverse, que conserva el nombre calificado de cada clase. Los paquetes de
`process`, `knowledge` y `measurement` salen del lector de imports (`scripts/docs/imports.py`),
no de pyreverse, que pierde la ruta del paquete y funde los módulos homónimos:

- paquetes de `process`, páginas partidas por subpaquete y por grupo, con el
  [índice](generated/packages-process.md) primero;
- paquetes de `knowledge` y `measurement`, una página por capa, con los índices
  [knowledge](generated/packages-knowledge.md) y
  [measurement](generated/packages-measurement.md);
- clases de `process`, una página por grupo o por tipo de adaptador, con los índices
  [domain](generated/classes-process-domain.md),
  [application](generated/classes-process-application.md) y
  [adapters](generated/classes-process-adapters.md) primero;
- clases de `knowledge`, con los índices [domain](generated/classes-knowledge-domain.md) y
  [adapters](generated/classes-knowledge-adapters.md);
- clases de `measurement`, con los índices [domain](generated/classes-measurement-domain.md),
  [application](generated/classes-measurement-application.md) y
  [adapters](generated/classes-measurement-adapters.md).

El grafo de roles está en [role-graph.md](generated/role-graph.md), que resume las fases y
enlaza una página por fase.
