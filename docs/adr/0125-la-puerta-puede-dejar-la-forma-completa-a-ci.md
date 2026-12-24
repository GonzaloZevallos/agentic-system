---
status: accepted
date: 2026-12-23
---

# La puerta puede dejar la forma completa de un chequeo a CI

GH-1560, parte 2 de GH-1558. Cuando un chequeo tiene forma afectada (ADR-0046), la puerta corre
esa forma y después la completa si la afectada sale roja, no elige nada o un path cambiado fuerza
la completa. Para una suite que CI ya corre, esas completas llenan la máquina del dueño: en
apostrophe, `web-tests` se llevó unas 45 horas así en 4 días. La razón de fondo es la regla del
dueño D-2ed419a0: la suite completa la decide el CI de GitHub.

**Estado:** la puerta de entrega del Developer (y del integrador) y su `run_check` leen la llave
`full_on_ci` del stack en la base de la tarea y pasan los nombres (`application/develop.py`).
También la leen las dos puertas de aterrizaje y la pasada del ADR (`presubmit.listed_plan`, desde
`application/landing_adr.py` y `application/landing_regenerate.py`) y el revisor, en su texto
(`application/review.py`). `AffectedPlan.full_on_ci` está vacío por defecto: con el
conjunto vacío, toda puerta corre como antes.

## La regla

Para un chequeo que está en `full_on_ci` y tiene forma afectada, la puerta corre solo la
afectada, nunca la completa. `plan_form` sigue siendo el único que elige la forma: un cambio que
fuerza la completa (paths desconocidos, un glob de `affected_fallback`, el archivo de stack)
conserva su causa, glob y path y deja la completa a CI.

| Corrida afectada | Resultado |
|---|---|
| Verde | Pasa |
| Roja | Un reintento (la forma de `rerun_checks` o la misma afectada). Solo un reintento verde la limpia |
| Salida 8, sin causa forzada y con veredicto sostenido | El veredicto sostenido |
| Otra salida 8 o 9 | No decidió nada: ni pasa ni falla, queda para CI |
| Timeout | El resultado de timeout de hoy, sin reintento |
| `not_ready` | Sigue roja y rechaza, sea cual sea la salida |

La fila (`CheckResult.left_to_ci`) y el `GateForm` (`left_to_ci`) dicen por qué se dejó la
completa, con la misma función de dominio (`left_to_ci_cause`). Que una fila no decidió nada lo
dice solo `decided_nothing`: no la rechaza la puerta, no está en la lista de rojos, no se guarda,
no mueve la cabeza verde y no hace fallar el registro. Un chequeo listado nunca queda en
`stuck_full`. Un chequeo listado sin forma afectada se comporta como siempre.

Las salidas 8 y 9 son una convención de `scripts/affected_tests.py`, no un contrato del sistema,
pero el dominio las lee así en cualquier producto; toda otra salida distinta de cero es un rojo.
El costo de eso está abajo.

## Relación con otros ADR

- **ADR-0046** (afectada y después completa) sigue rigiendo para todo chequeo que no está en el
  conjunto; este ADR lo limita para los listados.
- **ADR-0064** (dos niveles): la corrida de la suite completa una vez por tarea no cambia.
- **ADR-0066** (un reintento): el reintento de un listado usa la forma de rerun o la afectada,
  también en la vuelta al comando entero cuando la forma no resuelve.
- **ADR-0080** (nivel completo en GitHub): aquí la puerta de entrega hace lo mismo para la forma
  completa de un chequeo.
- **ADR-0116** (veredicto sostenido): sigue igual cuando nada fuerza la completa; un veredicto
  sostenido no lleva la marca.

## Lo que no cambia

Un producto que no lista un chequeo conserva la forma de antes. Los campos `left_to_ci` son
opcionales, así que los documentos guardados siguen cargando y no hay migración. El respaldo local de `full_checks`, la puerta de merge y
`landing_slice` corren la forma completa.

## Costos que se aceptan

- Exigir un job de CI no prueba que ese job corra el chequeo nombrado.
- Una falla que solo encuentra la forma completa aparece una ronda de CI después.
- Si el script de un chequeo listado, en otro producto, usa 8 o 9 para una falla real, la puerta
  la toma como «no decidió nada»: la entrega sale sin rechazo y solo CI la juzga. Antes de listar
  un chequeo hay que ver que su forma afectada no use esas salidas para un rojo.
- Un chequeo listado `not_ready` rechaza la entrega aunque CI después lo pase. Se descartó
  dejarlo a CI: la máquina cargada no dice nada del código, y dar la entrega por buena
  convertiría la carga en un pase.
