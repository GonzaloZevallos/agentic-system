---
status: accepted
date: 2026-12-02
---

# Las entradas de carril de conflicto comparten la lista `landing`

GH-1303, GH-1334. Un carril de conflicto (GH-1304) es un miembro del orden de aterrizaje que no es
la cabeza y resuelve su propio conflicto con master en paralelo. Sus entradas de `landing` viven en
la misma lista que las de la cabeza. Este ADR fija quién lee qué, para que ninguna lectura de la
cabeza vea un carril por accidente.

## Decisión

**1. Una lista, una marca.** Las entradas de carril llevan la clave privada `conflict_lane`; solo
`conflict_lane.conflict_lane_entry` la escribe y solo `conflict_lane.is_conflict_lane` la lee.

**2. Tres lectores.**
- `live_landing` es el lector de toda decisión de la cabeza: aplica el corte de restauración y
  descarta las entradas de carril.
- `live_lane_landing` es el lector de los hechos del carril: el mismo corte y solo sus entradas.
- `_landing_after_cut` aplica el corte a la lista cruda y es el único que lo hace. Fuera de los dos
  anteriores lo leen únicamente `lane_last` y `lane_open`, que comparan entre ambos tipos de
  entrada: el corte queda en un solo lugar.

**3. Los contadores de presupuesto saltan las entradas de carril** (`unproductive_steps` y los
demás): el presupuesto de la cabeza no se gasta con el trabajo de un carril.

**4. `lane_open` es el gemelo de carril de `landing_open`.** `lane_last` dice que la última entrada
viva es de carril, esté o no cerrada; `lane_open` agrega que su sesión sigue en vuelo o que alguna
unidad está reabierta. `landing_open` y `landing_pass` siguen ciegos al carril.

**5. Lo que sigue.** La parte siguiente agrega la regla de movimiento de una entrada de cabeza
reutilizada y la tabla de escritores solo-cabeza.

## Alternativas descartadas

- **Una lista aparte para los carriles.** Pediría dos cortes y dos restauraciones, y cada
  escritor por índice tendría que elegir lista.
- **Un `landing_pass` consciente del carril.** Cambiaría un lector compartido por todas las
  decisiones de la cabeza para servir a una sola.

## Consecuencias

- Una `lane_last` armada sobre `live_lane_landing` sería verdadera para siempre tras el primer
  carril: ninguna prueba del código inerte lo vería, solo la tabla de `lane_last`.
- Nada alimenta todavía `Member.lane_open`; lo hará el poller en la parte 2.
