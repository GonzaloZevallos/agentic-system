---
status: accepted
date: 2026-10-16
---

# Toda llamada a `gh` tiene un límite de tiempo

El 2026-10-16 (~11:47Z) los dos pollers dejaron de escribir durante ~37 minutos. Cada uno
tenía un hijo `gh` colgado (`gh issue view 229 …` y `gh pr list --state all …`), dormido
en `poll_schedule_timeout`. Las llamadas de `GhTracker._gh`, `GhInbox.task` y
`GhInbox.open_issues` no pasaban `timeout=`: una lectura colgada bloqueaba la ronda para
siempre, con el flock del registro tomado y sin una línea en el journal.

## Decisión

- **Un solo ejecutor.** `adapters/github/run.py` es el único lugar que arranca `gh`.
  `run_gh(run, args, …)` llama a la `run` inyectada con los mismos argumentos de siempre
  (sin timeout), traduce `FileNotFoundError` y `CalledProcessError` al mismo `ValueError`
  de cada llamador, byte por byte, y traduce `TimeoutExpired` en `TrackerTimedOut` tras
  escribir exactamente una línea por expiración: `agentic: gh <args[0]> <args[1]> timed
  out after <N> s; this read fails and the next round retries`. La línea nombra la llamada
  y el límite, nunca stderr ni contenido del issue.
- **Drenaje acotado.** `bounded_run` (el `run` por defecto de `GhTracker` y `GhInbox`) lanza
  `Popen(start_new_session=True, stdin=DEVNULL)` y espera con `communicate(timeout=…)`. Si
  expira: `killpg(SIGKILL)` y `communicate(timeout=GH_DRAIN_S)`. Si el drenaje también
  expira (algo que salió del grupo retiene los pipes) cierra ambos pipes,
  `wait(timeout=GH_DRAIN_S)` y re-lanza el `TimeoutExpired` original. No escribe nada. Fuera
  de la expiración mantiene el contrato de `subprocess.run`. Es la forma de
  `Workspace._fetch` y `ShellCommands.run`, que conservan su copia.
- **`TrackerTimedOut(ValueError)`, declarada en `application/ports.py`.** Es un
  `ValueError` para que los manejadores que ya tratan una lectura ilegible como inocua la
  absorban sin edición (`_blocked`, `gather_closes`, `assess_merge`, reflect,
  `landing_plan`, `landing`/`merge`, `deliver`). Vive en el puerto para que `application/`
  y `cli.py` la nombren sin importar un adaptador.
- **Cláusulas estrechadas.** `issue_state` re-lanza `TrackerTimedOut` antes del fallback de
  "`gh` viejo sin `blockedBy`": un timeout nunca se lee como `gh` viejo ni da
  `blocked_by=None`. `GhTracker.merge`, paso `pr merge`: un `TrackerTimedOut` es
  `MergeCallFailed("gh_unreadable")`, nunca `gh_rejected`; no hay valor nuevo de
  `MergeFailure`. Un merge que expira pero sí ocurrió sigue el camino existente: la
  relectura de `merge.py` lo encuentra `MERGED`, conserva `auto_merge_head` y `close` lo
  clasifica `auto_merged`; `--match-head-commit` hace seguro el reintento.
- **El poller.** En `cli._poll`, `except TrackerTimedOut` imprime `agentic: poll: round
  ended early: …` y el `sleep` corre igual; cualquier otra excepción escapa como hoy. En
  `poll._spawn_resume`, el comentario posterior al spawn atrapa solo `TrackerTimedOut`,
  agrega `… -> comment timed out` y sigue esperando el registro.
- **Constantes.** `GH_TIMEOUT_S = 60` y `GH_DRAIN_S = 2`, declaradas, no medidas; sin campo
  de `Configuration` ni variable `AGENTIC_*`, como `FETCH_TIMEOUT_S`.

## Enmienda a ADR-0034

ADR-0034 dice que "`GhInbox` conserva su `subprocess.run` inline … quedan distintos hasta
que otra tarea los unifique". Esta tarea los unifica: `GhInbox.task` y `open_issues`
pasan por `run_gh` y su `run` por defecto es `bounded_run`. No se edita ADR-0034.

## Consecuencias

- §7: ninguna señal se agrega, mueve ni renombra; ningún prompt cambia. La salida nueva son
  tres líneas de log por stdout.
- §8: el costo baja. Una llamada colgada retenía el flock sin límite; ahora cuesta a lo sumo
  `GH_TIMEOUT_S + 2×GH_DRAIN_S` = 64 s. La retención máxima en una ronda es el número de
  llamadas `gh` de `gather_launches` y `gather_merges` × 64 s; escala con los candidatos
  abiertos, no con el tamaño de los datos.

## Riesgos conocidos

- `escalate_persisted_limits` guarda la escalación y luego llama a `gh label`/`comment`: un
  timeout deja el documento escalado sin etiqueta ni comentario, el mismo medio estado que
  deja hoy cualquier fallo de `gh`.
- Un proceso que `gh` arrancó y salió del grupo (`setsid`, un daemon de credenciales) no se
  reapea: solo se acota la espera por él.
- Un paso de `landing_fix` que expira no se reintenta para esa cabeza (ADR-0048 ya lo
  registra para cualquier fallo de `gh`).
- 60 s está declarado, no medido: si un incidente real muestra que es largo, es una
  constante.

## Enmienda 2026-10-20 (GH-290): un `gh` que no llega a GitHub termina una ronda, no el poller

Incidente: tras un reinicio, antes de que subiera la red, el poller de apostrophe salió con
estado 1 cuatro veces seguidas por `ValueError: gh issue view failed: error connecting to
api.github.com`. systemd lo levantó, pero cada caída pierde el estado en memoria y la
tormenta de reinicios esconde los fallos reales del journal.

### Decisión

- **La clasificación vive en `run_gh`** (`adapters/github/run.py`), el único lugar que ve el
  código de salida y el stderr de `gh`. La ronda del poller, en `application/`, solo ve un
  `ValueError` ya compuesto y no puede clasificar.
- **Familia de excepciones** (`application/ports.py`): base nueva `TrackerCallFailed(ValueError)`;
  `TrackerTimedOut` pasa a ser su subclase sin cambiar nombre, módulo ni ascendencia
  `ValueError`; `TrackerUnreachable(TrackerCallFailed)` es nueva. Todo `except ValueError`
  existente absorbe ambas sin cambios. Los que terminan una ronda nombran la base.
- **Reconocimiento.** La constante `GH_UNREACHABLE_MARKERS = ("error connecting to",)` en
  `run.py`, comparada sin distinguir mayúsculas con el stderr. El código de salida 4
  (autenticación) nunca se clasifica como inalcanzable. Todo lo que no coincide sigue siendo
  el `ValueError` plano con el `failed(stderr)` de cada llamador, byte por byte.
- **Línea de log.** Una sola, por `log`: `agentic: gh <args[0]> <args[1]> could not reach
  GitHub (<marcador>); this read fails and the next round retries`. Nunca contiene stderr.
- **Capturado** con el `gh` fijado (2.100.0), salida 1: `GH_HOST=nonexistent.invalid gh api /`
  imprime `error connecting to nonexistent.invalid` y `check your internet connection or
  https://githubstatus.com`. Es la misma forma que la del incidente con `api.github.com`.
- **Quién atrapa.** `cli._poll` y `poll._spawn_resume` atrapan `TrackerCallFailed` (la línea
  del segundo es `-> comment timed out` para un timeout, sin cambios, y `-> comment failed:
  <exc>` para el inalcanzable). `GhTracker.issue_state` re-lanza `TrackerCallFailed` antes
  del fallback de "`gh` viejo". `merge.py` atrapa `TrackerUnreachable` antes de
  `MergeCallFailed` y `ValueError`.

### Excepción declarada a ADR-0029 y a la sexta enmienda de ADR-0004

Esto compara texto de `gh` para clasificar, lo que ADR-0029 prohíbe. Se acepta porque es el
transporte de una lectura del sistema, no una razón de fallo de un rol; porque falla hacia
lo ruidoso (un fallo sin marcador sigue matando al poller, como hoy); porque ocurre en un
solo lugar (`GH_UNREACHABLE_MARKERS`, y ningún otro módulo compara texto de `gh`); y porque
un marcador exige un fixture capturado del `gh` fijado: uno que falta cuesta un reinicio,
uno de más esconde un error real.

### `merge`: lo que cambia y lo que no se puede saber

- Un fallo de conexión en `repo view` (una lectura, antes de cualquier cambio) se propaga
  como `TrackerUnreachable`. `merge.py` retira la intención (`auto_merge_head: ""`), no
  escribe `merge_failures`, no comenta, y devuelve `stopped/unreachable`. Antes registraba
  `gh_unreadable` y una llamada contada; ahora no registra nada.
- Un fallo de conexión en `pr merge` (la única escritura) antes era `gh_rejected` con el
  consejo de protección de rama; ahora es `gh_unreadable`, contado contra `MERGE_CALLS_MAX`.
  Una caída en el paso de escritura gasta una de las tres llamadas de la cabeza: es el
  precio de no confundir una respuesta perdida con "no se mergeó".
- Solo `merge` distingue "no se hizo nada" de "quizá se hizo"; ningún otro código trata
  `TrackerUnreachable` como prueba de que una escritura (merge, comentario, cierre,
  etiqueta) no ocurrió.

### Frontera: dónde termina la ronda y dónde no

Una falla de conectividad termina la ronda solo donde ningún handler de `ValueError` queda
por encima de la llamada. Esos handlers no se editan y la línea de `run_gh` igual deja el
registro cuando uno la absorbe: `_blocked`, `gather_closes`, `assess_merge`, reflect,
`landing_plan` y `deliver`.

Llamadas `gh` de `run_once` sin handler de `ValueError` por encima (terminan la ronda):
`tracker.queue()` en `gather_launches`; `tracker.timestamped_comments` en `gather_resumes` y
en `gather_retakes`; `tracker.label` y `tracker.comment` en `escalate_persisted_limits`; las
lecturas de `GhInbox` fuera de `_blocked`.

### Riesgos conocidos

- **Un solo marcador.** Una frase de conectividad de `gh` que no hayamos visto sigue
  causando un reinicio (el statu quo). El marcador puede cubrir también casos `net.Error` de
  la fase de respuesta; el diseño no depende de eso porque el paso de escritura se trata
  como ambiguo.
- **Llamadas de red que no son `gh`.** `git fetch` en `upstream()` ya se vuelve una nota, y
  `fetch_commit` (sondeo de ADR y `gather_merges`) devuelve `False` o cae en `except
  GitError`. `push` y `ls-remote` no se alcanzan desde `run_once`: pertenecen a los hijos de
  entrega. Ninguna llamada de red que no sea `gh` queda sin absorber en la ronda.
- **Disciplina de marcadores.** Un marcador futuro necesita un stderr capturado del `gh`
  fijado.
- `escalate_persisted_limits` conserva su medio estado (documento escalado sin etiqueta ni
  comentario) si el fallo ocurre entre medio, como ya registra este ADR.

### Consecuencias

- §7: ninguna señal, etiqueta, atributo, clave de documento, valor de `MergeFailure` o
  `FailureReason`, ni prompt, se agrega, mueve ni renombra; la salida nueva son líneas por
  stdout.
- §8: nada nuevo se vuelve alcanzable. El costo por ronda no cambia; una caída de red
  cuesta una ronda fallida en lugar de un reinicio del proceso.

## Adenda (GH-389): reintentos acotados y opt-in

La corrida de GH-374 murió con un 502 de `gh issue comment`. Las reglas de arriba (falla
rápida, la próxima ronda reintenta) siguen siendo las del poller; los procesos que **son
dueños de una tarea** pueden pedir reintentos.

- **Opt-in.** `run_gh(..., retry: GhRetry | None = None)`. Sin política, todo es byte a byte
  lo de arriba: mismas excepciones, mismas líneas de `log`. Solo `run`/`resume` (tope de
  espera `GH_RATE_WAIT_MAX_S = 900`) y los hijos `merge`/`land` (`GH_EXEMPT_WAIT_MAX_S = 60`,
  para no retener el carril de las corridas exentas del tope) construyen el puerto con
  política (`default_ports(..., gh_retry=...)`). Poller, `inbox`, `close`, `system_repo()` y
  el resto de los verbos no cambian.
- **Qué se reintenta.** Hasta 3 llamadas con espera de 2 y 8 s (la tabla llega a 30 s si
  `attempts` sube): `GH_TRANSIENT_MARKERS` (hoy solo el 502 capturado del log de GH-374),
  `error connecting to`, el límite de tasa primario y, solo en lecturas, `TimeoutExpired`.
  El exit 4 nunca. Un stderr desconocido falla de inmediato.
- **Límite de tasa.** El reset sale de `gh api rate_limit`, llamado sin política: el mayor
  `reset` entre los recursos con `remaining == 0`. Si no se puede leer, backoff. Una espera
  mayor que el tope lanza `TrackerRateLimited` sin dormir.
- **Espera.** `sleep` y `now` se inyectan; se duerme en rebanadas de 1 s y se mira el
  `StopFlag` entre ellas: una bandera puesta corta la espera y relanza el tipo original.
- **Agotado.** `TrackerTransient`, `TrackerUnreachable`, `TrackerTimedOut` o
  `TrackerRateLimited` (todos `TrackerCallFailed`); con política, el rechazo de `gh` es
  `TrackerRefused(ValueError)`. Los mensajes nombran la llamada y la cota, nunca el stderr.
- **Qué escrituras.** Se reintentan lecturas, `comment`, `comment_on_issue`, `label`,
  `unlabel`, `ensure_label` y `update_pull_request_body`; **nunca** `open_issue`,
  `open_pull_request`, `merge`, `close_*` ni `rerun_failed_ci`. Queda aceptado que un
  comentario se duplique si el 502 llegó después de que se aplicó.
- **Estado HTTP (GH-438).** El tablero de apostrophe recibía un 502 por mutaciones de ~125
  alias. `http_status(stderr) -> int | None` lee el estado que imprime `gh` en tres formas:
  `gh: HTTP nnn` y `gh: <mensaje> (HTTP nnn)` (fuente del `gh` fijado,
  `pkg/cmd/api/api.go`: `serverError = fmt.Sprintf("HTTP %d", resp.StatusCode)`), la captura
  `gh: Not Found (HTTP 404)` de gh 2.100.0, y el `non-200 OK status code: 502` de GH-374.
  Son tres dígitos exactos; cualquier otro texto no es un estado y falla de inmediato.
  (GH-1517 agrega una cuarta forma: [adenda GH-1517](#adenda-gh-1517).)
- **502, 503 y 504 se reintentan.** `GH_TRANSIENT_STATUSES = {502, 503, 504}`: un gateway que
  falla, no una respuesta a la pregunta. Con esto `GhTracker` y todo llamador con política
  reintentan también 503 y 504; sin política nada cambia. 503 y 504 salen de la fuente
  citada, no de una falla capturada; si `gh` cambia su texto, no se reintenta (el lado
  seguro). `GH_TRANSIENT_MARKERS` se conserva. (GH-1517 suma el 500:
  [adenda GH-1517](#adenda-gh-1517).)
- **Sufijo `(HTTP nnn)`.** Cuando hay estado, el mensaje de rechazo (también el
  `ValueError` sin política) y el de agotamiento terminan en ` (HTTP nnn)`, y la excepción lo
  trae en `status` (`TrackerRefused` y todo `TrackerCallFailed`; `None` por defecto). Nada
  más de lo que imprimió `gh` se agrega.

## Adenda (GH-989): una espera de límite de tasa agotada pausa la tarea en vez de fallar

El mecanismo es el de la adenda de GH-381 del ADR-0039 (una pausa externa que el poller retoma
sola, sin `needs-human`), reutilizado para el límite de tasa de GitHub: cuando un nodo recibe
`TrackerRateLimited` tras agotar la espera, la tarea queda pausada con el motivo
`github_rate_limit` (`rate_limit.rate_limit_pause_patch`, que arma
`run_role.rate_limit_paused`) en lugar de escalar. `GH_RATE_WAIT_MAX_S` (`adapters/github/run.py`, 900 s) no cambia: sigue siendo
la cota de una espera dentro de una llamada; la de 12 h (`rate_limit.RATE_LIMIT_WAIT_MAX`) es la
de la pausa entera y es de otra capa.

Nodos que convierten `TrackerRateLimited` en esa pausa (la columna «antes» sale de
`git show 454fd9d2`):

| Nodo | Antes | Después |
|---|---|---|
| `deliver._undelivered` | escalado de clase `system_delivery` con causa `delivery_transient` (`rules.escalation`, pues `deliver._transient` lee `TrackerCallFailed`) | `run_role.rate_limit_paused`: pausa `github_rate_limit`, sin `needs-human` ni comentario (`rate_limit.tracker_silent`) |
| `run_role`, armado del prompt (`except (ValueError, OSError)`) | fallo de rol: `escalation(PromptFailure(...))`, por ser `TrackerRateLimited` un `ValueError` | `run_role.rate_limit_paused` |
| `run_role`, `_attempt` (validación del esquema y `check`) | fallo de rol por validación, también por ser un `ValueError` | se relanza (`except TrackerRateLimited: raise`) y lo toma el manejador de abajo |
| `run_role`, nodos de corrida (tras `except Escalating`) | sin manejador: la excepción salía de `run_role` | `run_role.rate_limit_paused` |

Otros nodos que GH-989 tocó sin convertir esa excepción:

- `escalate`: guarda solo el documento cuando `rate_limit.tracker_silent` es verdadero.
- `resume`: con `by_poller`, `rules.resumed` conserva `rate_limit_paused_at` y
  `rate_limit_noticed_at`; sin él los borra.
- `deliver` al cerrar: `rate_limit.cleared_on_close` borra ambos instantes si la invocación no
  terminó en una pausa de este tipo.

| Nodo | Sin cambio: fin de ronda |
|---|---|
| `poll`, `split_sweep.ROUND_STOPPERS`, el adaptador del tablero (`board`) e `issue_listing` | `TrackerRateLimited` sigue terminando la ronda, no la tarea |

La tabla de nodos puede envejecer si otro nodo empieza a convertir `TrackerRateLimited`: se
completa en la misma tarea que lo haga.

## Adenda (GH-990): cada intento de `gh` se cuenta por clase

- Todo arranque de `gh` ocurre en `adapters/github/run.py`, por `run_gh` o por `stream_gh`
  (la lectura en flujo de `bounded_stream`, con `gh` antepuesto dentro de `run.py`).
- Cada intento se cuenta por clase (`issue_list`, `issue_view`, `pr_list`, `pr_view`, `api`,
  `other`; `domain/gh_calls.kind_of`, que lee solo los dos primeros argumentos) a través del
  puerto `GhCallLog`. Se cuenta el intento de lanzar `gh`, antes de que el proceso arranque,
  no una petición a GitHub; un `gh` ausente también cuenta, y un turno de escritura rechazado
  o detenido no cuenta, porque `gh` no se lanza. La sonda `gh api rate_limit` cuenta como
  `api`. Sin registro (`calls=None`) nada cambia.
- Una lectura en flujo mantiene stderr cerrado (`DEVNULL`), así que clasificarla como limitada
  por tasa queda para la parte que haga esperar a una lectura de log.
- Hasta la parte 2 de GH-990, `ci_logs` sigue llamando a `bounded_stream` directamente y
  ningún llamador pasa todavía el registro, así que en producción el contador no ve nada.
- `tests/test_architecture.py::test_nothing_in_the_github_adapter_starts_a_process_outside_run_py`
  hace cumplir que solo `run.py` arranca `gh`.

## Adenda (GH-1157): el límite de tasa sin política y el vigilante compartido

Cada afirmación nombra el archivo y el símbolo que la sostiene; ninguna cita un número de
línea.

- **Sin política, el límite primario es `TrackerRateLimited`.** En
  `agentic/core/process/adapters/github/run.py`, `run_gh` toma la rama `retry is None` con
  `kind == "rate_limited"`, marca el latch y lanza `TrackerRateLimited`; la clase la decide
  `_retryable_kind`, solo por el texto de stderr (`GH_RATE_LIMIT_MARKERS`).
- **El literal de GraphQL ahora se reintenta bajo las políticas.** `GH_RATE_LIMIT_MARKERS`
  incluye `"api rate limit already exceeded"`, así que `_retryable_kind` lo clasifica como
  `rate_limited` y, con política, `_retry_wait` espera hasta el reset que da
  `_rate_limit_reset`. En un cuerpo 200 sin texto de `gh`, lo detectan `graphql_rate_limited`
  (`run.py`) y `GhBoard._send` (`adapters/github/board.py`), que marca el latch y lanza
  `TrackerRateLimited`.
- **Las cotas no cambian.** `GH_RATE_WAIT_MAX_S` (900 s) y `GH_EXEMPT_WAIT_MAX_S` (60 s) en
  `run.py`; `BOARD_WRITE_WAIT_MAX_S` (30 s) en `board.py`.
- **Una sola lectura de `gh api rate_limit`.** `read_rate_limit_document` (`run.py`) es el único
  lugar que la lanza, con `latch=None` y `access=None`: la lectura del límite nunca marca un
  latch. `parse_rate_limit` (`run.py`) la convierte en `RateLimitReading`
  (`agentic/core/process/domain/rate_limit_wait.py`) y `_rate_limit_reset` la usa para el reset.
  `GhTracker.rate_limit` (`adapters/github/tracker.py`) es la misma lectura, sin reintento y sin
  turno de escritura. `GhIssueListing.rate_limit`
  (`agentic/core/measurement/adapters/github/issue_listing.py`) recibe esa lectura inyectada:
  `backfill_listing` (`agentic/composition.py`) la arma con `read_rate_limit_document`.
  `tests/test_rate_limit_reader.py` hace cumplir que no haya otro lanzador, sin excepciones.
- **El vigilante.** `RateLimitWatch` (`application/ports.py`) tiene `take` y `reading`;
  `GhRateLimitWatch` (`adapters/github/rate_limit_watch.py`) los apoya en un
  `RateLimitLatch` y en un lector de un solo método. `poll_wiring` (`agentic/composition.py`)
  comparte un latch entre el tracker, el inbox y el tablero del producto y el vigilante.

### Sitios que cambian de resultado

Lo que fija `tests/test_rate_limit_sites.py`: ante `TrackerRateLimited` cada sitio termina igual
que ante `TrackerUnreachable`. El antes es el mismo para todos los sitios: sin política, el límite
llegaba como un `ValueError` común y el sitio no lo distinguía de un fallo cualquiera. La tabla
da solo el después, que es lo que cada sitio hace ahora.

| Sitio | Después |
|---|---|
| `worktree_sweep.sweep` (`application/worktree_sweep.py`) | corta las lecturas de la ronda; la memoria queda `read_failed` |
| `poll.read_open_refs` (`application/poll.py`) | imprime `(TrackerCallFailed)` y no devuelve referencias |
| `split_sweep.ROUND_STOPPERS` (`application/split_sweep.py`) | terminan la ronda, no un padre |
| `board_sync.mirror` (`application/board_sync.py`) | descansa y no escribe nada |
| notas del tracker, `tracker_failures` (`GhTracker.note`, `tracker_failure_class` en `application/ports.py`) | registran la clase `rate_limited` |
| `issue_listing` (`GhIssueListing`, `core/measurement/adapters/github/issue_listing.py`) | la causa de página es `rate_limited` (`_CAUSES`) |

### Riesgos conocidos

- El límite secundario no tiene marcador ni literal capturado (ver el comentario de
  `GH_TRANSIENT_MARKERS` en `run.py`), así que un 403 secundario sigue siendo un rechazo
  inmediato, no un `TrackerRateLimited`.
- El latch del poller queda marcado sin lector: `poll_wiring` construye el vigilante pero
  ningún código llama a `RateLimitWatch.take` todavía. La marca dura lo que el proceso hasta
  la parte que lo consuma.

## Adenda (GH-988): el poller espera dentro de su lazo

El poller consume el vigilante de la adenda GH-1157 y espera a que GitHub levante el límite
sin salir del proceso. Reemplaza el salto de rondas de GH-1214 (su local, sus dos funciones puras
de `rate_limit.py` y su línea de salto): queda un solo
mecanismo en `_poll`.

- **El poller espera dentro de su lazo.** Una ronda es limitada si terminó en
  `TrackerRateLimited` o si `watch.take()` dice, después de ella, que una llamada tragada
  tocó el límite. Entonces `rate_limit_wait.advance` fija una `RateWait(until, consecutive)`.
  El fin sale de la primera rama que aplica: un recurso `core` o `graphql` de la lectura con
  `remaining == 0` (su `reset` mayor), el `resets_at` que dijo la excepción, o el retroceso
  `min(60 * 2**consecutive, 900)`; las dos primeras suman `rate_limit.reset_offset`, y todas
  topan en 3600 s. Una lectura sin ningún recurso en cero nunca es "sin límite". `consecutive`
  sube solo en el retroceso y vuelve a 0 con la primera ronda limpia. Una línea por espera:
  `agentic: poll: GitHub rate limit; waiting <S> s until the reset`.
- **Los latidos y el re-exec siguen.** Mientras espera, cada vuelta corre `_reexec`, escribe
  `start` y `end` y duerme `interval_s`; no corre `upstream()`, ni `run_once`, ni el paso del
  presupuesto, así que no lanza, retoma, reanuda, mergea ni aterriza. La primera ronda corre
  en la primera vuelta en o después de `until`. El latch se descarta al empezar la espera y
  antes de la primera ronda posterior: una marca durante la espera no la extiende ni sube
  `consecutive`.
- **La espera sobrevive a un re-exec de stage0.** `_reexec_plan` pasa la espera en curso a
  `reexec_env` como `AGENTIC_RATE_WAIT` (`rate_limit_wait.encode`), y lo primero que hace
  `_poll`, antes de `--detach`, del lock y de cualquier spawn, es sacar la variable de
  `os.environ` y decodificarla (`decode` nunca falla: vacío, ilegible, no finito, negativo o
  con `until` pasado o mayor que ahora + 3600 es "sin espera"), de modo que ningún hijo la
  hereda. La variable no está en `REEXEC_PATH_VARS`.
- **Una espera perdida cuesta una ronda.** Si el proceso muere, la espera se pierde con él: la
  ronda siguiente toca el límite otra vez y la rehace.

### Cambios observables intencionales

1. Un límite sin lectura en cero y sin reset declarado ahora espera 60 a 900 s (retroceso);
   antes el salto no se activaba y cada ronda volvía a golpear a GitHub.
2. La línea de salto, que salía en cada vuelta saltada, se reemplaza por una línea por
   espera.
3. El tope de la espera del lazo es 3600 s en vez de `RATE_LIMIT_WAIT_MAX` (12 h), que queda
   para las pausas de tareas.

El latch ya tiene lector: el riesgo "el latch queda marcado sin lector" de la adenda GH-1157
deja de valer.

## Adenda (GH-1517)

- **Qué se reintenta.** `GH_TRANSIENT_STATUSES = {500, 502, 503, 504}`. El 500 entra porque es
  una falla del servidor y no una respuesta sobre el pedido. No hay una falla capturada: sale
  de las formas de la fuente. El reintento cubre las lecturas y las escrituras con política,
  con el mismo riesgo de duplicado que ya se aceptó para el 502. `_gh` no reintenta nunca.
- **Formas que lee `http_status`.** `gh: HTTP nnn`, `(HTTP nnn)`, `non-200 OK status code: nnn`
  y la forma pelada `HTTP nnn` seguida de `:` o ` (http`, leída solo al principio de una
  línea. La pelada sale de la fuente, no de una captura: go-gh v2.16.0 (el de gh 2.100.0),
  `pkg/api/errors.go`, `HTTPError.Error()`, que gh imprime sin prefijo
  (`internal/ghcmd/cmd.go`, `printError`).
- **Consecuencia.** Las fallas en la forma pelada, 4xx incluidos, ahora tienen estado y el
  sufijo ` (HTTP nnn)`. Los 4xx no se reintentan.

Qué clase de merge produce un 5xx está en ADR-0045,
[adenda GH-1517](0045-el-poller-mergea-solo-lo-aprobado-y-verde.md#adenda-2026-12-24-un-5xx-de-github-al-mergear-es-gh_transient-gh-1517).
