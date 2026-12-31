# Aterrizaje

Qué hace el sistema con un pull request aprobado cuyo merge `auto_merge_decision` rechazó,
en vez de dejarlo al humano (ADR-0048, [el sistema aterriza sus propios pull requests](../../adr/0048-el-sistema-aterriza-sus-propios-pull-requests.md)).
Un Aterrizaje no es una Reanudación: una reanudación retoma una corrida cortada, un
aterrizaje trabaja sobre un pull request ya entregado (glosario en
`agentic/core/process/CONTEXT.md`).

```mermaid
sequenceDiagram
    participant Poller
    participant Merge as agentic merge
    participant Land as agentic land
    participant Table as landing_step
    participant Doc as Task document
    participant GitHub
    Poller->>Merge: spawn merge --issue N
    Merge->>GitHub: auto_merge_decision
    Merge->>Merge: BatchCover, only on ci_run: a covered member merges with no fresh run
    GitHub-->>Merge: refusal (CI, findings, master moved...)
    Poller->>Land: spawn land --issue N
    Note over Land: --turn head (default); --turn conflict_lane (inert until GH-1335) skips recovery and release, takes only sync_master and marks its entry as the lane's
    Land->>Land: take run lock, register under the run kind
    Land->>Table: landing_step(refusal, facts, spent)
    Table-->>Land: one step within the budgets
    Land->>Doc: record the step in the landing list
    alt wait
        Land->>Land: nothing to do, next round decides again
    else sync_master, re_review, fix, rerun
        Land->>GitHub: bring upstream, review, fix or rerun CI
        Land->>Land: when the technical stage reopens, mark, release the lock, spawn resume --from-document and wait for it to start
    else file_followups_and_land
        Land->>GitHub: open follow-up issues, merge
    else adr_number_taken
        Land->>GitHub: on a product that names ADRs by date (adr_naming dated) renumber renames the numbered ADR to yyyymmdd-slug, regenerates the docs and pushes once, never apply_adr_decision; on a numbered product renumber when the rule can decide; else apply_adr_decision on its own when the rule settles the collision and no question was ever asked (adr_auto_due); else escalate_adr asks the human once, whose decision gives apply_adr_decision, otherwise none
    else ci_unknown_names
        Land->>GitHub: escalate once per (head, names) as a planning defect, no budget spent, then none
    else budget spent, ledger only
        Land->>GitHub: escalate_ledger asks the human once, then none
    else budget spent, a clean slice exists
        Land->>GitHub: land_slice lands what is approved, or waits while a landing batch holds it
    else budget spent, no slice
        Land->>Land: diagnose, then sync_master, restart or escalate
    end
    Land-->>Poller: result printed, lock released (already released if it spawned a resume)
```

## Paso por paso

1. **El rechazo.** `agentic/cli.py:_merge` pregunta a
   `agentic/core/process/domain/rules.py:auto_merge_decision` si mergear. Cuando dice que no,
   el motivo es uno de los rechazos de la tabla del ADR-0048: CI sin terminar o roto,
   hallazgos abiertos, cabeza no revisada, master movido, intentos agotados.
   Una espera tras un 5xx de GitHub al mergear (GH-1518,
   `agentic/core/process/domain/rules.py:merge_delay_left`) no es un rechazo sino un `wait` de la
   decisión: no empieza ningún aterrizaje.
   Uno de ellos es `open_escalation` (GH-784): una pausa de tracker, `owner_decision_unbuilt` o un
   `Escalated:` vivo (`agentic/core/process/application/merge.py:escalation_hold`). Es del humano:
   el aterrizaje no hace nada y el poller imprime `left to the human: open_escalation`.
   Un hilo del issue que no se pudo leer ya no es `open_escalation`: da `thread_unread`
   (`agentic/core/process/domain/rules.py:auto_merge_decision`, que lo arma una sola vez en
   `agentic/core/process/application/poll.py:_merge_facts` solo si el hilo hacía falta). Esa tarea
   no es de nadie: `agentic/core/process/domain/landing.py:landing_step` da `wait`, no escribe
   ninguna entrada y la ronda siguiente vuelve a leer; una Cabeza cuya lectura sigue fallando cede
   por `HEAD_BUDGET`.
   La excepción: mientras el propio aterrizaje tiene una pregunta abierta (el documento está
   `escalated`, o su última escalación no tiene `released_at`) la retención no actúa, porque el
   aterrizaje la libera por el rechazo que la causó.
   Tres rechazos son de una tarea apilada (GH-855, GH-859; `agentic/core/process/domain/stacking.py:refusal`
   es su única tabla de verdad; `stacking.facts_of` arma los hechos sin leer y no da nada para un
   documento sin `stack_parent`, que no hace ninguna lectura y decide como siempre): `stack_parent_unmerged` (el padre no llegó al upstream, o
   no se pudo leer la ascendencia) da `wait`: una Cabeza lenta cede por `HEAD_BUDGET`; si una
   cabeza que necesita (la del padre o la del propio hijo) no se puede traer, la espera vence a las
   12 h (`stacking.py:STACK_UNFETCHABLE_WAIT`, GH-885) y `landing_step` da `escalate` (clase
   `questions`); `stack_restack_due` (el padre aterrizó y el hijo no tiene su cabeza) da
   `sync_master`, un solo merge de master, nunca un rebase; `stack_base_orphaned` (registro ilegible,
   o padre reconstruido, cerrado como NOT_PLANNED o fusionado con squash) es del humano y da
   `none`, con una frase fija en el comentario del rechazo. Un padre fusionado con squash o rebase
   deja al hijo huérfano: sólo un merge commit conserva la cabeza registrada. Una tarea apilada
   con un presupuesto agotado nunca va a `diagnose`, `land_slice` ni a un reinicio: responde
   `escalate`, con un texto fijo por rechazo (`landing.py:STACK_ESCALATION`), sin palabras del
   padre, del issue ni del registro. Tampoco corta un slice: `slice_or_restart` responde
   `no_clean_slice` sin mirar ninguna unidad, y `slice_facts` de una tarea apilada nunca mergea.
   La entrada `escalate` de `stack_parent_unmerged` (GH-885) lleva `stack_since`, el `since` del reloj
   `stack_unfetchable` por el que se pidió, y `landing.already_dispatched` la toma como ya
   despachada sólo para ese reloj: tras liberarla con la cabeza todavía sin poder traerse, el reloj
   nuevo vuelve a escalar sobre la misma cabeza. Quien no pasa `stack_since` (`merge`, `resume`) la
   lee siempre como tomada; una entrada sin `stack_since` se toma como antes.
   La liberación de ese escalado por restack agotado llega con una parte posterior; mientras tanto la
   salida es mergear a mano o relanzar.
   Los hechos del hijo apilado los lee el poller (GH-860): `agentic/core/process/application/poll.py:assess_merge`
   llama a `stack_facts` (`agentic/core/process/application/stack_facts.py`) solo cuando el par es
   aterrizable (el veredicto no es `unlandable`), todo rechazo anterior a la fila de apilado está
   descartado y `rules.stack_probe_wanted` lo pide; lee el estado del issue del padre en el tracker
   y la ascendencia en git, tras comprobar que ambos objetos existen (un objeto ausente o un error
   de git queda desconocido, nunca `False`), y decide de nuevo. Las lecturas se memorizan en un
   `StackMemo` sin valor por defecto, que `assess_merge`, `evaluate_landing_order` y
   `gather_merges` reciben como parámetro: uno por ronda en `poll.py:run_once`, de modo que los
   hijos de un mismo padre comparten la lectura, y uno nuevo por llamada en `landing.py:land`
   (una para `_note_order`, otra para `_land`) y en `resume.py`. El verbo `merge`
   (`agentic/core/process/application/merge.py:merge_task`, GH-876) lee los mismos hechos a través
   de `stack_facts` con su propio `StackMemo` por llamada, compartido por sus nuevas decisiones,
   bajo la misma guarda menos el término `unlandable`.
   La espera de una cabeza que no se puede traer (GH-885) la corre el poller: `stack_facts` fija
   `heads_fetched` según las dos comprobaciones de existencia; `poll.py:assess_merge` recibe el `now`
   de la ronda (lo pasa `evaluate_landing_order`) y calcula una vez `stacking.unfetchable_patch` para
   un hijo apilado, con o sin sonda, y la lleva en `MergeAssessment.unfetchable` (`None` si no cambia
   nada); solo cuando `heads_fetched` es `False` llena `unfetchable_expired` y `unfetchable_since`
   desde el registro resultante, que `landing_step` lee. `poll.py:gather_merges` escribe el parche
   con `poll.py:_record_unfetchable` y `record_closure` en el registro `stack_unfetchable`
   `{head, since}` (clave de `document.py:RECORD_KEYS`), solo en una ronda que no está retenida y
   nunca para una tarea ocupada o con lock, que se comprueba otra vez al escribir; un documento sin
   `stack_parent` no lee ni escribe nada. Al vencer la espera, `landing_step` devuelve `escalate`
   con `LandingStep.stack_since` (el `since` del registro); `agentic/core/process/application/landing.py` lo escribe como
   `stack_since` en la entrada `escalate` de `landing` (`LandingEntry.stack_since`), y
   `poll.py:_landing_step` y `landing_plan.py:pending` lo pasan a `landing.py:already_dispatched`,
   que cuenta esa entrada como tomada solo si el `stack_since` pedido es `None` o igual al suyo. Así
   una espera liberada por una persona, con la cabeza aún sin poder traerse, empieza otra de 12 h y
   escala de nuevo, mientras `merge.py` y `resume.py`, que no pasan el valor, la leen como tomada.
   **Cobertura de lote (GH-1481, [ADR-0121](../../adr/0121-lotes-de-aterrizaje.md)).** Antes de
   pedir una corrida fresca, y sólo cuando la decisión es `ci_run`,
   `agentic/core/process/application/merge.py:merge_task` pregunta una vez a
   `agentic/core/process/application/batch_cover.py:BatchCover`. Si un lote verde cubre al miembro,
   `agentic/core/process/domain/rules.py:_ci_run_decision` responde `merge` en vez de `ci_run` y no
   hay corrida propia; en cualquier otro caso sigue el camino de hoy.
   **El hijo de merge del lote (GH-1482).** `agentic merge --issue <dueño> --batch 12,15,18` mergea
   los miembros en orden (`agentic/core/process/application/merge_batch.py:merge_batch`), cada uno
   con `merge_task(batch_only=True)`: ahí la cobertura se pregunta también ante un `merge`, un
   miembro no cubierto termina como `batch_uncovered` sin checks ni corrida, y el primero que no se
   mergea corta el lote. Nada en producción lanza este hijo todavía.
2. **El poller lanza `land`.** `agentic/core/process/application/poll.py:gather_merges`
   reúne también los candidatos a aterrizar, pero solo los de la Cabeza del orden de aterrizaje
   de cada producto. `agentic/core/process/application/poll.py:evaluate_landing_order` (solo
   lectura) arma los miembros, aplica
   `agentic/core/process/domain/landing_order.py:resumed` una vez (la Cabeza ocupada que quedó
   sin observar conserva su turno sin pagar el hueco) y ordena con
   `agentic/core/process/domain/landing_order.py:advance` (`order`): una Cabeza que agota su
   presupuesto (`HEAD_BUDGET` de tiempo observado o `HEAD_STEPS_MAX` pasos sin resolver) cede y
   pasa detrás de los que no cedieron, salvo que esté ocupada o solo le falte el merge. El único
   escritor del presupuesto es `agentic/core/process/application/poll.py:_record_turn`, que
   escribe lo que decide `landing_order.py:turn_patch`, registra cada cesión en `head_yields` y
   dice una sola línea `landing order #N -> yielded` después de escribir; una ronda retenida no
   observa nada. Los demás PR esperan aprobados, con una
   sola línea `waiting`, y un `merge-tree` limpio no pide ningún pase (ADR-0090). La excepción es
   el Carril rápido (ADR-0090, adenda GH-681; GH-1213 parte 1): con las rutas de la Cabeza conocidas
   y la Cabeza sin merge en curso (`landing_order.py:_head_obstacle`), `evaluate_landing_order`
   lee los hechos con `agentic/core/process/application/landing_lane.py:lane_facts` y llama a
   `landing_order.py:lanes`; lo que sale va en `LandingRound.lanes` y `lane_reasons`
   (el predicado, el tope `LANES_MAX` y las razones son solo de `landing_order.py`). Hasta tres
   miembros disjuntos entre sí y de la Cabeza entran en `found` junto a ella, y `lanes_open`
   los deja fuera si la Cabeza es exenta o está mergeando. La línea es
   `fast lane beside #H (<hijo de la Cabeza>|idle, <decisión admitida>)` (la decisión es una de
   `landing_order.py:LANE_DECISIONS`) y sigue el camino normal de merge, de a un merge por ronda;
   un miembro limpio sin carril dice la razón en su línea: `waiting (clean, <texto>) behind #H`.
   Fuera de las decisiones,
   en una ronda no retenida `agentic/core/process/application/landing_lane.py` deja un registro
   informativo que ninguna decisión lee (ADR-0090, adenda GH-681, parte 2): `admit` escribe
   `lane_admitted` en el documento del miembro del carril, `record_lane_merges` agrega el merge a
   `lane_merges` del documento de la Cabeza y marca `lane_recorded` en el del miembro, y
   `clear_admissions` borra la admisión de quien no está entre los carriles abiertos. Ninguno escribe el
   documento de una tarea con un hijo vivo o un lock, ni una clave `head_*`, ni la lista
   `landing`. Luego
   `agentic/core/process/application/poll.py:execute` lanza `agentic land --issue N`. El
   verbo es `agentic/cli.py:_land`; corre bajo el lock de la tarea y registrado con el tipo
   de corrida con que se lo lanzó (`land_checks` si no gasta modelo, `land_model` si sí).

   **El turno (GH-1347).** `agentic land --issue N --turn head|conflict_lane` elige de quién es el
   turno; sin `--turn` es `head`, como siempre. Con `conflict_lane`, `_land` marca la entrada del
   paso con `conflict_lane.conflict_lane_entry`, no recupera ni pide release, y si el paso no es
   `sync_master` devuelve `skipped: lane_no_sync` sin escribir nada. Un turno `head` que reutiliza
   su entrada tras una entrada del carril la sella con `lanes_seen`, recargando el documento bajo el
   lock. Ningún llamador pasa `conflict_lane` hasta GH-1335, de modo que hoy nada de esto se escribe.

   **La salud de master (GH-1244, parte 2).** Una vez por ronda, `poll.py:run_once` llama a
   `agentic/core/process/application/master_health.py:observe` con el upstream ya conocido y antes
   de `registry.exclusive()` (y por tanto de `execute`). El paso corre solo si la ronda no es
   `dry_run`, el volumen no está retenido (`held` es la retención del volumen, nunca
   `starts_nothing` ni `holds_unread`: una lectura fallida de `agentic-hold` no lo detiene), existe
   el puerto `MasterHealthStore`, el tip es un sha de 40 hex, el fetch anduvo, no queda un commit
   local fuera, la ref no es `HEAD` y el stack declara `merge_disjoint` o `merge_batch` en ese tip. Si corre, lee el
   CI de la rama vigilada en el tip (`watched_branch_ci`, todo `gh` dentro de
   `GhCallLog.caller('master_health')`), lo pliega en la `MasterHealth` del producto con una tabla
   cerrada sobre `ci.ci_state` y `runs_completed` y la guarda: es el único llamador de
   `MasterHealthStore.save`, y guarda antes de la lectura fresca de issues abiertos. Una ronda que
   no pudo leer el CI no guarda nada ni toca `last_seen`; un verde de menos de
   `MASTER_HEALTH_REFRESH_S` en el mismo tip se salta la lectura. Con master rojo y `merge_disjoint`
   declarado (con solo `merge_batch` la salud se guarda y no dice ni abre nada) dice
   `agentic: poll: trust held: master red at <sha>, last green <sha>` y abre a lo sumo un issue de
   arreglo por producto: su cuerpo sale solo de `merge_trust.fix_issue_body` y su título es la frase
   fija `Master is red at <12 primeros del sha>`, de modo que ningún texto de commit, log, documento
   ni error de `gh` entra en él; si la lista de issues abiertos ya trae uno
   (`merge_trust.master_red_open`) no llama a `open_issue`, y tras `issues_cut` o `tracker_unread` no
   repite la lectura del mismo sha antes de `MASTER_RED_RETRY_S` (`MasterRedCarry`, en proceso). Todo
   fallo es una línea cerrada `agentic: poll: master health: <ci_unread|git_unread|tracker_unread|
   issues_cut|save_failed>` y nada se propaga a `run_once`.

   **La cobertura de flakes (GH-1344).** Con `Ports.master_ci_logs` presente (el segundo `GhCiLogs` que
   arma `agentic/composition.py:poll_wiring` con `tracker.watched_branch_ci`; `land`, `merge` y
   `resume` lo dejan en `None`), y solo después de que `merge_trust.master_red_open` dio falso en la
   misma ronda, `master_health.py:_covered` lee `failed_job_logs` y `flake_block` del sha rojo (dentro de
   `caller('master_health')`, con los chequeos y las formas de `rerun_checks` leídos en `last_green`, nunca
   en el sha rojo) y deja la decisión a `merge_trust.flake_covered`: un rojo está cubierto solo si cada
   job rojo falló con `FAILURE`, en un único paso, sin líneas `ERROR`, con ids completos y no vacíos y
   todos dentro del bloque `agentic-flakes:` de su propio job. Un log sin leer, truncado, de otra cabeza,
   ausente o sin patrón `test_id` cuenta como no cubierto. Cubierto, no abre issue (el rojo y la línea
   `trust held` siguen), dice `agentic: poll: master health: flake_covered` y lo recuerda
   `MasterRedCarry.cover` durante `MASTER_RED_COVER_S` (`merge_trust.cover_in_force`); pasado ese tiempo
   el issue se abre igual. Lo que se juzgó no cubierto con evidencia completa queda en
   `MasterRedCarry.judged`; una lectura fallida o fuera del presupuesto `MASTER_COVER_BUDGET_S` (cada
   lectura con tope `MASTER_COVER_READ_S`) no se memoriza. La cobertura no registra ningún `FlakeRecord`
   ni escribe en el tracker ni en el store. Sin `master_ci_logs` cada rojo nuevo abre su issue, como en
   GH-1340.

   Los carriles rápidos (ADR-0090, adenda GH-1213) se abren junto a la Cabeza sea cual sea su
   estado, ociosa incluida. Ninguno se abre cuando el propio merge de la Cabeza es el hijo exento
   de la ronda: `lanes_open` (en `agentic/core/process/domain/landing_order.py`), con el `head_exempt` que
   arma `agentic/core/process/application/poll.py` a partir de `Member.head_merging` y de
   `rules.counts_against_cap`, no devuelve ninguno, y esos miembros dicen
   `waiting (clean, head merging) behind #H`; los que sí se abren dicen
   `fast lane beside #H (<hijo de la Cabeza>|idle, <decisión admitida>)`. Toda Cabeza necesita
   `LANE_SYNCS_MIN` sincronizaciones restantes, porque cada merge de un carril le cuesta una.
3. **Un solo paso, elegido por una tabla.**
   `agentic/core/process/domain/landing.py:landing_step` es el único lugar que decide *qué
   hacer en vez de* mergear. El paso queda en la lista `landing` del documento antes de
   ejecutarse, y cada tipo de paso tiene su brazo en
   `agentic/core/process/application/landing.py:_dispatch`.
4. **Los pasos.** `LandingStepKind` tiene 16 tipos
   (`agentic/core/process/domain/landing.py:LandingStepKind`), cada uno con su brazo en
   `_dispatch`. Con modelo o con el upstream: traer el upstream (`sync_master`), volver a
   revisar (`re_review`), corregir (`fix`), el pase final sobre los importantes propios
   (`fix_important`), repetir el CI o los chequeos (`rerun`), archivar el seguimiento de lo
   que quedó fuera de alcance y mergear (`file_followups_and_land`), renumerar el ADR cuyo
   número ya tomó master (`renumber`), aplicar la decisión del dueño sobre una colisión que la
   regla no decide (`apply_adr_decision`, `land_model`), aterrizar por tramos (`land_slice`) y diagnosticar
   (`diagnose`). Sin gastar modelo: esperar (`wait`), escribir lo que la aprobación vigente de
   PM cubre (`settle`), preguntarle una vez al humano por lo que no cubre (`escalate_ledger`) o por una colisión de
   números de ADR que la regla no puede decidir (`escalate_adr`),
   escalar (`escalate`) y no hacer nada (`none`). Los brazos están en
   `agentic/core/process/application/landing_sync.py`,
   `agentic/core/process/application/landing_fix.py`,
   `agentic/core/process/application/landing_slice.py` y
   `agentic/core/process/application/landing_adr.py` (`apply_adr_decision`).
   **`regenerate_master` (GH-1273)** resuelve sin modelo un conflicto con master que los docs
   generados del producto pueden regenerar. `landing_plan.regenerable_for`
   (`agentic/core/process/application/landing_plan.py`) lo habilita solo con docs en modo `commit`
   y un registro del conflicto de ese upstream cuyos paths son todos de los docs; `_dispatch` lo
   manda a `landing_regenerate.regenerate_master`
   (`agentic/core/process/application/landing_regenerate.py`), que lee `head` y `upstream` una
   vez y corre `regenerate` sin modelo ni spawn. Con `regenerated`,
   `landing_sync.settle_regeneration` (`agentic/core/process/application/landing_sync.py`)
   acarrea el veredicto en una sola escritura (subtasks, `review_scopes` y `landing`) y resuelve
   la entrada. Si el alcance no se acarrea, reabre la unidad como `delivered` y deja la entrada
   abierta, marcada con `LandingEntry.regeneration_settled` (el sha empujado,
   `agentic/core/process/domain/task.py`): el pase queda `reopened`, `resume_owed` es
   verdadero y el `_recover` del poller relanza la unidad una vez, sin `re_review` ni spawn del
   paso. Si falla, `landing.close_failed` cierra la entrada sin resolverla y el paso siguiente
   es el `sync_master`. Un corte entre el push y el cierre lo completa `land` antes de
   `_recover` (`landing_rules.regeneration_unsettled` en
   `agentic/core/process/domain/landing.py`); esa función no vuelve a asentar una entrada con
   `regeneration_settled`, y `entry_of` conserva la clave en cada reescritura.
   **`apply_adr_decision` (GH-544)** corre al Developer dentro del hijo de `land`
   (`agentic/core/process/application/run_role.py:run_role`, no una reanudación), en el checkout
   de la tarea y dentro de `merges_cleared`. Primero recalcula la colisión contra el sha del
   master de la ronda (`agentic/core/process/application/adr_collision.py:adr_decided`); si ya no
   es una `Ambiguous` con los mismos `moves` que registró `escalate_adr`, el resultado es
   `stale_moves` y no se corre ningún modelo. Después escribe y commitea la renumeración
   mecánica (`Workspace.commit_paths`) y le da al Developer la decisión del dueño, los `moves`
   aplicados, las líneas exactas donde puede escribir y las que la regla ya reescribió, que
   puede mover dentro de su archivo (para mantener ordenado un índice) pero no cambiar
   (`landing_adr.brief`): sin elegir nunca un número. Revisa los límites por contenido
   (`agentic/core/process/domain/adr_numbers.py:outside_bounds`, sobre `DecidedRenaming.spots`
   y `bound`, que es lo único que decide qué líneas puede tocar el pase), que los chequeos hayan
   quedado en verde y que no quede colisión (`adr_collision`). Si todo está bien empuja con `lease=head`
   (`Workspace.push`) y el resultado es `applied` con `head_after`; en cualquier otro resultado
   (`role_failed`, `checks_red`, `checks_timeout`, `out_of_bounds`, `still_colliding`,
   `stale_moves`, `git_failed`, `ambiguous`, `no_collision`) no empuja,
   deja el checkout en la cabeza con `Workspace.reset_hard` (en un `finally`, también ante una
   excepción) y vuelve a preguntar por `escalate_adr`, que nombra el último resultado fallido.
   Cuando el resultado es `checks_red`, la entrada `apply_adr_decision` registra además
   `red_checks` (nombre, últimas líneas saneadas y si el chequeo se recuperó) y `red_more`,
   construidos solo por `agentic/core/process/domain/presubmit.py:red_checks` (a lo sumo
   `RED_CHECKS_MAX`); la pregunta los muestra en el mismo comentario, acotado por
   `MERGE_COMMENT_MAX`, o dice que no se pudo leer el detalle.
   **GH-585:** la puerta del apply corre el nivel de entrega, `fast_tier(checks, delivery_checks)`
   (`landing_adr._gate`), como la entrega de un Developer y no la suite completa del producto; el
   nivel completo de la cabeza empujada lo juzga el merge. El veredicto sale de
   `presubmit.gate_verdict` sobre `final_results`: un rojo real gana a un timeout, y el campo
   `timed_out` de la fila decide, nunca su texto. Si un chequeo agotó su tiempo y ninguno está en
   rojo, el resultado es `checks_timeout`: la entrada registra `red_checks` con `timed_out`, no
   empuja, no gasta cupo y la pregunta dice qué chequeo y cuántos segundos. Toda entrada cuya
   corrida armó la puerta registra `gate_tier` (`delivery` o `all`, solo lo escribe
   `landing_adr._finish`); `landing.adr_decisions_spent` es el único que lo lee: un `checks_red`
   sin esa clave (juzgado contra la suite entera) no gasta cupo y uno con cualquier `gate_tier`,
   incluso desconocido, sí.
   **ADR-0125 (`full_on_ci`):** vale para las dos puertas de aterrizaje, la del apply
   (`landing_adr._gate`, con o sin pasada del Developer) y la de la regeneración
   (`landing_regenerate._green`). Un chequeo del nivel que está en `full_on_ci` y tiene forma
   afectada corre solo esa forma (`presubmit.listed_plan`, medida contra la base de la tarea),
   también en sus reintentos; la completa la decide el CI. Una corrida afectada que no decidió
   nada no pone la puerta en rojo. Un chequeo listado deja una línea en el log del aterrizaje,
   con la causa, cuando su fila lleva `left_to_ci`, esté la puerta verde o no
   (`presubmit.left_to_ci_lines`): cuando algo forzaba la completa (un glob de respaldo, el stack
   o paths desconocidos) o la afectada no pasó. Una afectada que pasa sin nada que forzara la
   completa no deja línea (`agentic/core/process/domain/presubmit.py:left_to_ci_cause`). En la
   pasada del Developer, además, `landing_adr._developer` rechaza a mano el comando completo de
   todo chequeo listado declarado en la base, esté o no en el nivel
   (`run_check.hand_run_refusal`), se lo dice en el prompt (`describe_checks(on_ci=...)`) y anota
   `forms` en la corrida (`landing_adr._record_forms`). Sin la llave, todo corre como antes.
   **GH-579:** los límites se informan por línea (sin archivo entero; fin de línea o salto final
   solos están dentro de límites), las líneas (b)/(c) son `bound`, lo que la decisión deja igual se
   nombra con `keep <ruta>:<línea>` en un commit (`kept_spots`; `role_failed` si un `spot` ni
   cambió ni se nombró), y `escalate_adr` registra `upstream` (otro sha al aplicar: `stale_moves`).
   **GH-582:** `stale_moves` es solo que el master se movió desde la pregunta o que los `moves`
   de la regla cambiaron. `apply_adr_decision` comprueba en este orden: el upstream registrado
   contra el sha, un error de git al recalcular (`git_failed`), que ya no haya colisión
   (`no_collision`), que la colisión sea `Ambiguous` (`ambiguous`) y, al final, que los `moves`
   sean los registrados (`stale_moves`); cada rechazo deja una línea de log que nombra la
   condición. Si `adr_decided` devuelve una `DecidedRenaming` sin `spots` (la regla (d), un enlace Markdown
   con la etiqueta `NNNN` y el destino `NNNN-slug.md`, reescribió toda referencia, por ejemplo una fila de índice), no corre
   el Developer: el sistema hace el commit mecánico, corre una vez los chequeos de entrega con
   `before` en la cabeza anterior a ese commit, decide `checks_red` por los resultados de la puerta
   (un rechazo del testigo o de rutas, o unos resultados ausentes, también terminan `checks_red`,
   nunca `applied`), comprueba con `adr_collision` que no quede colisión (`still_colliding`) y
   empuja con lease. Las líneas reescritas no se reordenan: un índice cuyos chequeos exigen orden
   termina `checks_red`. Tabla de resultados:

   | Resultado | Gasta cupo | Vuelve a preguntar | Empuja |
   |---|---|---|---|
   | `applied` | sí | no | sí |
   | `out_of_bounds`, `role_failed`, `checks_red` (con `gate_tier`), `still_colliding` | sí | sí | no |
   | `checks_red` sin `gate_tier`, `checks_timeout` | no | sí | no |
   | `stale_moves`, `git_failed` | no | sí | no |
   | `ambiguous` | no | sí, sin ofrecer decisión | no |
   | `no_collision` | no | no | no |

   `git_failed` y `ambiguous` no gastan cupo: GH-652 se repetía porque el dueño volvía a decidir,
   no de forma automática; un fallo de git no es obra del dueño y `ambiguous` nunca ofrece una
   decisión. La pregunta de `escalate_adr` dice que la regla reescribe las líneas `bound` y que una
   `Decision:` las aplica sin pase de modelo solo con una `DecidedRenaming` sin `spots` y con
   `bound`; si el cálculo falló, es `Ambiguous` o no se calculó, conserva «Fix by hand». Tras un
   `git_failed`, dice que una nueva `Decision:` reintenta. El camino automático (`renumber`) y
   `ADR_EDIT_BOUNDS` no cambian.
   Cuando el resultado es `out_of_bounds`, la entrada registra `out_of_bounds_lines` (a lo sumo
   cinco `{path, line}`, con la ruta saneada por `landing.out_of_bounds_detail`; la línea 0 es el
   archivo entero) y `out_of_bounds_more` con las que no se muestran, nunca el texto de una línea.
   Toda entrada de apply registra `bounds` (`ADR_EDIT_BOUNDS`): el tope por colisión solo cuenta
   las de la versión vigente, y una entrada sin `bounds` vale 1.
5. **Cuando el paso reabre el stage técnico.** Un `fix` o un `re_review` que necesita a un
   Developer lanza una reanudación desde el documento
   (`agentic/cli.py:_LandResume`: `agentic resume --issue N --from-document --yes`, sin `--detach`
   porque el lanzador ya lo separa de la sesión y `land` necesita el proceso real para ver si muere).
   Todo lanzamiento pasa por `agentic/core/process/application/landing_sync.py:spawn_and_mark`, en
   este orden (GH-1555): escribe la marca (`resume_spawns`, `resume_spawned_at`) en la última
   entrada de `landing` mientras todavía tiene el lock de la tarea, suelta el lock
   (`agentic/core/process/application/landing.py:_releasing_first`), lanza y espera a que se
   registre. El hijo rechaza una tarea cuyo lock tiene un pid vivo, así que `land` no puede ser
   ese pid cuando el hijo arranca. Si el lanzador no devuelve pid o levanta `OSError`
   (`landing_sync.py:ResumeNotStarted`), `land` vuelve a tomar el lock, repone las dos claves de la
   marca (`landing_sync.py:put_mark_back`) y responde `stopped` con `resume_not_started`: la
   reapertura queda y el siguiente `land` lanza de nuevo. Si hay otro registro de lock, no escribe
   el documento (`landing.py:_undo_mark`).
   La espera (`agentic/cli.py:_LandResume.await_start`, sobre
   `agentic/core/process/application/registration.py:await_registration`) termina en uno de tres
   resultados (`registration.py:ResumeStart`):
   - `registered`: apareció en el registro, o terminó con código 0 antes de que se lo viera. `land`
     responde `dispatched`.
   - `exited`: terminó con otro código sin registrarse. Es un lanzamiento que no arrancó, como los de
     arriba, y la razón es la última línea no vacía de su log.
   - `pending`: sigue vivo y sin registrarse cuando vence la espera. La marca queda, para que la
     gracia no permita un segundo hijo, y `land` responde `stopped` con `resume_not_registered`, el
     pid y la ruta del log.
6. **Presupuestos.** Los pases del modelo y las sincronizaciones tienen topes por tarea
   (`agentic/core/process/domain/landing.py:LANDING_PASSES_MAX`,
   `agentic/core/process/domain/landing.py:LANDING_SYNCS_MAX`). Cuando uno se agota, todos
   terminan en el mismo lugar, `exhausted()` dentro de `landing_step`: si el rechazo es solo
   del libro mayor (`ledger_only`), el paso es `escalate_ledger`, o `none` si ya se preguntó;
   si no, es `land_slice` cuando existe un tramo limpio ya aprobado, y `diagnose` solo cuando
   no. El diagnóstico tiene un veredicto cerrado, `sync` o `unlandable`, y
   `agentic/core/process/domain/landing.py:after_diagnosis` lo convierte en una sincronización
   más (`sync_master`), un reinicio (`restart`) o un escalado (`escalate`). El reinicio es el
   último recurso: avisa en el issue con el motivo y el costo hasta ese momento.
   Una falla que no es código (GH-610) no llega a ninguno de los tres: con la causa `pr_body` (el
   check declarado por el stack falló en su paso `api_breaks` y el cuerpo del pull request no
   tiene la línea del producto) o `ci_not_run` (el CI no corrió y la cabeza no toca su definición),
   `exhausted()` no devuelve `diagnose` ni `land_slice`, y `after_diagnosis` no devuelve `restart`;
   la causa se decide por el nombre del check y del paso, nunca por el texto de un log
   (`agentic/core/process/application/landing_plan.py:non_code_state`). Con `pr_body`, el paso es
   `wait` mientras haya corridas vivas; con las corridas completas y el motivo registrado, es
   `fix_pr_body` (sin modelo: escribe la línea con `pull_request.with_required_lines`, cierra y
   reabre el pull request para que corra un evento nuevo; una vez por cabeza, y la reapertura la
   falla como `system_delivery`); sin motivo registrado, es `escalate_api_break` (clase
   `questions`, una vez por cabeza: el dueño contesta con una línea que empieza con el prefijo del
   stack, y una respuesta inválida se vuelve a preguntar una sola vez con la razón). Con
   `ci_not_run`, el paso es `escalate`. Un pull request cerrado con un `fix_pr_body` sin terminar
   no es un resultado cerrado (`rules.closed_for_body_fix`).
   El rechazo `adr_number_taken` no pasa por `exhausted()`: es, en este orden:
   `renumber` cuando la regla decide la colisión y quedan renumeraciones
   (`LANDING_RENUMBERS_MAX`); `apply_adr_decision` por su cuenta (D-be76583a) cuando la regla
   resuelve la colisión sin preguntar (`agentic/core/process/domain/landing.py:adr_auto_due`:
   `Ambiguous` con `moves`, motivo distinto de `duplicate_own_number`, ningún `escalate_adr` registrado
   para la cabeza y cupo libre); la entrada lleva `decided_by: rule` y ningún `decision_at`
   (`agentic/core/process/application/landing.py:land`), y al Developer se le dice
   `agentic/core/process/application/landing_adr.py:AUTO_DECISION`, no un número a elegir. Con más
   `spots` que `ADR_AUTO_SPOTS_MAX` el intento termina `ambiguous` sin gastar cupo. Cualquier
   resultado distinto de `applied` registra la pregunta `escalate_adr`, que dice que la regla lo
   intentó «por su cuenta», y la regla no vuelve a intentar esa cabeza; `apply_adr_decision` también
   cuando el dueño liberó la pregunta
   `escalate_adr` y queda cupo para esa colisión (`adr_decision_due`, `LANDING_ADR_DECISIONS_MAX`, contado por
   (cabeza, `moves`) con `agentic/core/process/domain/landing.py:adr_decisions_spent`; agotado el
   cupo, la pregunta deja de ofrecer una decisión); `none` cuando
   la pregunta sigue pendiente (`adr_asked`); si no, una sola `escalate_adr` por (cabeza,
   rechazo). Nunca `diagnose` ni `restart` (ADR-0049, adendas GH-412 y GH-544). La decisión no
   gasta `LANDING_PASSES_MAX`, pero la primera `re_review` tras una decisión aplicada se exime
   del tope una vez (`LandingSpent.adr_review_owed`), aunque cuenta como pase.
   **GH-611, el producto que nombra sus ADR por fecha (`adr_naming: dated`).** Si el stack del
   producto lo declara, `adr_collision` devuelve `Undated` (los ADR propios que aún llevan
   `NNNN-` y que master no tiene con ese nombre, choquen o no) y `merge.py` y `poll.py` derivan de
   ahí `MergeFacts.adr_naming` (`adr_collision.naming_of`), sin una segunda lectura del stack. El
   brazo fechado de `adr_number_taken` en `landing_step` adelanta a todo lo anterior: `renumber`
   (también con `Ambiguous`) mientras `renumbers < LANDING_RENUMBERS_MAX` y la cabeza no tenga un
   rechazo (`LandingSpent.declined_on_head`); pasado eso, un `escalate_adr` y luego `none`. Nunca
   `apply_adr_decision`, aunque el libro tenga preguntas numéricas resueltas de rondas anteriores.
   El brazo `renumber` fechado (`landing_sync.py:_renamed_by_date`) relee el nombrado en el sha del
   upstream de la ronda, recalcula todo desde ese sha (nunca el sha, los `moves` ni el
   `escalate_adr` de una ronda anterior), trae el upstream (`_bring_in`), calcula el nombre con
   `adr_dated.rename` (fecha del `date:` del propio ADR o, si falta, la fecha de autor más antigua
   del commit que añadió su ruta), escribe los archivos, corre el `docs.generate` declarado por
   el producto bajo un tope de pared (`check_timeouts['docs']`, si no `GENERATE_WALL_S`), hace un
   solo commit con `Workspace.commit_paths` y empuja con `lease=head`, sin puerta local: el nivel
   completo del merge juzga la cabeza empujada. Registra `renumber` con `mode: dated` y
   `outcome`: `renamed`; `declined` (`slug_taken` o `unrewritable`, definitivo para la cabeza) o
   `retry` (`generate_failed`, también por timeout, o `unreadable`: gastan el tope pero no son un
   rechazo). Un lease perdido o un modo cambiado no registra nada. El acarreo de la aprobación
   (`renumber_carries`) sigue igual, pero `_carries` lo rechaza si hay un registro `drawing_checks` que no
   se sostiene sobre la cabeza nueva (`rules.drawing_settles`, GH-1401): la entrada guarda
   `carry_refused` y el siguiente paso es `re_review`. La pregunta `escalate_adr` fechada nombra la causa y no ofrece
   una `Decision:` numérica. Una pregunta numérica sin respuesta se libera sola
   (`landing.released_by_naming`, vía `landing_plan.release`) cuando el stack en el upstream
   declara `dated`: una vez por (cabeza, upstream), sin texto de `Human`; un stack numérico o
   ilegible no libera nada (ADR-0094, que enmienda el ADR-0049).
   El rechazo `ci_unknown_names` (GH-485) tampoco pasa por `exhausted()`: un nombre exigido que
   ninguna corrida de chequeo de la cabeza lleva, con todas las corridas de workflow completadas,
   es un defecto de planificación y no un CI lento. `landing_step` lo manda a un solo `escalate`
   por (cabeza, nombres), con los nombres ordenados en la entrada `landing`
   (`agentic/core/process/domain/landing.py:landing_step`), y después a `none`; otros nombres
   sobre la misma cabeza se publican de nuevo (`MergeFacts.ci_unreported` y `ci_reported`,
   `LandingStep.names`, `already_dispatched(names=)`). No gasta presupuesto, ni `diagnose`, ni
   reinicio (ADR-0045, adenda GH-485).
7. **Un escalado se libera por una sola decisión (GH-442).** Un documento escalado cuyo paso
   de la tabla es `diagnose` no se despacha: `agentic/core/process/application/landing.py:_land`
   (y el poller, en `gather_merges`) preguntan a
   `agentic/core/process/application/landing_plan.py:release` si el escalado se libera, bajo la
   condición `landing_plan.release_asked`. La respuesta (`Release.released`) es verdadera por
   una decisión humana (`landing.released`) o, si el escalado lo causó solo el CI, porque el CI
   de la rama base volvió a verde (`landing.released_by_ci`, que no escribe `### Decision` ni
   texto en `Human`). Liberado, el paso se recalcula sobre la vista liberada
   (`landing_plan.released_step`): `sync_master` si la cabeza no contiene el upstream, `rerun`
   si lo contiene, `wait` si la ascendencia no se puede leer. `land` juzga la clase de corrida
   (`run_kind_admits`) y `takes_action` una sola vez, sobre ese paso liberado y no sobre el de
   antes de la liberación, y antes de escribir la entrada `landing`; la
   liberación (el desescalado y el `ci_released` de la entrada `escalate`) y la entrada del
   paso siguiente se guardan en una sola escritura de `documents.save`, así que ningún fallo
   deja una liberación sin su paso siguiente. Un escalado que no es de CI (libro
   mayor, diagnóstico de profundidad 1, GH-328) conserva su comportamiento. El de una colisión
   de ADR (`escalate_adr`) también se libera por un comentario del dueño
   (`landing_plan.release_asked`), y el paso que la tabla da sobre la vista liberada
   (`landing_plan.released_step`) es `apply_adr_decision`, no `sync_master` ni `rerun`.
   **El escalado `ci_no_verdict` (GH-463).** Antes de escalar, un par `merge_ci` de la cabeza que
   terminó `no_verdict` sobre el master actual se relee (GH-552, GH-564,
   `agentic/core/process/domain/merge_ci.py:rereadable`): la corrida pudo terminar después de la
   gracia. Hasta esa relectura la decisión de la puerta es `ci_run`, así que `land` ve
   `skipped decision_ci_run` y el poller lanza un hijo de merge, también para una tarea escalada. El
   hijo lee GitHub y escribe después, solo si la lectura es terminal
   (`agentic/core/process/application/merge.py:_reread_pair`): un veredicto verde o rojo decide
   (un verde deja el par en `green` y se mergea, sin `released_at`); un `timed_out` o `unreachable`
   estampa `reread_at` y `reread_state` y el rechazo `ci_no_verdict` sigue; una corrida todavía en
   curso no escribe nada y la puerta espera (`ci_wait`), sin republicar ni despachar. Con
   `reread_state` el par ya no es releíble y sigue lo de abajo. Cuando GitHub no dio veredicto para una corrida
   fresca, la tabla da `escalate` y `landing_plan.release_asked` también se cumple para ese
   paso `escalate`, no solo para `diagnose`, si el documento tiene la forma de
   `agentic/core/process/domain/landing.py:ci_no_verdict_entry`. Ese escalado se libera una vez
   por par (cabeza, upstream) (`landing_plan._no_verdict_release`): por un upstream nuevo o por un
   comentario del dueño, y nunca porque la base esté en verde. La liberación la escribe
   `landing.released_no_verdict`: desescala el documento, marca `released_at` en la entrada
   `escalate` y en el par `merge_ci` de la cabeza, que le concede un par más al contador
   `no_verdict` (`agentic/core/process/domain/merge_ci.py:pair_counts`). El paso liberado es `wait`
   (`landing_plan.released_step`), que `_land` guarda directamente, sin ejecutor, y el poller
   (`poll._landing_step`) lo devuelve para que un hijo lo persista.
   `agentic resume` consulta la misma decisión
   (`agentic/core/process/application/resume.py:_landing_owns_line`) y solo nombra
   `agentic land` si `land` puede mover la tarea; si espera la CI de la base o un comentario
   humano, lo dice sin mencionar `--fresh`, y si la forma del escalado solo la mueve un reinicio
   (libro mayor, diagnóstico de profundidad 1) lo dice en vez de enviar a `land`, que responde
   `not_live` o `escalated_needs_restart` sin escribir nada.

## El paso del lote en la ronda

Con `merge_batch`, `BatchStep.decide` (`agentic/core/process/application/poll_batch.py`) corre dentro del lock, después de `gather_merges` y antes de `poll_plan` (`_round` en `agentic/core/process/application/poll.py`). Ver [lote de aterrizaje](lote-de-aterrizaje.md).

Mientras hay un lote en vuelo se retienen lanzamientos:

- **Poller.** `_round` aplica `poller_may_launch` (`agentic/core/process/domain/landing_batch.py`) sobre `BatchStep.holds`: no lanza ningún merge, tampoco los del carril rápido, ni el landing o el carril de conflicto de un miembro. Los aterrizajes y carriles de conflicto de quienes no son miembros salen igual. El carril de conflicto termina en un push y no en un merge. Un aterrizaje cuyo paso es `land_slice` sí mergea, así que también para quien no es miembro lo frena la retención del slice (abajo). El filtro va después de armar lo que `gather_orphans` da por atendido, así que un issue retenido no se lanza como huérfano. Si la lectura del lote falla, retiene a los miembros de los registros guardados que siguen en plazo (`within_deadline`).
- **Slice.** `land_slice` (`agentic/core/process/application/landing_slice.py`) pregunta a `holds_slice` en dos puntos: antes de abrir el pull request del slice, cuando todavía no hay ninguno (no construye nada, vuelve a sellar `at` y termina), y justo antes de `tracker.merge` (termina sin mergear). Ninguno llama a `_refuse` ni agrega a `refused_slices`.

La retención termina cuando el lote se disuelve o al vencer su plazo, con una excepción: si el fetch de master sigue fallando, `next_record` devuelve `Running` antes de mirar el plazo, y el poller retiene sin límite mientras el slice deja de retener al vencer. Los demás límites están en [lote de aterrizaje](lote-de-aterrizaje.md).
