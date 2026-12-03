---
status: accepted
date: 2026-12-01
---

# La ventana de dos adopciones de la lectura tolerante del stack

Complementa: ADR-0112

GH-1300 (parte 2 de GH-1297). El ADR-0112 hizo la lectura del stack compatible hacia adelante. Este
ADR documenta lo que esa decisión deja abierto: qué lee cada accesor, qué riesgo se acepta, dónde
sigue la estrictez y cómo se sale si la ventana se cierra mal. No reabre el 0112 y no cambia
comportamiento.

## Contexto

La lectura de primer nivel es compatible hacia adelante solo en el adaptador git (`GitStack` en
`agentic/core/knowledge/adapters/git/stack.py`; `split_declared` en
`agentic/core/knowledge/domain/stack.py`). Una clave desconocida se ignora con una advertencia por
stderr por cada (revisión, conjunto de nombres).

`FAILS_CLOSED` es un accesor cuyo valor mal leído ampliaría en silencio lo que el sistema permite.
Son cinco, y con cualquier clave desconocida leen su valor cerrado:

- `merge_inert` `()`: un valor mal leído saltaría la suite al mergear.
- `adr_naming` `numbered`: `dated` convierte una renumeración en un renombre.
- `merge_disjoint` `False`: `True` confía en un pase ya visto.
- `stacking` `False`: `True` arranca una tarea sobre un padre sin mergear.
- `footprint_admission` `True`: `false` levanta la retención de tareas que se superponen.

La parte conocida se valida antes de caer al valor cerrado: un valor roto sigue levantando
`ValueError`.

## Riesgo aceptado

Para `generated`, `footprint_ignore`, `hotspots` y `forbidden`: riesgo aceptado: se lee lo conocido
y una clave futura que lo matice se ignora hasta la adopción. Puede pasar. La clasificación del
resto de las claves está en `READS_KNOWN` de `tests/core/knowledge/adapters/git/test_stack.py`, que
es la fuente; este ADR no la copia.

## Dónde sigue la estrictez

- El dominio: `_declared` sigue rechazando una clave desconocida.
- El test del stack real,
  `test_this_repositorys_stack_at_head_declares_no_key_the_system_does_not_know` en
  `tests/core/knowledge/adapters/git/test_stack.py`, lee el de `HEAD` con `git show` y exige que no
  haya claves desconocidas.
- `agentic stage0 smoke` sigue tolerante: no exige un stack sin claves nuevas.

## Límites

1. Un stage anterior al merge del código queda sin protección hasta que el merge esté en `current`
   y en `previous` de stage0: dos adopciones.
2. Una línea `Blocked by` ordena el merge, no la rotación.
3. Las claves anidadas siguen estrictas, con la misma ventana.
4. En tiempo de ejecución, un typo de primer nivel en el stack de un producto es solo una
   advertencia, y apaga `merge_inert` y `merge_disjoint`.
5. Un producto que puso `footprint_admission: false` la tiene otra vez encendida durante la
   ventana.

## Si la ventana se cierra mal

**Síntoma.** Toda corrida muere al arrancar con
`<rev>:.agentic/stack.yaml: unknown key(s) ...; expected (...)`, la forma real del error de
`_declared` (`f"{source}: unknown key(s) ...; expected {KEYS}"` en `domain/stack.py`). La rotación
se queda con `keep: no_green_in_window`, porque `GitMasterWindow._ci_of` marca `unknown` cada
commit cuyo stack el stage viejo no puede leer.

**Remedio.** `AGENTIC_STAGE0_PIN` en `current/.env`, con un sha que contenga el merge. Se quita
cuando `current` y `previous` ya lo contienen.

**Por qué funciona.** `_adopt` (`agentic/core/process/application/stage0_rotate.py`) llama a
`window.entries`. `_ci_of` (`agentic/core/process/adapters/git/master_window.py`, con `stack_ci`
cableado desde `composition.stage0_rotation`) atrapa la falla y la vuelve el `unknown` de ese
commit solo. La regla 4 de `target` (`agentic/core/process/domain/stage0_rotation.py`) devuelve
`Target(pin)` sea cual sea su CI o su ascendencia. `prepare`, `smoke` y `settle` corren con el
código del candidato.

verificado por lectura de _adopt, GitMasterWindow._ci_of y la regla 4 de target, y por los tests
que las fijan; no ejecutado de punta a punta

**Enmienda al ADR-0112.** Reemplaza su frase «El remedio es rotar el stage0 (el temporizador corre
cada 5 minutos)»: con la ventana cerrada mal la rotación no puede juzgar los commits nuevos, así
que el remedio es el pin.
