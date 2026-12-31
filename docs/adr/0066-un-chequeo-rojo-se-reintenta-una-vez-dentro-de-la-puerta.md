---
status: accepted
date: 2026-10-26
---

# Un chequeo rojo se reintenta una vez dentro de la puerta; si pasa al reintento es un flake

GH-360. Un chequeo rojo rechazaba la entrega y el Developer solía volver a entregar el mismo
código, con lo que la puerta corría todo otra vez. En apostrophe, 164 rechazos fueron
seguidos de una re-entrega sin commit de por medio (63,2 h de puerta); en 112 la re-entrega
idéntica pasó (43,8 h). Medido el 2026-10-26 sobre las tareas iniciadas desde el 2026-10-12.

## Decisión

Un chequeo rojo se reintenta una vez dentro de la puerta, antes de que ésta decida.
`domain/presubmit.flake_verdict(primera, reintento)` es la única función que decide, y
devuelve `pass` (verde a la primera, sin reintento), `flake` (rojo y luego verde) o `fail`
(rojo dos veces). Ninguna puerta decide esto por su cuenta.

- **Cuándo se reintenta.** Todo chequeo rojo, salvo que haya agotado su tiempo: una fila
  `timed_out` no deja señal de qué pruebas fallaron y reintentarla duplicaría una espera de
  25 minutos. A lo sumo un reintento por chequeo y por llamada de la puerta; una fila de
  reintento nunca se reintenta. Sólo reintenta la última fila del chequeo (la forma completa
  tras una afectada fallida, o la fila sin plan), nunca una fila de forma afectada.
- **Qué comando.** La puerta de entrega reintenta con la forma que el producto declara
  (`rerun_checks.<chequeo>.command`) sólo si la primera fila es un fallo sin tiempo agotado y
  `failed_ids` leyó al menos un id; si no, con el comando completo del chequeo. La puerta de
  merge (`merge.run_checks` y el corte de aterrizaje) y `full_checks` reintentan siempre el
  comando completo, nunca la forma: sólo una corrida completa cubre la suite.
- **La clave del stack.** `rerun_checks: {<chequeo>: {command, test_id}}`, opcional, leída
  en la base de la tarea (el Developer de la tarea no puede cambiar el patrón que lo juzga).
  El parser (`knowledge/domain/stack.py`) y el preflight rechazan: un nombre que no es un
  chequeo declarado; `command` sin `test_id` o al revés; un `test_id` que no compila, que no
  tiene exactamente un grupo, de más de 200 caracteres, con un grupo cuantificado que contiene
  un cuantificador, o con una alternancia dentro de un grupo cuantificado (estructural, sobre
  el árbol de `re._parser`); y cualquier entrada en un producto sin `delivery_checks`, porque
  el chequeo completo de la tarea (ADR-0064) garantiza una corrida completa sobre la cabeza
  integrada antes del pull request, la mergee quien la mergee y haya CI o no. La forma no debe
  parar antes de tiempo (`-x`, `--maxfail`, `maxFailures`); el producto elige qué hace una caché
  vacía (`--lfnf=none`).
- **Las filas.** Una fila de reintento lleva `rerun: true`, va justo tras la primera en
  `results` y tiene su propia duración. `final_results` sigue decidiendo por la última fila
  por nombre, así que un flake pasa. `_store_passes` salta toda fila con `rerun`: el primer
  intento falló, así que de ese chequeo no se guarda nada (ADR-0065 queda intacto). Una fila
  con tiempo agotado registra `timed_out: true`, para que la regla lea un hecho y no prosa.
- **El registro.** `TaskState.flakes: Annotated[list[FlakeRecord], add_flakes]`, con
  `FlakeRecord = {check, head, gate: delivery|merge|full_checks, tests}`. `add_flakes` es
  idempotente y conmutativo: clave `(check, head, gate)`, `tests` como conjunto ordenado y
  acotado a 50, salida ordenada por clave. `flakes` se escribe sólo por ese reductor (un
  parche para los nodos del grafo, `add_flakes(existente, nuevo)` para `record_closure`).
  Registrar, archivar o comentar un flake nunca cambia, demora ni rechaza una entrega o un
  merge; los fallos del tracker se registran y se saltan.
- **`failed_ids(salida, patrón)`** aplica el patrón sólo a los últimos 64 KB de la salida y
  devuelve a lo sumo 50 ids. El resumen de pytest y la lista de Playwright están al final
  (unos 100-300 bytes por fallo); un resumen cortado da menos ids o ninguno, y ninguno es un
  reintento completo: el lado seguro.
- **Observabilidad.** La señal `agentic.presubmit.checks` gana la etiqueta `outcome`
  (`pass|flake|fail`). Ningún id de prueba, regex ni salida va a una etiqueta. Las filas de
  reintento quedan fuera de la muestra de duraciones, como las `reused`.

## Seguridad

Una regex declarada por el producto corre ahora dentro del proceso del sistema, sobre la
salida del chequeo del propio producto: no alcanza ningún archivo, comando ni red. Se lee en
la base de la tarea. Su costo está acotado al parsear (las formas que retroceden de modo
catastrófico se rechazan) y por el corte a 64 KB en la única función que la ejecuta.

## Ahorro esperado

Por chequeo: `flakes × (viaje del Developer + tiempo del chequeo fallido − tiempo del
reintento) − fallos_reales × tiempo del reintento`. Las 43,8 h (112 flakes) y 25,0 h (78
fallos reales) del issue se midieron antes del almacén de ADR-0065, que ya quita el reintento
de los chequeos que pasaron: 43,8 h es un techo, no el ahorro. Con una forma (`tests`) el
neto es positivo, pues un fallo real reintenta sólo sus pruebas; sin forma (`web-e2e`) cada
fallo real paga un reintento completo y el neto puede acercarse a cero. Los tiempos agotados
cuestan como hoy.

## Desviaciones respecto del issue

1. La puerta de merge y `full_checks` reintentan el comando completo, nunca la forma.
2. Un chequeo con tiempo agotado nunca se reintenta.
3. Una forma sólo se acepta en un producto que también declara `delivery_checks`.

## Consecuencias

- Una prueba que falla sólo si otra contamina estado compartido pasa bajo `--lf` y sale como
  flake; el sistema no distingue ambos casos.
- Los registros de `merge_checks` anteriores a este cambio no llevan marca de reintento y
  siguen el camino de hoy.

## Addendum (GH-603): modo `validate` del chequeo reservado `docs`

Regla del dueño: «generated docs are never committed in a feature pull request. Master
regenerates them after each merge; a branch only proves that generation still works.»

- **Qué se agrega.** El bloque `docs:` gana `mode`, con dos valores: `commit` (el default, y lo
  que pasa si falta) y `validate`. Se lee en el commit base de la tarea, como todo el stack: una
  rama que agrega `mode: validate` sigue en `commit` hasta la tarea siguiente.
- **`commit`.** El chequeo `docs` es el de siempre: corre `generate`, falla con `DOCS_STALE` si
  algo bajo `docs.paths` cambió y restaura las rutas. Su salida no cambia ni un byte.
- **`validate`.** El chequeo corre `generate`, restaura siempre las rutas de `docs.paths` como
  las tiene HEAD y falla sólo si `generate` sale distinto de cero (`docs generate exited N`).
  Nunca imprime `DOCS_STALE`: lo generado ya no se compromete en la rama.
- **Costo del reintento.** Un `docs` rojo se reintenta una vez como cualquier chequeo rojo, así
  que con un generador roto el chequeo cuesta unas 2 × `generate` (en apostrophe, unos 2 × 202 s).
- **Fuera de alcance.** `docs.inputs` (saltar el chequeo en el nivel rápido) queda diferido: ver
  el addendum GH-603 de ADR-0074.

## Adenda (2026-12-28, GH-1653): el reintento de `tests` elige por ids y no por la caché

Es un cambio deliberado del reintento común de un flake en este repo. La forma
`rerun_checks.tests.command` pasa a ser `uv run pytest -m "not llm" {failed_ids}`, sigue siendo
serial y `test_id` no cambia. Se necesita porque la forma con la caché no permite pedir una lista
dada de tests. No cambia código Python: el mecanismo de GH-530 (ADR-0085) ya estaba.

- **Qué se reintenta.** Los ids que `presubmit.failed_ids` lee de la salida de esta corrida roja,
  que `rerun_form_command` cita con `shlex.quote`, y no todo lo que la caché local todavía guarde.
  Vale en las tres puertas (entrega, merge y `full_checks`), según la adenda de ADR-0085 sobre la
  forma, que ya había reemplazado lo que este ADR dice arriba en «Qué comando».
- **Cuándo corre el comando entero.** `rerun_command` no usa la forma si un id no es `expandable`
  o si la lista citada supera `FAILED_IDS_ARG_BYTES`, como tampoco si no leyó ningún id o si
  `ids_complete` no vale.
- **Un id cortado por `test_id`.** Un parámetro que contiene ` - ` queda truncado, la forma vuelve
  roja sin nombrar ningún id pedido, `rerun_resolved` la da por no resuelta y también corre el
  comando entero. `--last-failed` sí resolvía este caso: es una regresión chica y aceptada.
- **Un rojo con líneas `FAILED` y `ERROR`.** `test_id` no lee las líneas `ERROR`, así que un
  reintento verde de los ids `FAILED` puede dar por resuelto el chequeo sin que el test con error
  haya vuelto a correr. El hueco se acepta: no se amplía `test_id` ni se agrega una guarda. El job
  `check` de CI es un respaldo parcial, porque su reintento con `--last-failed` incluye los tests
  con error, pero un error intermitente puede pasar en los dos. Un rojo con sólo líneas `ERROR`
  sigue reintentando el comando entero, porque `failed_ids` no lee ningún id.
- **CI conserva la caché a propósito.** El reintento de `.github/workflows/ci.yml` sigue con
  `--last-failed`: la puerta local elige por ids y CI elige por caché.
- **Desde cuándo rige.** La clave se lee en la base de la tarea, así que gobierna desde la tarea
  siguiente a la que mergea el cambio.
