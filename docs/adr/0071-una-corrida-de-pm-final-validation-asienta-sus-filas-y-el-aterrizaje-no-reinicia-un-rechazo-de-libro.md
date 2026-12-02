---
status: accepted
date: 2026-10-27
---

# Una corrida de `PM: final validation` asienta sus propias filas, y el aterrizaje no reinicia un rechazo que sólo es del libro

GH-374. Una tarea aprobada por PM, con CI verde, fue rechazada cuatro veces por
`open_findings_blocking` y el diagnosticador de aterrizaje eligió `restart`. Los bloqueos
eran unas 20 filas `blocking | plan` de `PM: final validation`: cada ronda reescribe sus
criterios de aceptación con otras palabras, porque PM no es incremental, y ninguna fila se
cerraba porque nadie las daba por saldadas. Ningún cambio de código arregla eso, así que
reiniciar tira una cabeza aprobada para volver a chocar con lo mismo.

Enmienda ADR-0015 (una cuarta excepción a "una fila se cierra sólo porque un revisor la dio
por saldada") y ADR-0048 (el aterrizaje no reinicia un rechazo que sólo es del libro).

## Decisión

1. **Lector único.** `rules.pm_final_approved_version(state)` devuelve la `version` de la
   última corrida de `PM: final validation` mientras las devoluciones PM→Tech Lead de
   `change_history` no la alcanzan, y `0` si no. Es el único lugar que cuenta corridas de PM
   contra devoluciones; `final_validation_due` lo lee con el mismo comportamiento.
2. **Escritora.** `domain/plan_settlement.py` es el único lugar que decide qué filas de ese
   lugar se asientan. Una corrida aprobatoria en V asienta toda fila abierta de versión < V
   (`by: "approved"`). Una corrida que devuelve en V asienta, como `superseded`, las filas
   anteriores que no vuelve a levantar: la última palabra de PM prevalece. El resultado va al
   parche de la corrida en `plan_settled: list[PlanSettledRow]` y nunca se deriva al leer.
3. **Pliegue.** `rules.findings_rows` cierra un registro cuando un `PlanSettledRow` con la
   misma clave normalizada tiene versión mayor, registro por registro, junto a `_covered`,
   `qa_settles` y `full_checks_settles`, que no cambian. Un documento sin `plan_settled` se
   pliega igual que antes.
4. **Aterrizaje.** Con `ledger_only` (el rechazo es `open_findings_blocking`, la unidad
   revisada está aprobada con CI verde en la cabeza y toda fila bloqueante abierta es `plan`
   de `PM: final validation`) el paso es `settle` si `plan_settlement.pending` no está vacío,
   y escribe exactamente esa lista; si está vacío hay una escalación `questions` y luego
   `none`. `exhausted()` y `after_diagnosis` cambian `land_slice`/`restart` por escalación
   sólo bajo ese predicado. No hay una novena clase de escalación.
5. **Relleno.** En un documento anterior, `pending` produce las filas desde
   `pm_final_approved_version`, de modo que `settle` hace el relleno.

## Alternativas rechazadas

- Atar la aprobación a una cabeza y arrastrarla con `review_carries`: PM no revalida tras una
  sincronización limpia, así que la cabeza no dice nada nuevo y la cuenta sería mayor.
- Una bandera `resume --settle`: abre un canal humano para cerrar filas.
- Detectar reformulaciones de un criterio: heurística sin dueño; la ronda completa ya sustituye.

## Riesgos aceptados

- Una sincronización limpia del aterrizaje después de que PM aprueba no vuelve a correr PM:
  la aprobación vale sin revalidar.
- Sustituir por ronda completa supone que PM no omite un criterio por descuido; es el riesgo
  que ADR-0015 ya aceptó.
- La lectura literal de "nunca reiniciar con cabeza aprobada y verde" se acota a su cláusula
  `open_findings_blocking`: un conflicto real sobre una cabeza aprobada conserva la salida de
  ADR-0048.
- Ninguna ruta de asentamiento lee texto libre del humano ni de un rol para decidir qué
  filas se cierran.

## Adenda (GH-1229, parte 7): PM no juzga un diff acotado, y un acarreo no pasa sobre su remit

Una sincronización del aterrizaje (`sync_master`) cuya cabeza avanzó solo por un merge limpio
o por una regeneración del sistema acarrea la aprobación sin una corrida de revisión
(`landing.review_scope` da `carried`). Como no hay una revisión de `integration` más nueva,
`final_validation_due` y `copy_review_due` dan falso. Esa regla de saltar no cambia, pero ahora
la decide una función pura más, `landing.verifier_carry_ok(verdict, remit)`, sobre el mismo
`ScopeVerdict`, sin leer nunca una fila de `review_scopes`.

- **PM nunca juzga un diff acotado.** Sobre una cabeza acarreada se salta, o corre entero. Por
  eso su regla de asiento (esta decisión) no cambia: una corrida sigue asentando sus propias
  filas completas, y un rechazo de libro sigue sin reiniciarse.
- **Remit por rol**, compuesto solo en `rules.carry_remit` con los mismos predicados que los
  `*_due`: PM tiene `docs/product/` cuando aplica la rama de diseño (`design_applies`); la ruta
  `light` no tiene remit. Tech Writer no tiene ninguno dentro de una cabeza `carried`: lo
  generado bajo `docs.paths` nunca es suyo (glosario de Conocimiento, *Documentación técnica*),
  y una cabeza acarreada solo trae merges limpios y regeneraciones bajo `docs.paths`. Un
  catálogo de mensajes generado dentro de `docs.paths` queda por eso sin protección; el
  producto lo resuelve sacándolo de `docs.paths`.
- **Cuándo se niega.** `ScopeVerdict.touched` es la unión de los `paths` de todos los pasos de
  la cadena, y solo la llena `review_scope` para un `carried`. Si alguno cae bajo un prefijo del
  remit, o el alcance no es `carried`, el acarreo se niega y el sync sigue la rama de una
  `resolution`: la unidad vuelve a revisión y los verificadores quedan pendientes otra vez,
  enteros.
- `full_checks` y `qa_performance` corren siempre sobre la cabeza nueva: no acarrean y no
  tienen remit. `deliver` sigue aceptando la cabeza por `rules.approved_head`.
- **Costo de una negación**: el de un sync `resolution` de hoy. El `sync_master` no se cobra
  (GH-330) y la revisión que sigue gasta `LANDING_PASSES_MAX`. No abre ningún presupuesto nuevo.
- **agentic-system no cambia**: sus tareas son mejoras de plataforma sin `touches_ui` ni
  `touches_copy`, así que el remit es vacío y el acarreo es el de hoy, byte por byte.
