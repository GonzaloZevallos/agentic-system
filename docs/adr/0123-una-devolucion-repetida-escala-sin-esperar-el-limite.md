---
status: accepted
date: 2026-12-23
---

# Una devolución repetida escala sin esperar el límite

GH-1489. En la tarea 1755 de apostrophe la revisión devolvió los mismos bloqueantes cinco veces: el
Developer solo reescribía comentarios y ni una revisión que decía que no quedaban rondas cortó el
loop. El corte no puede depender del contador de devoluciones.

## Decisión

- **Regla.** `restart.repeated_return` (puro, `domain/restart.py`) es verdadera si se cumplen las
  tres: la pasada anterior del mismo par e intento es una devolución en `change_history` posterior
  al piso de la unidad; esta revisión no saldó ninguna fila bloqueante abierta; y el revisor devolvió
  algo y toda fila bloqueante nueva (suya o del sistema) cae en un par (archivo, categoría) que ya
  estaba abierto. Menos filas no alcanza para repetir, y nunca se lee `claim` ni `reason`.
- **Efecto.** `application/review.py:_return_decision` escala `returns` con
  `rules.return_repeated`, que nombra el par y los pares repetidos, aunque queden devoluciones. Esa
  pasada no escribe `change_history`, `changes_requested` ni reinicio. `rules.pair_at_limit` reconoce
  el texto, así que la reanudación pone el par en cero como siempre.
- **La pasada en el historial.** `ChangesRequested.version` (`domain/task.py`) guarda la pasada que
  devolvió y `rules.change_entry` la escribe solo por encima de 1. Una entrada sin ella vale por la
  pasada 1: así los documentos viejos se leen sin migración y desde la pasada 3 siguen con el límite
  de siempre. Las entradas con `by` (reaperturas del aterrizaje) no cuentan.
- **El piso.** `repeat_floor` (`domain/task.py`) lo escribe solo `rules.resumed` cuando hay una
  decisión humana: por unidad, las pasadas de revisión corridas según `runs`. No es la versión más
  alta de los hallazgos, como pedía el issue, porque QA Performance, la validación final y
  `full_checks` numeran sus filas con contadores propios y subirían el piso por encima de la
  revisión, comprando más de una pasada. La respuesta del dueño compra exactamente una.
- **Gana sobre el reinicio.** Enmienda ADR-0092: el reinicio limpio ayuda a un Developer trabado,
  pero dos devoluciones iguales sin nada saldado apuntan al brief o al revisor, y eso solo lo
  resuelve el dueño.

## Límites conocidos

- Un arreglo que el revisor no lista como saldado se lee como repetición y termina en una pregunta
  al dueño.
- `settled_findings` cierra una ubicación para siempre (`rules.findings_rows`): algo levantado ahí
  de nuevo cuenta como devolución y lo corta el límite de siempre.
- Las entradas de otros verificadores no llevan `version`, así que valen por la pasada 1.
