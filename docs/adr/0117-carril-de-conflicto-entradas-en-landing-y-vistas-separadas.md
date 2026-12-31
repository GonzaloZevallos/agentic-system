---
status: accepted
date: 2026-12-02
---

# Carril de conflicto: entradas en `landing` y vistas separadas

Complementa: ADR-0090

GH-1311 (parte de GH-1304; PR #1330). El ADR-0090 ordena el aterrizaje con una sola Cabeza y, a su
lado, Carriles rápidos para los miembros limpios. Faltaba el caso contrario: un miembro que no es la
Cabeza y choca con master espera su turno aunque pudiera resolver su propio conflicto en paralelo.
Este ADR documenta el carril de conflicto tal como se mergeó, incluida la decisión de cómo comparte
cupos libres con los carriles rápidos, y deja anotado lo que todavía se debe. No cambia
comportamiento.

## Contexto

Un Carril rápido solo sirve a un miembro limpio: baja por el camino normal de merge, que es un hijo
exento. Un miembro que choca con master no tiene ese camino: necesita una corrida de modelo
(`sync_master`) que resuelva el conflicto, y esa corrida gasta un cupo del tope de concurrencia.

Dos cosas complican meter esa corrida en el orden:

- Las entradas de `landing` de un carril conviven en la misma lista que las de la Cabeza. Varios
  lectores toman la última entrada de la lista para decidir un hecho terminal o de vuelo; una entrada
  de carril como última leería como un pase de la Cabeza.
- `gate_priority` da la reserva de cupos de chequeo (`LAND`, `INTEGRATION`) a un pase de aterrizaje
  vivo. Un carril no es la Cabeza y no debe tomarla.

## Decisión

### Quién es un carril de conflicto

`landing_order.conflict_lanes(members, head_, free_slots, cap, fast)` devuelve los miembros que
resuelven su propio conflicto con master junto a la Cabeza, del más viejo al más nuevo por
`(queued_at, issue)` como `lanes`, cortados al número de cupos. `order` los pone en
`Order.conflict_lanes` y `turn_of(issue, head_issue, conflict_lanes)` da el turno `"conflict_lane"`
(un valor del `Literal` `Turn`, no un campo) con precedencia cabeza, carril de conflicto, espera.

Es elegible el miembro que:

- no es la Cabeza, tiene `conflicts is True` con `conflict_refusal` y no está `clean`;
- no espera a una persona (`waits_on_human`), no está retenido por apilado (`stack_held`), ni en
  backoff (`backed_off` o `not_candidate == "backed_off"`), ni ocupado (`busy`), ni ya con un carril
  abierto (`lane_open`), ni entre los `fast`;
- tiene rutas conocidas y disjuntas de las de la Cabeza;
- está debajo de los dos topes de sesiones.

Un miembro no elegible nunca gasta un cupo. `order` ya filtra `waits_on_ci` y `account_paused`, así
que esta función no lo repite; un miembro que cedió la Cabeza sigue siendo elegible. El presupuesto
de sincronizaciones de la Cabeza no bloquea, y no se abre ningún carril sin Cabeza, mientras ella
está mergeando o mientras no se conocen sus rutas.

### Topes de sesiones

Cada sesión de carril es un `sync_master`. `CONFLICT_LANE_SESSIONS_PER_SHA` (1) limita las sesiones
por sha de upstream y `CONFLICT_LANE_SESSIONS_MAX` (2) las de toda la vida de la tarea. Los cuenta
`landing.conflict_lane_sessions(entries, upstream)` sobre la lista cruda de `landing`: solo cuentan
las entradas de carril de paso `sync_master` (un `regenerate_master` nunca), las corridas archivadas
se incluyen y una restauración no reinicia el total. Son valores declarados, no medidos.

### Entradas en `landing` y vistas separadas

Una entrada de carril lleva una marca privada. Solo `domain/conflict_lane.py` la escribe
(`conflict_lane_entry`) y la lee (`is_conflict_lane`, verdadero solo con el booleano `True`); es una
hoja que no importa nada de `agentic`, porque una definición en `landing` cerraría un ciclo de
importación con `rules`, `landing_order` y `task`. La reescritura de una entrada conserva la marca.

Las vistas son dos y no se cruzan:

- `rules.live_landing` devuelve las entradas vivas **sin** las de carril. Todo lector que decide un
  hecho terminal, de idempotencia o de vuelo a partir de `landing` la toma, así que el pase de la
  Cabeza se lee como antes.
- `rules.live_lane_landing` devuelve las de carril, con el mismo corte de restauración. Es la única
  vista que las devuelve.
- `rules.conflict_lane_live` dice que hay una sesión de carril en vuelo: la última entrada viva de
  carril existe y no está cerrada.

El corte es una posición de la lista cruda, así que se aplica antes de descartar filas ajenas o de
carril.

### Reparto de cupos libres entre carriles de conflicto y carriles rápidos

Los cupos de los carriles de conflicto son `min(free_slots, cap)`; con `cap=None`, `free_slots`; y
ninguno si el resultado es `<= 0`. `free_slots` es el conteo, hecho por quien llama, de cupos del tope
de concurrencia que quedan tras las corridas vivas que cuentan.

- Un carril de conflicto es una corrida de modelo y **gasta un cupo**.
- Un carril rápido es un hijo de merge exento: **nunca gasta** esos cupos. `fast` solo sirve para
  excluir miembros que ya bajan por el carril rápido.

Los dos carriles comparten entonces los miembros pero no los cupos.

### Prioridad de la puerta

`gate_priority(unit, in_landing, conflict_lane=False)` revisa primero `conflict_lane` y da `SUBTASK`
para cualquier unidad, incluso el integrador y sea cual sea `in_landing`: un carril no es la Cabeza
y no toma la reserva de `LAND` ni de `INTEGRATION` (ADR-0070).

## Todavía debido (poller, #1305)

La parte del poller no está hecha. Falta:

- que el poller calcule `free_slots` y pase `cap` a `order`: hoy `conflict_lanes` recibe esos valores
  como parámetros pero nadie los calcula;
- que todo call site de `gate_priority(` pase `conflict_lane`. Hoy el único,
  `agentic/core/process/application/develop.py:140`, no lo pasa
  (`gate_priority(subtask_id, rules.landing_pass_live(state))`), así que la puerta de un carril cae en
  la prioridad de aterrizaje o de entrega y no en `SUBTASK`.

Hasta entonces el dominio está listo y nada lo ejerce desde el poller.

## Consecuencias

- Un miembro que choca con master puede resolverlo en paralelo con la Cabeza, dentro de los cupos de
  concurrencia y de dos sesiones por tarea.
- Todo lector nuevo de `landing` que quiera la entrada de la Cabeza debe pasar por `live_landing`; el
  que quiera las de carril, por `live_lane_landing`. Leer la lista cruda mezcla las dos.
- La marca vive en una hoja sin dependencias; cambiar su clave es tocar un solo módulo.

## Alternativas descartadas

- **`free_slots - len(fast)`**: restaría cupos que el carril rápido nunca ocupa, porque es un hijo
  exento, y dejaría ociosos cupos reales de modelo.
- **Un tope por clase que solo recorta el poller**: el poller pasa `cap` (queda debido), pero el
  piso `min(free_slots, cap)` vive en el dominio, para que un `cap` mal calculado nunca exceda los
  cupos libres.
- **Una lista `landing` aparte para el carril**: duplicaría la lectura del documento y sus cortes de
  restauración; se prefirió una marca en la misma lista y dos vistas.
- **Definir la marca en `landing`**: cerraría un ciclo de importación.

## Adenda (GH-1430): la reanudación del carril

- `rules.resume_target` lee el carril a través de `rules.reopened_under_pr` (`landing_pass_live` o `lane_open`): la pasada de la Cabeza no ve las entradas del carril, así que el hijo `resume --issue N --from-document` del carril moría con `has nothing left to run (developing)`.
- El turno `conflict_lane` de `land` continúa la entrada de carril abierta con una unidad reabierta: relanza la reanudación con `landing_sync.spawn_and_mark`, sin recalcular el paso ni escribir otra entrada, y no devuelve `lane_no_sync`. El `upstream` registrado de la entrada no se reescribe; lo que master ganó después lo trae el siguiente `sync_master`.
- El aviso `Retakes spent: ` de la forma `lane` nombra `agentic resume --issue N --from-document` (`retakes.resume_flag`). El `status` del documento y el rechazo de `_resume` sin `--from-document` no cambian.

## Adenda (GH-1555): el `resume` sin bandera lee un documento reabierto

Reemplaza la última frase de la adenda anterior en lo que toca a `_resume`: con el hilo terminado, un `agentic resume --issue N` sin `--from-document` ya no se rechaza si `rules.reopened_under_pr` es verdadero, que incluye un carril abierto (`lane_open`); lee el documento como con la bandera (`agentic/cli.py:_reads_document_after_end`). Con el hilo terminado y nada reabierto, el rechazo sigue igual. La bandera y el aviso `Retakes spent: ` no cambian.

