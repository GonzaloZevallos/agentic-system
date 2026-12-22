---
status: accepted
date: 2026-12-22
---

# La ceremonia sigue al riesgo: el camino interno

GH-1457. El dueño decidió que la ceremonia sigue al riesgo: una tarea de feature o bug que no
cambia ninguna pantalla, texto ni regla de producto no necesita los roles de definición y de diseño.
Este ADR registra el tercer camino, qué lo decide y las reglas que el código que falta deberá
cumplir. La issue pedía el número 0120, que ya estaba tomado.

**Estado:** decidido en GH-1457; hoy ninguna tarea puede tomar `internal`. Existen el valor del
camino, `decide`, el veredicto puro y las métricas por camino. Falta lo siguiente; cada tarea que
construya una pieza saca su fila y sus «todavía no».

| Todavía no construido | Lo construye |
|---|---|
| la clave `internal_paths` del stack y su lectura que falla cerrada | el resto de la parte 1 (GH-1465) |
| `visible_area`, el orden único de promoción, `Subtask.touches` y la red del plan | la parte 2d (GH-1468) |
| la red de la entrega | la parte 2c (GH-1469) |
| la declaración por PjM o por una parte de un split | la parte 2b (GH-1470) |

1. **Tres caminos:** `light`, `internal` y `full`. `internal` es un valor de `Path` y no una bandera
   al lado (`agentic/core/process/domain/task_path.py`): así hay un solo dato guardado, que sólo ese
   módulo lee, sin combinaciones como «ligero e interno» que cada lector tendría que resolver, y las
   métricas lo cuentan como un camino más (`cycle.path_bucket`).
2. **Qué salta y qué conserva.** `internal` y `light` saltan la definición (el diagnóstico en un
   bug), el diseño, la validación final de PM y la revisión de textos (`skips_definition_path`).
   `internal` no salta QA Performance ni tiene el tope de dos subtareas: esas dos cosas son sólo de
   `light` (`is_light`). La revisión y el CI son los mismos en ambos.
3. **Orden de `decide`.** Etiquetas del dueño contradictorias o ilegibles dan `full`. Un tamaño o un
   riesgo ausente, un riesgo desconocido o un stack ilegible dan `full`, diga lo que diga la
   etiqueta. Después vienen, en este orden: la etiqueta `path:full` (`full`); la etiqueta
   `path:light` (`light`); un riesgo marcado (`full`); `small` sin riesgo (`light`); declarada y
   permitida, en una `feature` o un `bug` (`internal`). Todo lo demás es `full`. Por lo tanto,
   `internal` sólo aplica por encima de `small`, y la parte de tareas por caminos cortos es `light`
   más `internal`.
4. **Qué decidirá que un cambio es interno:** la declaración, la lista de permitidos
   `internal_paths`, con sus dos listas `tests` y `other` (la clave del stack todavía no existe), y
   un conjunto cerrado de vetos. El veto es `FIXED_VETO`
   (`docs/product/**`, `DESIGN_STANDARDS.md`, `WRITING_STANDARDS.md`) más lo que agrega
   `design_veto` (el prototipo, las imágenes de captura y sus `paths`; una captura sin `paths` veta
   todo). El veto le gana a la lista de permitidos. El `verdict` puro está en
   `agentic/core/process/domain/internal_paths.py`, pero todavía no lo llama nadie, y todavía nadie
   le pasa a `decide` la declaración ni el permiso.
5. **`tests_rewritten`**, tal como lo calcula `verdict`: se modificó, cambió de tipo o se borró una
   ruta que ya existía y coincide con `tests` (un renombre cuenta como borrado más alta) **y** el
   diff toca además alguna ruta fuera de `tests`. Un refactor puro de tests es `Internal`. Es un
   chequeo barato; la segunda línea es el revisor.
6. **Dos redes**, ninguna construida todavía. Una correrá al hacer el plan, sobre las rutas que cada
   subtarea declare que va a tocar (`Subtask.touches`). La otra correrá en la entrega, sobre el diff
   real. Una ruta visible que encuentre cualquiera de las dos promoverá la tarea a `full` con el tipo
   `visible_area`.
7. **Promoción:** de `light` o `internal` a `full`, una vez y sin vuelta. Bajo la etiqueta del dueño
   `path:light` no aplica nada (`promote`).
   - **Hoy:** `record_request` sólo protege un pedido `risk_area`, y `select_request` toma el
     `risk_area` de una subtarea, después el `role` de una subtarea y por último el pedido del plan.
   - **Orden decidido, todavía no construido:** `risk_area`, `visible_area`, `role`,
     `plan_over_cap`. Ordenará los pedidos pendientes. `owner` lo aplica directamente `relabel` y no
     compite.
8. **Medición.** El costo de un camino es el costo de las tareas que **empezaron** en él
   (`initial_path`), incluidas las que después se promovieron. `share_by_path`, `cost_usd_by_path`,
   `cycle_h_by_path` y `promoted_by_path` viven en
   `agentic/core/measurement/domain/dashboards.py` y `task_scores.py`. Cuando haya tareas internas,
   una tasa de promoción mayor al 50 % va a indicar que la lista de permitidos es demasiado angosta.
9. **Falla cerrada.** Siguiendo ADR-0112 y ADR-0113, una clave `internal_paths` ausente o ilegible
   va a significar las dos listas vacías, así que ninguna tarea será interna.
10. **Despliegue.** apostrophe va a declarar la clave recién cuando la parte 1 esté en las dos
    versiones de stage0, `current` y `previous`, y la parte 2b esté mergeada.
