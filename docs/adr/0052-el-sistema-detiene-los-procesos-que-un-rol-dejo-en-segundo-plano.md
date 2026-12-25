---
status: accepted
date: 2026-10-17
---

# El sistema detiene los procesos que un rol dejó en segundo plano

El 2026-10-17 el GH-224 de apostrophe se mergeó a las 00:13Z y 14 procesos que había
arrancado siguieron vivos hasta 25 horas bajo el cgroup del poller: `chain5.sh`,
`/tmp/GH-224-evidence/cap.sh`, tres `scripts/design/sample_app.py` con sus servidores
uvicorn, y los padres `uv run`, que ignoraban SIGTERM. El poller llegó a 19,6 G de memoria,
4,9 G en swap. Un proceso que un rol arranca con `nohup`, `setsid` o `run_in_background`
sale del grupo de procesos que el sistema controla, así que nada de lo que el sistema
tenía (`killpg`, el cierre del worktree) lo encontraba.

## Decisión

- **Marca de entorno.** Cada intento de un rol recibe una variable,
  `ROLE_PROCESS_OWNER=<clave de producto>/<id de la tarea madre>/<pid de la corrida>/<token
  del intento>`. La clave de producto son los primeros 12 hex del sha256 de la ruta
  resuelta del producto; el id es el de la tarea madre, nunca el de una subtarea; el pid es
  el del proceso del sistema que corre el intento; el token es `uuid4().hex`. Todo hijo la
  hereda, también los de `setsid` y los scripts fuera del worktree. Los procesos propios del
  sistema (el poller, los hijos `run`/`resume`, los checks del presubmit, `ShellSampleApp`)
  nunca la llevan. Solo va en el `options.env` de un intento, nunca en `os.environ`, en el
  `self.env` compartido del runner ni en `role_env`.
- **Fuera del prefijo `AGENTIC_*`.** Los depuradores de entorno
  (`own_configuration_unset`, `without_own_configuration`) quitan ese prefijo, y una marca
  `AGENTIC_*` se perdería en los nietos de un check que un rol corre.
- **Coincidencia por segmento.** `domain/reaping.py` es el único lugar que construye y
  parsea la marca, y el único archivo bajo `agentic/` donde aparece el literal (un test lo
  verifica, con su entrada rechazada). La variable se busca por nombre exacto en el bloque
  `KEY=VALUE` separado por NUL, nunca como subcadena; el valor se compara segmento a
  segmento: producto igual; tarea igual a la pedida o que empieza con ella más `.` (el
  alcance `GH-12` toma `GH-12.sub`, nunca `GH-1` ni `GH-123`); pid y token iguales cuando el
  alcance los fija.
- **Secuencia TERM→KILL por pidfd** (`adapters/shell/reaper.py`). Se escanea `/proc` y se
  toma la foto `(pid, starttime)` de los que coinciden; a cada uno se le hace
  `os.pidfd_open`, se revalida marca y starttime y se manda SIGTERM con
  `signal.pidfd_send_signal`. Nunca `os.kill` por pid pelado ni `killpg`. Se re-escanea
  hasta `REAP_GRACE_S = 5` (un hijo nacido durante la gracia hereda la marca y entra); lo
  que queda recibe SIGKILL y se espera hasta `REAP_KILL_WAIT_S = 2`. Resultado por proceso:
  `term` (murió en la gracia), `kill` (murió tras SIGKILL), `survived` (sigue vivo: una
  línea en stderr con el pid, sin el comando) o `error` (una excepción inesperada, con
  `pid` 0 y el nombre de la clase). Un `environ` ilegible (otro usuario, ya muerto) o un
  zombi se saltan: nunca se señalan ni se registran. Las constantes son del dominio:
  declaradas, no medidas; sin campo de `Configuration` ni variable de entorno.
- **Tres disparadores, tres alcances.**

  | Disparador | Alcance |
  |---|---|
  | Fin de cada intento de un rol (runner, tras cerrarse el stream del SDK) | solo ese intento: `<clave>/<tarea>/<pid>/<token>` |
  | Tarea liberada (`release_task`: deliver, discard, archive con `--fresh`, `reflect_run`) | toda la tarea: `<clave>/<tarea>/`, subtareas incluidas |
  | Corrida hallada muerta (`cli._run`/`_resume` al retomar un lock; el poller al dejar a la persona una corrida muerta) | solo esa corrida: `<clave>/<tarea>/<pid muerto>/` |

  Un veredicto de vida nunca apunta a toda la tarea (alcance de corrida). El reap va antes
  de `git worktree remove`, nunca después. Este ADR y su subtarea construyen el reaper; el
  cableado en el runner y el ciclo de vida es de las subtareas `runner-reap` y
  `lifecycle-reap`.
- **Puerto requerido.** `ProcessReaper` (`reap_task`, `reap_run`, `reap_attempt`; cada uno
  devuelve `tuple[ReapedProcess, ...]` y nunca lanza) es un campo requerido de `Ports` y un
  argumento requerido de quien lo consume: sin `None` por defecto ni versión no-op. El
  adaptador se construye con la clave de producto (la compone `composition.py`), así que los
  llamadores nunca la pasan. `GitWorkspace` no cambia: `cleanup` sigue sin leer `/proc`.
- **Dos registros, ausentes cuando están vacíos** (los documentos existentes se renderizan
  byte a byte igual): `reaped` por corrida o fallo, con `{pid, command, outcome}` y el
  comando cortado a 120 caracteres, y `reaped_at_cleanup` en la tarea. `RECORD_KEYS` no
  cambia.

## Opciones descartadas

- **Coincidir por cwd o por línea de comandos.** No encuentra los scripts de `/tmp` y
  alcanzaría los checks propios del sistema, que corren en el worktree.
- **Grupo de procesos.** `setsid` lo abandona: es justo el problema.
- **Un scope de cgroup por intento.** Ataría cada corrida a systemd y cambiaría lo que
  significa `KillMode=process` (ADR-0039).
- **Un barrido periódico del poller.** El lock ya decide la vida de una corrida; el tercer
  disparador lo usa.

## Observabilidad (§7)

No cambia ninguna señal: ni métrica, ni etiqueta, ni atributo de span, ni prompt, ni
`prompts.fingerprint`. Los únicos registros nuevos son las dos claves opcionales del
documento; el sistema escribe una línea más en stderr por sobreviviente.

## Seguridad y costo (§8)

- **Qué se ensancha.** El sistema puede enviar SIGTERM y SIGKILL a procesos de usuario que
  lleven la marca de un rol que él corrió, y las líneas de comandos de esos procesos (cortadas
  a 120 caracteres) llegan al documento de la tarea y al comentario de archivo. El permiso
  de señalar sigue siendo del sistema; `signals.py` sigue siendo la regla de lo que un rol
  puede señalar, no de lo que el sistema mata.
- **Costo.** Un escaneo de `/proc` (lineal en la cantidad de procesos de la máquina, no en el
  tamaño de los datos) por intento de rol, por liberación de tarea y por corrida muerta que
  el poller ve en cada ronda; más hasta 7 s de reloj en un hilo cuando hay algo que matar.

## Riesgos conocidos

1. **La compuerta.** Solo el spike verifica que la marca sobrevive al tool Bash del CLI
   real. Si falla, el reaper no sirve y la fuga sigue. Resultado en `## Gate result`.
2. **Escapes.** `env -i`, `systemd-run`, contenedores y procesos que cambian de privilegio
   pierden u ocultan la marca.
3. **Ventana tras un corte duro.** Una corrida matada por falta de memoria deja sus procesos
   vivos hasta la próxima ronda del poller, 60 segundos como máximo; un producto sin poller
   los deja hasta `--fresh`, `deliver` o `discard`. Un lock de otro host nunca se sondea.
4. **Reuso de pid.** Un pid reutilizado dentro del mismo arranque por una corrida nueva de la
   misma tarea, entre la lectura del poller y el reap, coincidiría.
5. **Secretos.** Una línea de comandos puede contener secretos. El corte a 120 caracteres lo
   limita, no lo elimina.
6. **El spike no se puede reproducir por quien revisa.** La salida pegada abajo es la
   evidencia; que falte la reproducción es una observación (ADR-0016).
7. **Un intento cancelado pierde su registro `reaped`.** El reap en sí corre hasta el final.

## Adenda GH-315: lo que un check o una tarea dejan en un checkout

Un servidor de e2e lanzado por el `webServer` de Playwright dentro de un check sobrevivía
al check cortado por el timeout y a su worktree borrado. Los checks no llevaban marca, así
que ni el reap por marca ni el de la corrida los encontraban. Cambia esto:

- **Los checks del sistema llevan marca.** Cada `ShellCommands.run` toma la marca
  `producto/check/<pid>/<uuid>` y la reapea en un `finally`, por cualquier salida. El
  scope `check` es el de `reaping.CHECK_TASK`; ningún id de tarea se llama así.
- **"Coincidir por cwd" se toma ahora**, y la razón de descartarlo ya no vale: los checks
  llevan marca, y la regla por cwd solo alcanza procesos **sin** marca, sin terminal de
  control, que no sean el propio del sistema ni un ancestro, y cuyo cwd resuelto cae
  estrictamente dentro de un checkout de `.agentic/worktrees/`. Corre al quitar un checkout
  (`release.release_checkout`, único verbo que la aplicación llama antes de quitar uno) y
  en el timeout de un check. La comparación es por segmentos de la ruta resuelta, nunca por
  prefijo de texto, y un cwd que termina en ` (deleted)` no coincide.
- **El constructor de `ShellReaper` toma la clave del producto y el `worktrees_root`.** Toda
  raíz que no resuelva estrictamente dentro de él se descarta, quien llame: el servidor de
  producción local (`:8000`) queda fuera de alcance.
- **`release_task` barre cada checkout de la tarea** (los de `worktrees(task_id)` y los
  scratch `merge-<tarea>` y `slice-<tarea>`) antes de quitarlos, así que un descarte tras un
  merge cortado no deja nada. `merge`, `landing_slice` y `checkouts` llaman a
  `release_checkout` justo antes de cada quita. `release_processes` reapea además el scope
  `check` de la corrida muerta.
- **Colateral aceptado:** un proceso sin marca y sin terminal que un Developer o una persona
  dejó en un checkout que se quita, o en el de un check que venció, muere con él.
- **El scope `check` ensancha el riesgo de reuso de pid** (ya aceptado en el mismo boot) a
  otras tareas del mismo producto: la marca de un check no nombra la tarea.
- **Sigue sin cubrirse:** fugas anteriores a este arreglo; cwd `(deleted)`; productos sin
  poller; corridas muertas en otro boot o con boot desconocido; y una fuga sin marca de un
  check que terminó normal, que espera a que se quite su checkout.
- **Brecha del poller:** la rama de registro muerto de `gather_retakes` (`poll.py`) no
  filtra por el `kind` del registro, pero `interrupted_run` descarta antes toda tarea con
  `pull_request`, y toda corrida de `merge` o `land` la tiene. Esos registros no llegan a
  `release_processes`; los checks de un merge muerto se barren en el siguiente `merge_task`
  (por el cwd de `merge-<tarea>`) o al cerrar la tarea. No se cambió el poller.
- **Única señal nueva:** una línea `reaper: stopped <pid> <comando> (<resultado>)` en stderr
  por proceso detenido, más `release: <checkout>: reaped ...` de `release_checkout`. No hay
  métrica, etiqueta ni atributo de span nuevos; `reaped_at_cleanup` conserva su forma.

## Adenda GH-355: parar una corrida por señal

SIGTERM o SIGHUP a un `agentic run`/`resume` interrumpía el turno del rol pero la corrida
seguía: `full_checks` bloqueaba el loop con la suite, la puerta de entrega esperaba al
hilo de sus chequeos y, como cada chequeo vive en su propia sesión, la señal no les
llegaba. Cambia esto:

- **Al parar por señal, la invocación reapea primero sus chequeos** (`reap_run(CHECK_TASK,
  pid)`, desde un hilo que arranca el manejador de Python en el hilo principal, aunque el
  loop esté bloqueado) y marca la bandera de parada, con la que `ShellCommands.run` levanta
  `RunStopped` en vez de devolver un resultado. **Deja los procesos de rol al runner**: se
  cierran al desenrollarse la cancelación, nunca antes de cancelar.
- **Plazo duro declarado de 40 s** (`reaping.STOP_DEADLINE_S`, no medido): si el proceso
  sigue vivo, reapea los dos alcances (la tarea y `check`), libera el lock (o lo deja
  marcado si es un apagado del sistema), vacía la telemetría con un tope corto y sale con
  código 1. Una segunda señal no arranca otro hilo, otro reap ni otro `os._exit`.
- **Ni la señal ni el plazo escriben** en el documento de tarea, en el issue ni en git.
- **Convivencia:** `perf` conserva su `PerfInterrupted`; `merge` y `land` no tienen parada
  limpia. Un nieto que salió del grupo y perdió la marca de entorno queda vivo; el proceso
  sale igual.
- **Prueba:** `tests/test_stop_signal.py` manda SIGTERM real a un proceso hijo en cinco
  casos (turno de rol, `full_checks`, setup, chequeo que ignora SIGTERM con un rol que
  ignora la cancelación, y un comando corrido directo en el loop).

## Adenda GH-824: el barrido de worktrees de issues cerrados

Dirección del dueño (issue #824): «una vez que el sistema aterriza una tarea, quita los
worktrees de esa tarea». Barrer los issues fusionados o cerrados a mano es la extensión del
Tech Lead. Las ramas nunca se borran; solo los checkouts bajo `.agentic/worktrees`.

- **Al fusionar:** `release_after_merge` quita los worktrees de la tarea que el sistema
  acaba de fusionar; nunca falla el merge. Si la remoción falla deja un
  `worktree_release_lapse` (`git_failed` o `os_error`), un registro que ninguna decisión lee.
- **Barrido del poller:** `worktree_sweep.sweep` corre al final de la ronda, después de
  `execute`, solo con la ronda no retenida y fuera de `dry_run`. Solo juzga issues CLOSED
  (`verdict`), lee a lo sumo `SWEEP_READS_MAX` por ronda, corta a los `SWEEP_WALL_S` y no
  vuelve a mirar una tarea hasta que vence el TTL de su resultado (`MEMO_TTL_ROUNDS`). Una
  tarea en `busy` se salta sin memo. `busy` se arma por producto después de `execute`, desde
  un `registry.live()` fresco más los issues de todas las acciones de la ronda: registrarse
  no implica tener el lock (`_land` se registra antes de que `landing.land` lo tome).
- **Trazado de locks** (por función, sin números de línea):

| Creador | Checkout | Lock |
|---|---|---|
| nodos del grafo (`plan`, `define`, `design`, `copy`, `develop`, `review`, `deliver`, `verifiers`, `diagnose`, `validate_prd`, `owner_rules`, `integrate`, `shadow_review`) | `GH-N`, `GH-N.<sub>`, `GH-N.shadow-<sid>` | run y resume, bajo `_locked` en `cli._run` y `cli._resume` |
| `checkouts` (`task_checkout`, `subtask_checkout` y sus `_in_thread`, que usan los nodos y `landing`) | `GH-N`, `GH-N.<sub>` | el de quien lo llama: `_locked` en `cli._run` y `cli._resume`, o `landing.land`; no lo toma por sí mismo |
| `merge` | `merge-GH-N` | `_locked` en `cli._merge` |
| `landing`, `landing_sync`, `landing_adr`, `landing_slice` | `GH-N`, `slice-GH-N` | `lock.acquire(task_id, "land")` en `landing.land`, dentro de `cli._land` |
| `restore`, `close` | ninguno | `_locked` en `cli._restore` y `cli._close`; tocan ramas y documento |
| `archive` | ninguno, quita checkouts | dentro de `cli._run`, bajo `_locked` |
| `perf` (`perf-<hex>`), `reflect_run` (`playbook`), `integration-<hex>`, EVAL | ninguna tarea los mapea | `task_of` los devuelve `None`: nunca se barren |

  `langgraph dev` es la excepción aceptada: crea checkouts sin lock. El test
  `tests/test_checkout_creators.py` fija los módulos que llaman a los seis creadores
  (`task_checkout`, `subtask_checkout`, `detached_checkout` y sus `_in_thread`): un llamador
  nuevo lo rompe y obliga a trazarlo a un RunLock y listarlo aquí. Fija los sitios de
  llamada; no prueba el lock.
- **Nada lee el checkout de una tarea fusionada:** `_close_document` lee el documento y el
  pull request; `board_sync`, `close_issues` y `reflect_run` no leen checkouts de tareas.
- **Largo de la ronda:** el barrido suma como mucho `SWEEP_WALL_S` más la remoción de una
  tarea, entre `beat("start")` y `beat("end")`, muy por debajo de la gracia de 15 minutos de
  `rollback_due`.

**Riesgos aceptados:** se pierden los archivos sin seguimiento y los commits solo en
cabeza separada de un checkout quitado; se pisa la evidencia de un lock muerto de un issue
cerrado (el barrido lo toma); la latencia de un merge a mano es hasta `OPEN_TTL_ROUNDS` más
un ciclo del cursor; la latencia al fusionar está en la ranura exenta; una ronda retenida
sin el volumen del producto nunca barre (GH-865), y un volumen lleno de worktrees de tareas cerradas sigue retenido hasta que el
dueño decida por el issue de seguimiento (que no se abre si la lectura acotada de issues
abiertos pudo quedar cortada); reiniciar el poller pierde la memoria; una ronda de más de
2 × `interval_s` saca al poller de `expected_pollers`, lo que nunca provoca una reversa.

**GH-865 (2026-11-16): una ronda retenida por el volumen del producto barre.** La
ronda retenida no barría, y un volumen del producto lleno de worktrees de tareas cerradas
quedaba retenido por lo mismo que el barrido liberaría: un bloqueo mutuo. Ahora la ronda
barre cuando `rules.sweeps_when_held(held)` es verdadero, es decir, cuando el volumen del
producto está entre los retenidos; es lo único que lo decide, y `run_once` no compara
nombres de volumen. No se exige «solo el producto»: en la máquina del dueño el scratch
(`~/.cache`) y `<producto>/.agentic` comparten sistema de archivos, así que toda retención
del producto es también del scratch y esa lectura literal nunca se cumpliría. El barrido no
lanza procesos ni escribe en el scratch ni en `/tmp`, y `busy` sigue siendo el
`registry.live()` fresco de después de `execute`. En las demás rondas retenidas la línea
`agentic: poll: worktrees: not swept while held` se dice como antes; en la que barre no se
dice. Con el disco lleno, un `OSError` con `ENOSPC` o `EDQUOT` es `no_space` (TTL 1): el
barrido detiene la ronda, dice `agentic: sweep: GH-N: no space: …` una vez por proceso y
rebobina el cursor a esa tarea; cualquier otro `OSError` sigue siendo `removal_failed`. Y el
registro del lock de ejecución se escribe de forma atómica (archivo temporal en `runs_dir` y
`os.replace`, con el modo que daba `write_text`): un `ENOSPC` a mitad de la escritura deja el
registro anterior o ninguno, nunca un `.lock` truncado que rompería todo `read()` posterior.

## Adenda GH-1553: el barrido conserva todo lo que se podría perder

Esta adenda **reemplaza el riesgo aceptado** de la adenda GH-824 de perder los archivos sin
seguimiento y los commits solo en cabeza separada de un checkout quitado. Ahora cualquiera de
los dos deja la tarea entera.

- **Archivos sin seguimiento:** `is_clean` corre `git status --porcelain
  --untracked-files=normal`, así `status.showUntrackedFiles=no` no puede esconderlos. Los
  ignorados (`.venv`, artefactos) no cuentan. Los chequeos de entrega y de retoma que usan
  `is_clean` también pasan a verlos bajo esa configuración.
- **Commits en ninguna ref:** `head_on_a_ref` corre `git for-each-ref --contains HEAD
  --count=1` sobre `refs/heads`, `refs/remotes` y `refs/tags`. No cuentan `refs/stash`, las
  refs por worktree (`refs/worktree`, `refs/bisect`, `refs/rewritten`) ni las
  `refs/agentic/*` del sistema: son temporales o desaparecen con el checkout.
- **Exención de los descartables:** `merge-GH-N` y `slice-GH-N` están exentos solo de la
  regla de las refs, porque su commit de merge se hace para tirarse. Sus cambios sin
  commitear sí los retienen. Lo decide `domain/worktree_sweep.py`.
- **Qué se registra:** se juzga la lista tomada bajo el lock, y se registra como quitado solo
  lo que una lista posterior ya no muestra, una línea por checkout.

**Riesgo aceptado nuevo:** un proceso matado entre una remoción y el registro que la sigue
(`_record`) pierde las líneas de remoción de esa única tarea.

## Adenda GH-1554: una tarea partida se barre sin preguntar a GitHub

Una tarea `split` mantiene su issue abierto hasta que aterrizan todas sus partes, así que
sus checkouts quedaban en disco aunque nadie los fuera a usar. Esto amplía la adenda GH-824,
que solo juzgaba issues CLOSED.

- **Razón `split`:** `domain/worktree_sweep.py:eligibility` responde `split`, `closed` o
  nada a partir del estado del documento y el del issue; reemplaza a `verdict`. Las reglas
  que retienen un checkout no cambian.
- **Se lee del documento, dos veces:** `TaskDocuments.status` antes de decidir y otra vez
  con el lock de la tarea tomado (`application/worktree_sweep.py:_task`). Si la tarea dejó de
  estar `split`, se deja esa ronda, sin memo. Un documento ilegible responde `None` y decide
  el issue: nunca termina la ronda. La línea de cada checkout quitado dice la razón leída
  bajo el lock.
- **Una lectura de issue fallida detiene solo las lecturas de GitHub:** tras un
  `TrackerCallFailed` las tareas `split` que siguen en la ronda se barren igual; las demás se
  saltan sin memo. Los 30 s y el disco lleno (`no_space`) siguen cortando la ronda.
- **Costo:** una tarea `split` ocupa uno de los 10 lugares de la ronda, y una cerrada suma
  una lectura local del documento bajo el lock.

## Gate result

**Pasó.** `uv run pytest -m llm tests/llm/test_role_process_mark.py -v -s`, con el CLI
`claude_agent_sdk._cli_version.__cli_version__` = `2.1.281`, el SDK en `0.2.159` (el pin del
proyecto es `claude-agent-sdk>=0.2.159`), modelo `claude-sonnet-5-5` y un costo de
USD 0,009835.

Dos hallazgos que cambiaron el test respecto del encargo:

- **El pid del resultado de Bash no es el del `sleep`.** El tool Bash del CLI corre un
  trabajo en segundo plano como líder de grupo, así que `setsid` hace fork y `$!` es el
  envoltorio, que muere enseguida (en la salida de abajo, `1394978` el eco y `1394980` el
  `sleep`). El test toma el pid del resultado solo como prueba de que la llamada ocurrió, y
  encuentra el sobreviviente por su marca y su comando, que es como lo encuentra el reaper.
- **El propio CLI lleva la marca** (`options.env` es su entorno), así que un reap con el
  alcance del intento lo alcanza si aún no salió: el test lo hace después de cerrar el stream,
  que es cuando lo hace el runner. Un reap en mitad del stream mató al CLI (exit 143).

Y el `sleep` sobrevivió al cierre del stream: la fuga es real y el reaper la recoge.

```
CLI version: 2.1.281
SDK version: 0.2.159
Bash calls: {'toolu_01B1REtpdqatfGcrXH9ZMD8Q': 'setsid nohup sleep 300 >/dev/null 2>&1 & echo $!'}
Bash results: {'toolu_01B1REtpdqatfGcrXH9ZMD8Q': '1394978', 'toolu_01VgeLUWkN5LV3JeD7es89ea': 'Structured output provided successfully'}
pid echoed by the Bash result: [1394978]
marked processes at tool-result time: {1394218: '/home/zeta/dev/repos/agentic-system/.agentic/worktrees/GH-282.reaper/.venv/lib/python3.13/site-packages/claude_agent_sdk', 1394980: 'sleep 300'}
marked processes when the stream closed: {1394980: 'sleep 300'}
reaped: ({'pid': 1394980, 'command': 'sleep 300', 'outcome': 'term'},)
cost_usd: 0.009835
PASSED
============================== 1 passed in 5.91s ===============================
```
