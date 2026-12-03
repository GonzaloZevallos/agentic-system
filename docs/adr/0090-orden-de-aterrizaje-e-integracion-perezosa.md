# ADR-0090: Orden de aterrizaje e integración perezosa

Estado: aceptado. Enmienda ADR-0048 (aterrizaje sin puerta humana); no edita ninguna de sus frases.

## Contexto

Con PRs aprobados en paralelo, cada merge a master mandaba a los demás por un `integrate` completo: merge del modelo, chequeos completos (15–25 min en apostrophe) y una revisión nueva. Medido el 2026-11-10/11: 20, 8, 7 y 6 pases en GH-407, 409, 403 y 406, la mayoría tirados porque master volvía a moverse antes del turno del PR. Merge queue, merge trains, Bors, Zuul y Graphite aprueban un diff una vez y prueban el merge con main una sola vez, justo antes de aterrizar.

## Decisión

### Orden y Cabeza

Un orden por producto (`domain/landing_order.head`, único lugar que ordena). Miembro: `pull_request` registrado, sin `closed_at` y PR abierto, sea cual sea el `status`. Precedencia de la Cabeza: nunca la tarea de una persona (`landing.waits_on_human`); entre el resto, la que tiene un pase de aterrizaje vivo; si no, el `landing_queued_at` más viejo, desempate por issue, sin sello al final. El sello lo escribe `deliver` (si falta, así una reentrega lo conserva) y `restore` (nuevo); solo el reinicio del aterrizaje lo borra. Ningún paso del aterrizaje lo reescribe.

### Integración perezosa

Un PR que espera recibe de `landing_step` solo `wait` o `none`, y el poller no lo pone en `found` ni en `lands` (tampoco como candidato `resume_owed`, `unstarted` o `stranded_now`). Su única lectura es el `merge-tree` (`git merge-tree --write-tree`, solo lectura): limpio, no hay `sync_master`, ni chequeos, ni revisión; con conflicto, nada hasta ser Cabeza; ilegible, nunca un pase de modelo (invariante 9). La Cabeza se evalúa una vez contra el master actual: `merge_ci` si el producto declara `ci:`, los chequeos del merge si no; un merge-tree limpio no pide `sync_master`. Si master se mueve en esa ventana, solo la Cabeza re-integra.

«Integrado exactamente una vez» se lee como: una vez por PR mientras es Cabeza contra el master que ve; un PR que se vuelve Cabeza con conflicto recibe exactamente un `sync_master`. Un master que se mueve de nuevo durante la ventana de la Cabeza es otra integración de la Cabeza, nunca de los demás.

### Tareas de una persona

`HUMAN_OWNED_REFUSALS` (`domain/landing.py`) es la única lista de negativas que dejan la tarea a una persona; `landing_step` y `waits_on_human` la leen. Una Cabeza escalada (o con `needs-human`, o parada) no bloquea: sale del orden y la segunda aterriza. Un diagnóstico atascado (`stranded`, GH-257: nadie fue avisado) es del sistema: `land` lo libera y lo reintenta, así que `waits_on_human` lee su documento sin `escalated`, igual que el de una escalación que el dueño ya liberó (el documento como lo dejaría `landing_plan.release_patch`). Ambos entran por el documento que lee la misma función; el poller no repite su definición.

### Ancla del turno

El poller (segunda fase de `gather_merges`) es el único que escribe `head_since_at` y `head_since_head` por `Documents.record_closure`, cuando la Cabeza cambia o no tiene ancla. `with_ci` cuenta la espera de CI desde el mayor entre el ancla de hoy y `head_since_at` si `head_since_head` coincide con el head. Una escritura perdida por un `save` concurrente se vuelve a escribir la vuelta siguiente con un instante posterior: solo atrasa el ancla, es decir, cuenta menos espera; nunca adelanta un `diagnose`.

### Aterrizaje manual

`agentic land --issue N` sobre una tarea que no es la Cabeza corre igual y dice una vez `not the head of the landing order: run by the owner`. Calcula el orden con la misma función que el poller (`evaluate_landing_order`).

### Negativas y pasos

Cada negativa de `MergeRefusal`, con el paso de la Cabeza (`landing_step` con `turn="head"`) y el de quien espera (`turn="waiting"`). Quien espera nunca llega a un presupuesto, un pase, un tramo ni un reinicio.

| Negativa | Cabeza | Espera |
| --- | --- | --- |
| `pr_not_open` | `none` (de una persona; no es Cabeza) | `none` |
| `eval_set` | `none` (de una persona; no es Cabeza) | `none` |
| `perf_unverified` | `none` (de una persona; no es Cabeza) | `none` |
| `criteria_over_cap` | `none` (de una persona; no es Cabeza) | `none` |
| `criteria_unreadable` | `none` (de una persona; no es Cabeza) | `none` |
| `ci_untrusted_no_dispatch` | `none` (de una persona; no es Cabeza) | `none` |
| `not_ready` | `none` (aún no está en el aterrizaje) | `none` |
| `adr_number_taken` | `renumber`, `apply_adr_decision`, `escalate_adr` o `none` | `wait` |
| `not_approved`, `head_not_reviewed` | `re_review` (o `diagnose` agotado el presupuesto) | `wait` |
| `open_findings_blocking` | `fix`, `settle` o `escalate_ledger` | `wait` |
| `open_findings` | `fix_important` o `file_followups_and_land` | `wait` |
| `eval_set_unreadable`, `ci_missing`, `ci_unreadable` | `wait`; agotada la ventana, `diagnose` o `land_slice` | `wait` |
| `ci_blocked_by_conflict`, `ci_stale_exhausted`, `attempts_exhausted`, `merge_conflict` | `sync_master` (o `diagnose` agotado el presupuesto) | `wait` |
| `ci_no_verdict` | `escalate` (o `wait` si ya se liberó) | `wait` |
| `ci_unknown_names` | `escalate` una vez por (head, nombres), luego `none` | `wait` |
| `ci_failed`, `checks_failed` | `rerun`, `sync_master`, `fix`, `escalate` o `diagnose` | `wait` |
| `merge_failed` | `diagnose` o `land_slice` | `wait` |
| `master_moved` | `wait` | `wait` |

### Flujo de ADR (GH-579/582/585)

Corre solo para la Cabeza: `adr_number_taken` da `renumber` o `escalate_adr`; un PR que espera con colisión espera; una Cabeza con `escalate_adr` pendiente de dueño sale del orden y no bloquea.

### Rendimiento

Las lecturas no crecen salvo en una tarea escalada: una `assess_merge` y una lectura del issue por tarea entregada (más los comentarios de un diagnóstico atascado y, en una tarea escalada, la lectura de la liberación, que la Cabeza repite en su paso), lineales en los PR que esperan; los despachos son O(1) por producto.

### Límites conocidos

Merges fuera del orden (dependabot, el dueño, tramos aterrizados) por encima de `MERGE_ATTEMPTS_MAX` / `CI_STALE_PAIRS_MAX`; documentos en vuelo con `attempts == 3` reciben un `sync_master`; una ventana de CI por PR, en serie.

## Adenda GH-621: presupuesto de la Cabeza

Una Cabeza que no avanza no retiene el orden. Cada miembro lleva el tiempo que fue Cabeza (`head_charged_s` más el tramo desde `head_seen_at`, acotado por `GAP_MAX` = 15 min, para no cobrar un poller parado) y los pasos sin resolver sobre su sha. Al llegar a `HEAD_BUDGET` (45 min) o `HEAD_STEPS_MAX` (2) cede: pasa detrás de todo el que no cedió y su cuenta vuelve a cero. Niveles, el primero que coincide gana: (1) quien conserva el turno (ocupado y visto como Cabeza dentro de `GAP_MAX`); (2) pase vivo entre los que no cedieron; (3) `landing_queued_at` más viejo entre ellos; (4) los que cedieron, menos cesiones primero. Una Cabeza ocupada (hijo vivo) o con solo el merge pendiente no cede: la acotan el vigía de estancamiento (ADR-0057) y el tope por intento.

**Tiempo observado.** Solo cuenta lo que el poller vio. `landing_order.resumed` (una vez por evaluación, antes de `advance`) devuelve el turno a la Cabeza ocupada que quedó sin observar por una ronda retenida o un poller parado, sin cobrarle ese hueco. `landing_order.turn_patch` decide qué claves `head_*` se escriben (la escritura de `head_seen_at` se regula a cada `HEAD_SEEN_EVERY`), y `_record_turn` en `poll.py` es el único escritor, con `record_closure`; el reinicio del aterrizaje solo las borra. Una ronda retenida no observa nada. Cada cesión agrega `{at, head, reason}` a `head_yields` (las últimas 10, idempotente por turno) y se dice en una sola línea, solo tras escribir.

**Lectura de aceptación.** El segundo PR llega a ser Cabeza dentro de un `HEAD_BUDGET` de tiempo observado de la Cabeza, más su propio aterrizaje.

**Límites.** El límite de pasos no ve ciclos que cambian el sha: el freno es el presupuesto de tiempo. La rotación está acotada en el orden, no en el gasto; lo que frena el gasto son los presupuestos de aterrizaje de cada tarea. Una Cabeza libre paga a lo sumo `GAP_MAX` por retención. Un `save` completo de un hijo vivo puede pisar una escritura del poller con un estado anterior: solo cobra de menos.

## Adenda GH-681: el Carril rápido

Mientras la Cabeza mantiene el turno con un hijo vivo que integra (`land_model` o `role`, `landing_order.INTEGRATING_KINDS`; nunca `merge` ni `land_checks`), a lo sumo un pull request que no es la Cabeza puede bajar por el camino normal de merge: decisión `merge` sin backoff, limpio, que contiene el master actual y con rutas disjuntas de las de la Cabeza. El predicado y sus siete razones viven solo en `domain/landing_order.py` (`lane_ready`, `lane_reason`, `Order.lane`); `application/landing_lane.py` solo transcribe los hechos (un fallo de lectura es `None`, nunca `False`) y `poll.py` los pasa y dice el resultado: la línea `fast lane behind busy #H` y `waiting (clean, <razón>) behind #H`. `agentic land` no abre carril: solo lee la Cabeza.

- **Un merge por movimiento de master**, sin tope por turno: tras el merge del carril ningún otro miembro contiene el master nuevo hasta sincronizarse, así que no hay cadena.
- **Una Cabeza que se ve como Cabeza en la misma ronda en que queda ocupada** espera una ronda: sin `head_seen_at` no mantiene el turno (`holds_turn`).
- **Sin red nueva**: una lectura `tracker.pull_request` de la Cabeza por ronda; el resto es git local (`is_ancestor`, `touched_paths`). No se usan `fetch_commit`, `contains`, `changed_paths` ni `pushed_head`.
- **Costo**: rondas × miembros listos en llamadas locales de git (una o dos por candidato), más una lectura del pull request por ronda. Sin Cabeza que integre no se lee nada.
- **Presupuesto**: el carril se abre solo si a la Cabeza le quedan al menos `LANE_SYNCS_MIN` = 2 sincronizaciones (`LANDING_SYNCS_MAX` menos las `sync_master` de la época, por tarea y no por sha): cada merge del carril le cuesta una `sync_master`, y otra queda para su propio movimiento.
- **No escribe la decisión**: ninguna clave de un documento y nada se agrega a `landing`; `_record_turn` recibe lo mismo que antes.
- **Registro informativo (parte 2)**: el poller anota la admisión (`lane_admitted`) en el documento del miembro y, cuando el miembro se mergea por el verbo de merge sobre el mismo `pr_head` y `master` (`auto_merged_at` posterior a la admisión), el merge en `lane_merges` del documento de la Cabeza (`lane_recorded` marca al miembro). Vive fuera de `landing` porque `rules.landing_pass` lee la última entrada de esa lista y `landing_order.unproductive_steps` cuenta sus entradas: una entrada más cambiaría decisiones. Ninguna decisión lee estas claves. `not_lane` significa «no demostrablemente un merge del carril» (otro sha, o el master se movió entre la admisión y el merge) y nunca es un conteo de merges de la Cabeza. Solo se anota un merge cuyo documento se escribió en los últimos 7 días (`LANE_RECORD_WINDOW`); la Cabeza o el miembro con un hijo vivo no se escriben y quedan para otra ronda.

Riesgos conocidos:

- Rutas disjuntas pueden romperse juntas: lo detecta el CI de la Cabeza en su `sync_master`.
- Hay una ventana de segundos entre leer el hijo vivo y lanzar el merge; la acota `master_moved`.
- Las rutas de la Cabeza son las del head empujado: una resolución aún no empujada puede pisarse con el miembro del carril.
- `role` cuenta como integrando de más, igual que los pases de `land_model` que no sincronizan (`re_review`, `fix`, `diagnose`); cada uno cuesta como mucho una sincronización.
- Uso esperado bajo: casi toda tarea toca `CONTEXT.md` o `docs/adr/`, así que `paths overlap` será frecuente. Se mide en las líneas del poller, comparando `paths overlap` con `fast lane`.

## Adenda GH-975: el Carril rápido admite saltos que piden evidencia fresca

Con la integración perezosa (GH-588), un pull request que espera no contiene el master actual, así que `rules.auto_merge_decision` le da `ci_run` (con `ci:`) o `run_checks` (sin `ci:`), nunca `merge`, y el carril de GH-681 no lo veía: el 18-nov la Cabeza en re-integración retuvo hasta seis pull requests limpios y aprobados durante horas. El carril admite ahora `landing_order.LANE_DECISIONS`, un conjunto cerrado de pares `(kind, reason)`: `("merge", None)`, `("ci_run", None)` y `("run_checks", None)`. Ningún `refuse` (tampoco `ci_untrusted_no_dispatch`, `ci_stale_exhausted` ni `ci_no_verdict`) y ningún `wait` entra; `lane_decision_of` es el único que admite.

- **Qué se reemplaza.** «Un merge por movimiento de master, sin cadena» pasa a **un merge por ronda, con la evidencia del verbo de merge sobre el par (head, master actual)**. El predicado deja de exigir que la rama contenga el master (`holds_master` queda como hecho informativo): exige `clean is True` contra el master actual de la ronda, y la seguridad no cambia, porque el hijo `merge` corre la misma puerta de siempre (ADR-0045, adenda GH-463): `merge_ci` fresco sobre el par con `ci:`, los chequeos locales sobre el par sin él. A lo sumo hay un merge por ronda (la corrida exenta es una sola) y el siguiente se juzga contra el master nuevo en la ronda siguiente.
- **Quién decide.** Todo vive en `domain/landing_order.py` (`LANE_DECISIONS`, `lane_ready`, `lane_reason`, `_lane`). `Member.merge_now` pasa a `Member.lane_decision` (`merge`, `ci_run`, `run_checks` o `None`: no admitido) y un `Member.not_candidate` (`not_merge_ready`, `backed_off`) dice por qué un miembro limpio no es candidato; las dos son razones nuevas de `LaneReason` y salen de hechos que la ronda ya calculó, sin lecturas de git. `holds_master_unknown` y `lacks_master` quedan en el tipo para no romper datos ya escritos, pero ningún miembro las tiene ya como obstáculo.
- **Se mantienen** `paths_overlap`, `stack_held` (un hijo apilado nunca salta a su padre, GH-838), `waits_on_human`, `INTEGRATING_KINDS`, `LANE_SYNCS_MIN` = 2 sobre `LANDING_SYNCS_MAX` = 6 y el presupuesto de la Cabeza. La cadena de saltos la corta sola `head_sync_budget`: cada salto le cuesta una `sync_master`, y el carril se cierra cuando le quedan menos de 2.
- **La Cabeza conserva su lugar.** Ocupada no cede (`over_budget`). Al entregar, su hijo integrador termina y el carril se cierra en esa ronda (`head_not_integrating`); la Cabeza es la siguiente en mergear y espera, como mucho, el único salto que ya estaba vivo. Ningún salto produce una cesión (`head_yields`).

Qué hijos de la Cabeza abren carril:

| Hijo de la Cabeza | ¿Abre carril? |
|---|---|
| `land_model`: `sync_master`, `fix`, `re_review`, `diagnose`, `apply_adr_decision` | sí (integra) |
| `role` tras un conflicto | sí (integra) |
| `merge` | nunca: juzga un par fijo |
| `land_checks`, `rerun`, `fix_pr_body` | nunca |
| una Cabeza que solo espera CI | nunca: sin hijo vivo no mantiene el turno |

Costo de la Cabeza: a lo sumo un salto vivo al entregar, una sola vez por entrega. Las lecturas locales de git (`is_ancestor`, `touched_paths`) crecen linealmente con los candidatos: una o dos por candidato y ronda.

Riesgos conocidos:

- `paths_overlap` puede seguir dominando: casi toda tarea toca `CONTEXT.md` o `docs/adr/`. Una regla de «misma ruta, pero git une limpio» sería otra tarea con otro ADR.
- Un salto le cuesta a la Cabeza una `sync_master`, que puede chocar con su resolución en curso.
- La evidencia del 18-nov no traía razones: no se pudo confirmar retroactivamente qué condición dominó.

## Adenda GH-885/GH-895: la nota de rechazo del poller

Un pull request de una persona nunca es Cabeza y el verbo de merge no lo toca mientras espera, de modo que una negativa que solo una persona puede resolver quedaba muda. En el bloque `refuse` de `gather_merges` (`poll.py`), el poller comenta ahora las cuatro razones de `refusal_note.POLLER_NOTED` (`perf_unverified`, `criteria_unreadable`, `criteria_over_cap`, `stack_base_orphaned`), una vez por par (head, razón), para la Cabeza y para un pull request que espera y es de una persona.

- **Cuándo actúa**: solo si no es `dry_run` (parámetro con nombre y sin valor por defecto, en `gather_merges` y en todo lo que está en el camino a `note_refusal`), la ronda no está retenida, `at_work(task_id)` es falso (un hijo vivo o un lock), la razón está en `POLLER_NOTED`, `facts.pr_head` existe y el par guardado en `refusal_noted` difiere (el head por `rules.same_commit`, la razón por igualdad). El head que se compara, se pasa y se registra sale solo de `facts.pr_head`.
- **Qué hace**: lee el hilo una vez con `read_comments` (si falla, dice `refusal note unread` y nada más). Si `said(bodies, pr_head, reason)` no comenta; si no, llama a `note_refusal`. Un `TrackerFailure` se suma a `tracker_failures` desde una carga fresca de `ports.documents.load` (no desde la lectura cruda del inicio de la ronda) y no se escribe `refusal_noted`; en los demás casos se escribe `refusal_noted` (`refusal_noted_record`) con `record_closure` y se dice `refusal noted: <razón>`. Un `ValueError` u `OSError` de `record_closure` se dice en una línea y la ronda sigue: la siguiente reintenta.
- **Sin línea `Landing:`**: el poller nunca publica una línea `Landing:` ni llama a `_announce_step` o `_landing_step`. El paso sale de `landing_plan.step_for` con el `turn` de la propia fila y la frase de cierre solo de `closing_for`; bajo `verdict_sync_due` el comentario no lleva cierre y el poller no anuncia el paso.
- **Memoria**: el hilo del issue es la memoria; `refusal_noted` solo evita la lectura. El poller salta con `said` (cualquier comentario previo del par, siempre); el verbo de merge solo cuenta el último comentario de negativa. Son dos reglas distintas y deliberadas: con las razones A, B, A en el mismo head hay dos comentarios y tres registros. Un comentario borrado no se repone para un par ya registrado.
- **Costo**: cero llamadas mientras el par no cambia; una ráfaga única en la primera ronda tras el despliegue, lineal en los pull requests de personas que tienen una de las cuatro razones; después, una lectura por par cambiado y, como mucho, un comentario del poller por razón y head. Una lectura o un comentario fallido se reintenta en la ronda siguiente, a lo sumo una lectura y un comentario por pull request de persona y ronda.

## Adenda GH-1213: hasta tres carriles

El carril de GH-681 y GH-975 casi nunca se abría: el predicado exigía que la Cabeza mantuviera el turno con un hijo vivo que integra, y en el poller de apostrophe, en 24 h, la razón `head not integrating` apareció 1274 veces (contra 140 `clean`, unas 130 `paths overlap` y 103 `not merge ready`). El resultado fue un aterrizaje de un pull request cada una hora y media a dos por producto. Esta adenda reemplaza dos cosas de esas adendas: la condición de una Cabeza que integra (`head_not_integrating`) y el carril único. Todo lo demás de GH-681 y GH-975 se mantiene: las decisiones que entran (`LANE_DECISIONS`), la evidencia fresca del verbo de merge sobre el par (head, master actual), `stack_parent_unmerged`, `waits_on_human` y el registro informativo.

- **Hasta `LANES_MAX` (3) carriles.** `landing_order.lanes` elige, en orden de `(queued_at, issue)`, los miembros que son `lane_ready` y cuyas rutas son disjuntas de las de la Cabeza y de la unión de los carriles ya elegidos (`Order.lanes`). Una ruta desconocida nunca es disjunta. Quien se queda fuera dice por qué con los valores nuevos de `LaneReason`: `lane_overlap` (sus rutas chocan con otro carril ya elegido) y `lanes_full` (ya hay `LANES_MAX`), además de `no_head` y `head_merging`.
- **Cuándo se abren carriles.** Ya no importa qué hace la Cabeza, sino qué puede todavía hacerle al master (`_head_obstacle`):

| Estado de la Cabeza | ¿Abre carriles? | Razón que dicen los miembros |
|---|---|---|
| no hay Cabeza | no | `no_head` |
| rutas de la Cabeza desconocidas | no | `head_paths_unknown` |
| le quedan menos de `LANE_SYNCS_MIN` sincronizaciones | no | `head_sync_budget` |
| `Member.head_merging`: su decisión de merge es una de `LANE_DECISIONS` | no | `head_merging` |
| un hijo `merge` o `land_checks` suyo en `lands` | no | `head merging` (`lanes_open` con `head_exempt`) |
| ocupada integrando (`land_model` o `role`) | sí | |
| ociosa (sin hijo vivo, por ejemplo esperando CI) | sí | |

- **Serialización por la única Corrida exenta.** Los carriles no agregan concurrencia de merges: cada merge sigue siendo un hijo `merge` exento del tope, a lo sumo uno vivo por máquina y uno arrancado por ronda (Cola exenta). Con tres carriles abiertos, los otros esperan su ronda y cada uno se juzga contra el master nuevo en la ronda siguiente.
- **Protección de la Cabeza.** Si el propio merge de la Cabeza es el hijo exento de la ronda, ningún carril se abre, para que no se lo coma. `poll.py` arma `head_exempt` con `Member.head_merging` (el verbo está por actuar sobre su decisión) o con un hijo suyo en `lands` que `rules.counts_against_cap` dice que no cuenta (`merge`, `land_checks`); `landing_order.lanes_open(lane_issues, head_exempt)` devuelve entonces `()` y los miembros dicen `waiting (clean, head merging) behind #H`.
- **`LANE_SYNCS_MIN` para toda Cabeza.** El mínimo de dos sincronizaciones ya no es solo de la Cabeza que integra: cada merge de un carril le cuesta una `sync_master`, esté ocupada u ociosa, y otra queda para su propio movimiento. La cadena de saltos la sigue cortando `head_sync_budget`.
- **Costo.** Lineal en los miembros que esperan (una o dos lecturas locales de git por candidato y ronda: `is_ancestor`, `touched_paths`), más la lectura del pull request de la Cabeza que ya había por ronda. La admisión se refresca por cada par `(pr_head, master)`. Sin candidato no se lee nada.
- **Observabilidad.** Solo texto del poller, ninguna métrica y ningún documento nuevo. La línea de un carril abierto es `fast lane beside #H (<hijo de la Cabeza>|idle, <decisión admitida>)` (reemplaza a `fast lane behind busy #H`); un miembro limpio sin carril dice `waiting (clean, <texto>) behind #H`, con el texto de `LANE_TEXT` para cada `LaneReason`. `head_not_integrating`, `holds_master_unknown` y `lacks_master` se conservan en el tipo para leer lo ya escrito, pero ya nada las produce.

Riesgos conocidos:

- Rutas disjuntas pueden romperse juntas: con tres carriles en vez de uno, el CI de la Cabeza en su `sync_master` ve más cambios a la vez y el riesgo crece con el número.
- `paths_overlap` puede seguir dominando: casi toda tarea toca `CONTEXT.md` o `docs/adr/`, y los carriles solo ayudan cuando las rutas realmente no chocan.
- Cada merge de un carril le cuesta a la Cabeza una `sync_master`, que puede chocar con su resolución en curso; el tope lo pone `LANE_SYNCS_MIN`.

## Adenda GH-1229 (parte 1b-ii): el poller registra el conflicto de cualquier miembro del orden

El poller escribe `merge_conflict` (con las rutas en conflicto) para cualquier miembro del orden entregado, no solo para la Cabeza, con un solo caso de uso (`application/conflict_record.py`): sondea con `Workspace.merge_conflicts` hasta `CONFLICT_PROBES_MAX` pares `(head, master)` nuevos por ronda y registra los que chocan, así un pull request entregado se entera de su conflicto minutos después de que se mueva master y no cuando llega a ser Cabeza.

- **Es un hecho, no un paso.** Un miembro que espera no queda integrado, revisado ni aterrizado por esa escritura. `landing_order` no la lee; ninguna decisión lee el registro ni el memo salvo a través de `rules.merge_conflicts_from`.
- **El memo.** Los veredictos sondeados (limpio, conflicto, no leído) viven en el acarreo del bucle del poller, como `TerminalMemo`; nunca en un archivo ni en el documento. Lo no leído nunca se sirve como limpio y vence tras `UNREAD_TTL_ROUNDS`. `read_conflicts` sirve del memo un veredicto del par exacto (fuente `probe`) y el carril de merge toma así su chequeo de limpio sin sondear de nuevo.
- **La guarda.** No hay lock nuevo: el lock muerto de un comando nuevo se leería como Corrida interrumpida y gastaría retomas. La escritura corre dentro de `registry.exclusive()`, después de los pases de decisión y antes de `execute`, y salta la tarea con un hijo vivo, con cualquier registro de lock (vivo o muerto) o con una acción en la ronda. El documento se recarga antes de escribir; un registro que ya aplica al par solo se reemplaza para sumarle `paths`, y el de otro par se reemplaza. Una ronda retenida o en seco no sondea ni escribe: solo poda el memo.
- **Exclusión de mejor esfuerzo.** Frente a un `run` o `merge` manual en la ventana de milisegundos es la misma exposición que ya tienen los demás escritores del poller: el peor caso es una escritura perdida, que la ronda siguiente repite.
- **Costo.** Hasta 10 `fetch` (solo de los shas que faltan) más `merge-tree` y hasta 10 `record_closure` por ronda, lineal en los pull requests entregados cuyo par es nuevo tras un movimiento de master; ninguna llamada `gh`, ninguna señal de medición nueva, solo líneas `agentic: poll: conflicts: …` con contadores.

## Adenda GH-1311: el carril de conflicto

Un miembro que no es la Cabeza y choca con master puede resolver su propio conflicto en paralelo; ver el [ADR-0117](0117-carril-de-conflicto-entradas-en-landing-y-vistas-separadas.md).

## Adenda GH-1335: el poller ejerce el carril de conflicto

Desde GH-1335 el poller abre carriles de conflicto: un miembro del orden que no es la Cabeza y choca con master resuelve su propio conflicto en paralelo con una corrida de modelo (`sync_master`, `conflict_lane_round.LANE_STEP`). Las entradas de `landing` y la prioridad de la puerta son las del [ADR-0117](0117-carril-de-conflicto-entradas-en-landing-y-vistas-separadas.md) y del [ADR-0118](0118-las-entradas-de-carril-de-conflicto-comparten-la-lista-landing.md); esta adenda no las repite.

- **Quién lo elige.** `poll._conflict_lanes` arma los miembros con `conflicts`, `conflict_refusal` y `backed_off`, les pide las rutas a `landing_lane.conflict_paths` y llama a `landing_order.advance(..., free_slots=free, cap=cfg.max_conflict_lanes)`; la respuesta es `Order.conflict_lanes`. Un miembro con un pase de aterrizaje vivo (`Member.live_pass`) no es elegible, así que un carril nunca se abre sobre un pase vivo (`test_a_member_with_a_live_pass_gets_no_conflict_lane`), ni uno cuyas rutas se pisan con las de la Cabeza. Los miembros que el poller evalúa para esto salen de `poll._lane_members`.
- **El tope.** `AGENTIC_MAX_CONFLICT_LANES` es el campo `max_conflict_lanes` de `Configuration` (`int | None`, `ge=0`, con el prefijo `AGENTIC_`). Sin definir (`None`) valen todos los cupos libres; `0` apaga los carriles (`poll._lanes_on`, `test_a_zero_cap_or_no_conflict_gives_the_same_lines_and_the_same_plan`). Los cupos son `min(free_slots, cap)`.
- **Retomas primero.** `conflict_lane_round.retakes` reabre los carriles que ya tienen entrada abierta (`rules.lane_open`) y `conflict_lane_round.free_slots` descuenta esos cupos; con lo que sobra, `conflict_lane_round.new_lanes` abre los nuevos. Una retoma no gasta sesión (`test_a_lane_retake_gives_a_land_and_spends_no_session`). El `land` de un carril lleva el turno `conflict_lane` que decide `conflict_lane_round.land_turn`.
- **Sesiones.** Cada tarea admite `CONFLICT_LANE_SESSIONS_PER_SHA` (1) por sha de upstream y `CONFLICT_LANE_SESSIONS_MAX` (2) en total, contadas por `landing.conflict_lane_sessions` (`test_a_member_whose_sha_spent_its_lane_sessions_gets_no_second_sync_master`).
- **Solo cupos comunes.** `rules.poll_plan` emite los carriles con `conflict_lane_actions` después del `land` de la Cabeza, de las retomas y de las reanudaciones: un carril no entra en `model_lands`, `land_plain`, `land_on_headroom` ni `land_total` y nunca usa `LAND_HEADROOM` (`test_the_headroom_slot_is_never_given_to_a_lane`).
- **Ritmo de lanzamiento.** Antes de cada carril `conflict_lane_actions` consulta el mismo ritmo de gasto que los lanzamientos (`_pace_admits`) y el primer rechazo corta los demás; los lanzamientos que vienen después cuentan al carril como corrida viva (`test_the_pace_stops_the_lanes_and_later_launches_see_the_lane_as_live`).
- **Sin Espera de aterrizaje ajena ni pausa de cuenta.** Con `others_landing` (la `LandWait` fresca de otro producto, la que mira `rules.holds_launches` en los lanzamientos) o con `account_paused`, `conflict_lane_actions` no da ningún carril (`test_others_landing_or_a_paused_account_gives_no_lane`).
- **Nunca un `Deferred`.** Un carril que no encuentra lugar se descarta; no hay `Deferred` de carril. Después del plan, `conflict_lane_round.lines` imprime la línea de carril de cada candidato con cupo y su línea de espera guardada para el resto.
- **El orden de merge no cambia.** Los carriles resuelven conflictos; mergean únicamente la Cabeza y los Carriles rápidos de `landing_order.lanes`. Los dos carriles comparten miembros pero no cupos: el carril rápido es un hijo exento y `fast` solo excluye miembros.
- **Regresión conocida.** Una Cabeza que heredó un pase de carril (la última entrada de `landing` es de carril y su `lanes_seen` es menor que el conteo crudo, `rules.lane_last`) pide la prioridad `SUBTASK` en la puerta (`develop.py` pasa `rules.lane_last(state)` a `gate_priority`) hasta que su primer paso de Cabeza la sella (`application/landing._stamp_head_turn`, `landing.stamp_head_turn`, ADR-0118). Lo que cubre un test es el sello (`test_a_head_turn_after_a_lane_entry_that_reuses_its_entry_leaves_lane_last_false`); la ventana previa al sello no tiene un test que la fije.
- **Los carriles no consultan `can_start`.** `github_budget.can_start` no tiene llamador fuera de sus tests, y el aterrizaje de la Cabeza tampoco lo consulta: el presupuesto de la cuenta es solo orientativo (desconocido o vencido deja arrancar). Lo que frena a un carril son `account_paused` y la pausa `github_rate_limit` que ya existe para cualquier corrida. Ningún test fija que un carril no consulte `can_start`.
- **Costo.** Una corrida de modelo (`sync_master`) por carril, acotada por `min(free_slots, cap)`: crece en línea con la cantidad de carriles.
