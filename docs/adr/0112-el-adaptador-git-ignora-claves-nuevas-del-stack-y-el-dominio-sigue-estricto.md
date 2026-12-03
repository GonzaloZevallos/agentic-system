---
status: accepted
date: 2026-11-30
---

# El adaptador git ignora las claves nuevas del stack y el dominio sigue estricto

GH-1299 (parte 1 de GH-1297). Un stage0 viejo rechazaba `.agentic/stack.yaml` apenas master
declaraba una clave de primer nivel que no conocía: la tarea 1293 murió por `footprint_ignore`, y
la rotación de stage0 no puede juzgar commits más nuevos que ella misma. Este ADR hace la lectura
del stack compatible hacia adelante en el adaptador git, sin aflojar el dominio. No reemplaza a
ningún ADR.

## Decisión

- **Adaptador tolerante, dominio estricto.** `domain.stack.split_declared(data, source)` separa
  las claves conocidas (`KEYS`) de las desconocidas, ordenadas. Solo el adaptador git lo llama:
  descarta las desconocidas y pasa a cada función del dominio únicamente la parte conocida.
  `_declared` no cambia y sigue rechazando una clave desconocida; las claves dentro de una
  sección anidada siguen siendo estrictas. Nada del dominio imprime.
- **Una advertencia por (revisión, nombres).** `GitStack` recibe un `warn` opcional (nulo por
  defecto) y emite `agentic: stack: <fuente>: ignoring unknown key(s) <k1>, <k2> (stage0 <sha8>)`
  a lo sumo una vez por revisión y conjunto de nombres, con un registro acotado a 256 entradas
  tras un `threading.Lock`. Solo se imprimen nombres que cumplen `^[a-z][a-z0-9_]{0,40}$`; el
  resto se cuenta como `+N unprintable`. Nunca se imprime texto de una excepción.
- **Cinco puertas fallan cerradas.** Un accesor es `FAILS_CLOSED` cuando su valor es un permiso
  que el dueño enciende (saltar, renombrar, apilar, confiar o admitir) y nada lo vuelve a
  comprobar antes de que aterrice. Son `merge_inert` (salta la suite al mergear), `merge_disjoint`
  (confía en un pase ya visto), `stacking` (arranca una tarea sobre un padre sin mergear),
  `adr_naming` (`dated` convierte una renumeración en un renombre) y `footprint_admission`
  (`false` levanta la retención de tareas que se superponen). Con cualquier clave desconocida en
  esa revisión leen su valor cerrado: `()`, `numbered`, `False`, `False` y `True`. Primero
  calculan el valor estricto de la parte conocida, así que un valor roto sigue levantando
  `ValueError`. Los demás accesores son `READS_KNOWN`: sus valores son obligaciones o cosas que
  se vuelven a comprobar, y su única lectura más estricta sería rechazar todo el stack, que es el
  fallo que esta decisión elimina.
- **La advertencia no nombra una puerta**: cualquier clave desconocida cierra las cinco, así que
  una sola línea alcanza. El remedio es rotar el stage0 (el temporizador corre cada 5 minutos).
- **Un stack ilegible es `StackUnreadable`.** `NotDeclared` pasa a ser una subclase. Un commit
  inexistente o un YAML roto levantan `StackUnreadable` (con `from` y sin texto de git ni de
  YAML en el mensaje). Fuera del contexto de conocimiento el nombre se escribe siempre con su
  módulo, porque `poll.py` tiene el suyo.

## Consecuencias

- **Costo asumido: un typo ya no frena el preflight en otros productos.** Con la tolerancia, una
  clave mal escrita es una advertencia que la nombra y las cinco puertas se cierran. En este
  repositorio un typo sigue fallando: un test lee el stack en `HEAD` con `git show` y exige que no
  haya claves desconocidas, y corre en CI. Mientras haya una clave desconocida, `merge_inert`
  lee `()` y cada merge corre la suite completa: el costo escala con los merges de la ventana en
  que stage0 va detrás de master.
- **Cambio de comportamiento deliberado**: un YAML roto en la base de una tarea escapaba de
  `assess_merge` como `yaml.YAMLError`; ahora es `StackUnreadable` (un `ValueError`) y
  `poll.py` lo convierte en su propia negativa `StackUnreadable`, sin el texto del YAML ni el
  de git. Un commit inexistente ya era un `ValueError`.
- `adr_naming` con una clave desconocida lee `numbered`, como ya hacía hoy. Un mapa vacío `{}`
  ya no pasa a `merge_inert` ni a `adr_naming`: levanta `ValueError` en la lectura y se toma como
  su valor cerrado, el mismo resultado de antes.
