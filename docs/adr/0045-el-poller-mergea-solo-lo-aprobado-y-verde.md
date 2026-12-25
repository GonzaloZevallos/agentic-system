---
status: accepted
date: 2026-10-06
---

# El poller mergea solo lo que Tech Lead aprobó y los chequeos dejan verde

Hasta hoy el merge del pull request era del humano, y era también el criterio de éxito:
"el diff pasa los tests y el humano lo mergea sin tocar" (README sección 9), "un pull
request que el humano mergea o no" (ADR-0011), "el merge es el cierre" (ADR-0011), "No
mergea" (ADR-0039) y la autonomía como "entregas `merged` limpias sobre tareas
terminadas" (ADR-0028, punto 3). En las últimas 17 tareas (2026-10-04 → 2026-10-05) las
esperas del humano sumaron unas 9,7 h; #146 y #147 esperaron 7 h un merge, cuando la regla de
trabajo de la sesión orquestadora ya era "PR aprobado + chequeos verdes → mergear y avisar".

Este ADR (GH-178) lo cambia. Zeta decidió en
https://github.com/GonzaloZevallos/agentic-system/issues/178#issuecomment-5999971527 las
tres preguntas abiertas: el merge automático rige para **todas las tareas**; el resultado es
**un valor propio**, `auto_merged`, que no es un veredicto del humano; las tareas del set de
evaluación **nunca** se mergean solas; y **no hay ventana de veto** antes del merge.

## Qué reemplaza

Reemplaza por nombre, sin editar ninguna de estas frases (el historial queda donde se
escribió y la sección 13 del README apunta acá):

- README sección 9: "el humano lo mergea **sin tocar**" como único éxito. El puntaje
  binario cuenta ahora entregas **juzgadas por un humano**; una `auto_merged` no puntúa.
- ADR-0011: "que el humano mergea o no" y "el merge es el cierre". El merge sigue siendo el
  cierre; lo hace el humano o, si pasa la decisión de abajo, el poller.
- ADR-0039, "Lo que el poller no hace": "No mergea". Mergea, y sólo por el camino de este
  ADR. Todo lo demás de esa sección sigue: no corre ningún rol en su propio proceso, y sobre
  el checkout del producto no corre `fetch`, `pull`, `checkout`, `merge` ni `reset`.
- ADR-0028 punto 3, la definición de autonomía: ahora se lee sobre las entregas juzgadas
  por un humano (ver "El resultado" y "El Scorecard").
- README sección 8, "al revisar el diff antes de mergear": el humano ve el conocimiento de
  producto al revisar el diff de lo que le queda; lo que el poller mergea lo ve después.

## El resultado de entrega

`DeliveryOutcome` suma `auto_merged`. `OUTCOME_CLASS` (en `metrics.py`, junto al literal)
clasifica cada valor en exactamente una de tres clases:

| Valor | Clase | Qué dice |
|---|---|---|
| `merged`, `merged_with_changes` | `human_kept` | el humano mergeó: es su veredicto |
| `auto_merged` | `landed_unjudged` | aterrizó sin veredicto humano |
| `closed` | `closed` | nunca aterrizó |

Dos conjuntos salen de ahí y ningún consumidor decide por un literal propio:

- `KEPT` (el playbook, qué entregas cuentan como "se quedó") tiene sólo los `human_kept`:
  el sistema no se acredita lo que el humano no juzgó.
- `MERGED_OUTCOMES` (las señales del stack, qué entregas aterrizaron) tiene todos menos
  `closed`: un `auto_merged` sí aterrizó.

`agentic close` clasifica el merge como `auto_merged` cuando la clave `auto_merge_head` del
documento es igual al `head_oid` final del pull request mergeado (`PullRequest.head_oid`).
`""` y la clave ausente son lo mismo: sin intención, y el documento cierra exactamente como
antes de este ADR. Un documento sin las claves nuevas no cambia.

## El Scorecard y el puntaje

- **Autonomía** es `merged` limpias sobre las entregas **juzgadas** (las cerradas cuyo
  resultado no es `landed_unjudged`, o sea `human_kept` y `closed`). `auto_merged` queda fuera del numerador y del denominador, y fuera del costo
  por entrega. Sigue dentro del conjunto de tareas terminadas que miden fallos propios y
  retrabajo: esas dos métricas no dependen de quién mergeó.
- **El piso es `AUTONOMY_MIN_JUDGED = 5`**, el tamaño del set de evaluación. La autonomía se
  imprime `n/m` y sólo muestra una tasa cuando `m >= 5`; debajo, `agentic eval compare` no
  muestra tasa y no compara autonomías.
- **`evaluation.score`** devuelve **sin puntaje** para `auto_merged`, nunca `False`: un
  merge que el sistema se dio a sí mismo no es un cero ni un uno. Como las tareas del set no
  se mergean solas, es una red de seguridad y no un caso esperado.

## La decisión

`rules.auto_merge_decision(facts: MergeFacts) -> MergeDecision` es pura: la única que
conoce las condiciones. Ni un adaptador, ni la CLI, ni la aplicación las vuelve a derivar.
Devuelve un `kind` (`merge`, `run_checks` o `refuse`) con un `reason` cerrado
(`MergeRefusal`), y rechaza en la primera condición que falla, en este orden:

| `reason` | Se rechaza cuando |
|---|---|
| `not_ready` | la tarea no está en `ready_for_review` |
| `not_approved` | la unidad revisada (la subtarea `integration`, o la única) no está aprobada |
| `head_not_reviewed` | el head del PR no es el que Tech Lead revisó (`reviewed_head`), o alguno se desconoce |
| `open_findings` | queda un hallazgo `blocking` o `important` abierto (el pliegue `rules.open_findings`) |
| `pr_not_open` | el PR no está `OPEN` o no se pudo leer |
| `eval_set_unreadable` | no se pudo leer el set de evaluación: nada prueba que el issue esté fuera |
| `eval_set` | el issue está en el set de evaluación |
| `guarded_path` | el diff toca un camino guardado |
| `attempts_exhausted` | los chequeos ya corrieron `MERGE_ATTEMPTS_MAX` veces sobre este head y el master volvió a moverse |
| `checks_failed` | los chequeos corrieron sobre este head mergeado con el master actual y fallaron |
| `master_moved` | lo da sólo el verbo, tras su último fetch: el master se movió entre los chequeos y el merge |

`master_moved` pertenece al conjunto cerrado pero la decisión no lo devuelve: el hecho no
existe cuando ella decide. Si los chequeos grabados (`merge_checks`) no cubren este head en
el master actual y quedan intentos, devuelve `run_checks`; si cubren y pasaron, `merge`.

**Caminos guardados** (`rules.guarded_path`): `.agentic/**` salvo `.agentic/tasks/<task_id>.md`
(el documento propio de la tarea, que toda entrega escribe), `CODING_STANDARDS.md` y
`.github/**`. Son la maquinaria del sistema, sus estándares y sus flujos: un cambio ahí lo
mira un humano.

**`MERGE_ATTEMPTS_MAX = 3`** corridas completas de los chequeos por head del PR, aplicado
dentro de `auto_merge_decision` y en ningún otro lugar. Un head nuevo es un push, y reinicia
la cuenta.

### De dónde sale cada hecho

Todo se lee por `ports.documents` en el checkout del producto del poller, del tracker, o del
sha de upstream; **nada** se lee de la copia del documento de tarea que lleva el PR: esa la
escribe la propia rama, y una decisión que se apoye en ella se la puede dar la rama a sí misma.

- Estado, aprobación de la unidad revisada, `reviewed_head`, hallazgos abiertos,
  `merge_checks` y `merge_attempts`: el documento en `ports.documents`.
- Estado del PR, `head_oid` y los caminos del diff: el tracker.
- El set de evaluación: `.agentic/eval-set.yaml` **al sha de upstream**, no el del
  checkout ni el del PR. `cli.py`, la raíz de composición, es el único que importa
  `core.measurement.evaluation` para leerlo y le pasa a `poll.run_once` un `frozenset[int]`;
  un set ilegible rechaza (`eval_set_unreadable`).

## El poller y el verbo `agentic merge`

El poller reúne candidatos (`gather_merges`): una tarea sin cerrar con PR, sin corrida viva
en su lock, que la decisión no rechace con los hechos que el poller tiene (sin lista de
caminos todavía: el verbo decide de nuevo, con ella). Cada rechazo es una línea de log del
poller con el motivo. Sin el sha de upstream legible no se juzga ninguna tarea, porque los
chequeos grabados no se distinguirían de unos viejos. `poll_plan` coloca **como
máximo un merge por vuelta, al final**: después de los cierres, las retomas, las reanudaciones
y el lanzamiento, y sólo con un slot que sobró. Un merge nunca le saca el lugar a trabajo de
roles. `execute` tiene una rama `merge` explícita que lanza `agentic merge --issue N`.

`agentic merge` es un hijo que no gasta plata de modelo y no abre span, como `close`. En orden:

1. toma el lock de corrida de la tarea y se registra en el registro de la máquina;
2. poda los worktrees que sobraron y borra un `merge-<task>` huérfano;
3. agrega un worktree descartable bajo `.agentic/worktrees/` en el head del PR y le mergea
   el master de upstream recién traído;
4. corre `setup` y los chequeos declarados, leídos en el base de la tarea, por
   `CheckoutPresubmit`/`ShellCommands` y respetando `parallel_checks` (ADR-0044);
5. escribe `merge_checks` (`head`, `master`, `passed`, `duration_s`) y `merge_attempts`
   (`head`, `count`);
6. consulta la decisión, ahora con los caminos del diff;
7. vuelve a traer upstream y rechaza (`master_moved`) si el master se movió;
8. **escribe la intención** (`auto_merge_head`, `auto_merge_master`, `auto_merge_at`,
   `auto_merge_method`) en el documento: sólo después de pasar la guarda del master de
   upstream, y justo antes de la llamada;
9. llama `Tracker.merge(number, head_sha)`, que pasa el sha exacto sobre el que se decidió
   (`gh pr merge --match-head-commit`) y corre sólo después de que el subproceso de los
   chequeos terminó;
10. si funcionó, escribe `auto_merged_at` y corre `_close_document` en el mismo proceso: el
    camino de `close` de siempre, que clasifica `auto_merged`;
11. si falló, vuelve a leer el PR; **sólo si sigue `OPEN`** limpia `auto_merge_head` a `""`
    (nunca la quita: "" y ausente clasifican igual). Si ya no está abierto, la intención se
    queda: alguien lo mergeó.

Los chequeos sólo corren por el camino existente `CheckoutPresubmit`/`ShellCommands`, en un
worktree descartable bajo `.agentic/worktrees/`. Nada del camino escribe en el repositorio de
`stage0` ni corre `checkout`, `merge`, `reset` o `pull` en el árbol de trabajo del checkout
del producto: el merge de upstream vive en el worktree descartable.

**El método de merge** es el primero que el repositorio permite, en el orden `merge`,
`squash`, `rebase` (`gh repo view --json mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed`;
ninguno permitido es `no_merge_method`, y se comenta). Se prefiere el commit de merge
(`gh pr merge --merge`): conserva los commits de la rama, que `delivery_outcome` lee
para separar los del sistema de los del humano, y no reescribe historia que una squash
perdería. `Tracker.merge` devuelve el método usado y el verbo lo escribe en
`auto_merge_method`.

### Comentarios

Todo comentario del camino empieza por una constante de `poll.py`: `AUTO_MERGE_REFUSED`
(`"Auto-merge refused: "`) o `AUTO_MERGED` (`"Auto-merged: "`). Las dos están en
`resume.SYSTEM_COMMENTS`, así que ninguna se lee como una decisión del humano en la próxima
`agentic resume`. `poll.py` lee `SYSTEM_COMMENTS` con un import local a la función y `resume`
importa de `poll`, el mismo patrón de `AUTO_RESUMED` y `RETAKEN`: sin ciclo de imports de
módulo. El verbo comenta un rechazo que el humano puede accionar **una vez por (head,
motivo)**; las líneas de log del poller no son comentarios.

## Medición y seguridad

**Observabilidad (sección 7 de los estándares).** No se agrega, mueve ni quita ninguna
métrica, label, span ni atributo de span. El hijo no abre span. Las claves nuevas del
documento de tarea, leídas siempre con `.get`, son `auto_merge_head`, `auto_merge_master`,
`auto_merge_at`, `auto_merge_method`, `auto_merged_at`, `merge_checks` (`head`, `master`,
`passed`, `duration_s`) y `merge_attempts` (`head`, `count`). La fila `delivery_outcome` de
`observability/README.md` gana el valor `auto_merged`. Ningún prompt cambia, así que
`prompts.fingerprint` no se mueve.

**Seguridad (sección 8).** El sistema ahora llama `gh pr merge` sobre el repositorio del
producto con las credenciales de `gh` del usuario, sólo para un PR que pasa la decisión. Los
chequeos corren el `setup` y los chequeos de la rama con las credenciales del usuario, igual
que la puerta de entrega ya hace en cada entrega: el merge automático no ensancha lo que ese
código alcanza. La llamada de merge corre después de que terminó el subproceso de los
chequeos.

**Costo (sección 8).** Como máximo `MERGE_ATTEMPTS_MAX = 3` corridas completas de los
chequeos por head. Crece con los PR aprobados abiertos por el tráfico del master, acotado por
head; un hijo de merge por vuelta, en un slot sobrante. El prefiltro del poller trae upstream
y puede escribir una línea de rechazo por vuelta para cada tarea sin cerrar con PR: es costo
de lectura y de log, sin llamadas de modelo.

## Riesgos conocidos

- **Crash ambiguo.** El proceso muere entre la intención y la llamada de merge, y el humano
  mergea después ese mismo head sin tocarlo. Se clasifica `auto_merged` a propósito: ante la
  duda el sistema nunca se acredita el veredicto del humano.
- **Ventana entre el fetch y el merge.** Los segundos entre el último fetch de upstream y
  `gh pr merge` no se pueden cerrar: `gh` no tiene guarda de sha de base. Sólo el head del PR
  va fijado.
- **Tests borrados.** La decisión no detecta un test borrado dentro de caminos de código
  comunes; la única guarda ahí es el `spec-missing-test` de la revisión de Tech Lead.
- **La muestra de autonomía se achica.** Cuanto más mergea el sistema, menos entregas
  juzgadas hay. Debajo de cinco, `eval compare` no muestra tasa. Es el costo declarado de la
  decisión de Zeta, no un defecto.
- **Camino guardado.** El poller no ve el diff, así que sólo el verbo descubre un
  `guarded_path`. Para que no se lance un hijo por vuelta para siempre, el verbo gasta
  entonces los intentos del head (`merge_attempts.count = MERGE_ATTEMPTS_MAX`) y la decisión
  misma lo deja de proponer (`attempts_exhausted`, sólo una línea de log) hasta que un push
  dé un head nuevo. Un diff ilegible o un head inalcanzable no gastan intentos: el verbo se
  detiene sin escribir y la vuelta siguiente lo reintenta.
- **Master ocupado.** Un PR aprobado puede quedar sin mergear tras tres corridas de los
  chequeos (`attempts_exhausted`). Queda para el humano, que es el comportamiento de hoy.
- **Credenciales.** El código de la rama corre con las credenciales del usuario, como en la
  puerta de entrega.
- **Opción descartada.** Volver a correr los chequeos sólo si el diff del master toca los
  archivos del PR. Se descartó: es una heurística sobre qué rompe qué, y la cuenta por head
  ya acota el costo sin depender de ella.

## Consecuencias

- README secciones 2, 8, 9 y 11 dicen que el poller mergea lo que pasa este ADR y el humano
  el resto; la sección 13 gana la fila "el merge del humano como único cierre" → ADR-0045.
- El glosario de Medición gana **Fusionado por el sistema** y precisa **Scorecard** y
  **Resultado de entrega**.
- Los nombres compartidos entre código y este documento: `auto_merge_decision`, `MergeFacts`,
  `MERGE_ATTEMPTS_MAX`, `AUTO_MERGE_REFUSED`, `AUTO_MERGED`, `OUTCOME_CLASS`,
  `AUTONOMY_MIN_JUDGED` y `agentic merge`.

## Adenda (2026-10-06): el método se registra al éxito, no con la intención

El paso 8 de «El poller y el verbo `agentic merge`» lista `auto_merge_method` dentro de la
intención que se escribe antes de la llamada. El código nunca lo hizo así (issue #195), y esta
adenda precisa el texto, no el código.

- **La intención previa al merge** son `auto_merge_head`, `auto_merge_master` y
  `auto_merge_at`. Se escriben en un solo `record_closure`, justo antes de llamar a
  `Tracker.merge`.
- **El método** se escribe junto con `auto_merged_at`, en un solo `record_closure`,
  inmediatamente después de que `Tracker.merge` vuelve sin lanzar, y antes del comentario
  `Auto-merged:` y de `_close_document`. Si `Tracker.merge` lanza, ninguna de las dos claves
  se escribe, ni cuando el PR sigue `OPEN` ni cuando quedó `MERGED`.
- Esto precisa el paso 8 y concuerda con el párrafo «El método de merge», que ya decía que
  `Tracker.merge` devuelve el método y el verbo lo escribe en `auto_merge_method`.

**Por qué no se adelanta el método.**

- Nadie lo lee antes del merge: `close` y `delivery_outcome` sólo comparan `auto_merge_head`
  con el `head_oid` del PR.
- `GhTracker.merge` elige el método y mergea en un mismo verbo. Conocerlo antes obliga a
  partir el port `Tracker.merge`, su adaptador y sus dobles, para registrar antes un dato que
  nadie lee.
- El paso 11 limpia sólo `auto_merge_head` cuando el PR sigue `OPEN`. Un método escrito con
  la intención quedaría huérfano, con el PR todavía sin mergear.

**Riesgo aceptado.** Si el proceso muere entre un `gh pr merge` exitoso y esa escritura, el
documento queda con la intención y sin método. `close` lo clasifica `auto_merged` igual, por
el riesgo «Crash ambiguo», y el método se lee del PR en GitHub. Un lector del método antes del
merge pediría un ADR nuevo.

**Qué no cambia.** Ninguna señal, label, atributo de span ni clave de documento se agrega,
mueve o quita, y ningún prompt cambia: `prompts.fingerprint` no se mueve.

## Adenda (2026-10-06): un `gh pr merge` que falla se cuenta por head (GH-196)

Si `gh pr merge` fallaba y el PR seguía `OPEN`, nada de lo que lee `auto_merge_decision`
cambiaba: `merge_checks` seguía cubriendo el head con `passed=True` y `merge_attempts` sólo
se mueve al correr los chequeos. Cada vuelta del poller lanzaba `agentic merge` y llamaba a
`gh pr merge` otra vez, sin límite. Esta adenda lo acota.

- **Presupuesto propio.** `MERGE_CALLS_MAX = 3` acota las llamadas de merge que fallaron por
  head; `MERGE_ATTEMPTS_MAX` sigue acotando las corridas de chequeos. Son dos costos
  distintos con dos causas distintas y no comparten cuenta. El límite se compara sólo en
  `auto_merge_decision` (`merge_failed`), y el chequeo va justo después de `guarded_path` y
  **antes** de `covers`: un head gastado no vuelve a correr chequeos cuando el master se
  mueve, porque la decisión no pregunta por los chequeos antes de rendirse.
- **Conjunto cerrado.** `MergeFailure` = `no_merge_method`, `gh_unavailable`,
  `gh_unreadable`, `gh_rejected`. `GhTracker.merge` levanta sólo `MergeCallFailed`, con la
  clase elegida en el paso que falló (ADR-0029): `gh` ausente en `repo view` o en `pr merge`
  es `gh_unavailable`; cualquier otro fallo de `repo view`, o un JSON ilegible, es
  `gh_unreadable`; ningún método permitido es `no_merge_method`; un `pr merge` que sale con
  error es `gh_rejected`. No se lee stderr para elegir la clase. Un `ValueError` común que
  llegue al verbo cuenta como `gh_unreadable`. (GH-1517 agrega `gh_transient` y corrige cómo
  se elige la clase: ver la adenda al final.)
- **La clase terminal cuesta una llamada.** Repetir no cambia `no_merge_method`, así que el
  verbo gasta todo el presupuesto de una vez (`TERMINAL_MERGE_FAILURES`).
- **La clave `merge_failures`.** `{head, count, failure}` en el documento de la tarea. El
  verbo la escribe tras cada llamada fallida y **antes** de volver a leer el PR; el poller la
  lee como `merge_attempts`: falta, un `count` que no es entero o otro head leen como 0 y sin
  clase. Un documento anterior a este cambio decide exactamente como antes. En un comentario
  o en la clave sólo aparece un miembro de `MergeFailure` (o `unknown` en el comentario); el
  texto crudo de `gh` queda en las líneas de log del verbo.
- **El comentario.** Al agotarse el presupuesto el verbo comenta una vez por (head, razón)
  `Auto-merge refused: <head> gh pr merge failed: <clase>`, una frase fija de consejo por
  clase (`MERGE_FAILURE_ADVICE`) y `Left for the human to merge.`. Antes de eso sólo loguea
  `merge failed (<clase>), N of 3`.
- **Cambia un "se comenta".** `no_merge_method` ya no llega al humano como razón propia
  sino como la clase dentro de un comentario `merge_failed`. Esto modifica lo que este ADR
  decía en "El poller y el verbo" ("ninguno permitido es `no_merge_method`, y se comenta"):
  el comentario sigue existiendo, con otro texto.

Riesgos conocidos de esta adenda:

- **Fallos transitorios.** Tres fallos transitorios de `gh` seguidos sobre un head entregan
  un PR mergeable al humano. El costo está acotado y no hay bucle.
- **Verbo muerto en `pr merge`.** Si matan al verbo durante `pr merge`, esa llamada no se
  cuenta: cae en el camino ambiguo que ya cubre este ADR. El conteo no se escribe antes de la
  llamada porque un merge exitoso contaría como fallo.
- **Comentario perdido.** Si el comentario se pierde tras el último fallo, el poller no lo
  reintenta: sólo loguea `merge_failed` cada vuelta. Correr `agentic merge --issue N` a mano
  lo publica.
- **Reinicio.** Un head gastado se reinicia sólo con un push, como `attempts_exhausted` y
  `guarded_path`.
- **`gh_rejected` es grueso.** No distingue protección de rama de permisos. Agregar
  `mergeStateStatus` a la consulta del PR queda como seguimiento.

No se agrega ni se mueve ninguna métrica, etiqueta, span ni prompt; `prompts.fingerprint` no
cambia.

## Adenda (2026-10-06): el head revisado se compara por prefijo, y se guarda completo (GH-199)

`auto_merge_decision` comparaba `reviewed_head` con el head del PR por igualdad de texto, pero
`reviewed_head` se guardaba abreviado (`git rev-parse --short`) y el head del PR llega
completo desde el tracker: ningún PR aprobado pasaba y todos se rechazaban con
`head_not_reviewed`. Ahora la comparación vive en un solo lugar del dominio
(`rules.same_commit`) y `review` guarda el id completo (`Workspace.full_head`).

- **Ensanchamiento de §8.** Un `reviewed_head` abreviado guardado cuenta como el head del PR
  cuando es un prefijo hexadecimal de al menos `MIN_SHA_PREFIX` (7) caracteres. Dos ids
  completos se comparan estrictamente. Dos commits distintos que compartan ese prefijo
  podrían pasar esta sola condición; el tope real es `Tracker.merge`, que sigue fijando el
  head exacto con `--match-head-commit`.
- **La puerta.** El head del PR debe ser un id completo, de 40 o 64 hex (`FULL_SHA_LENGTHS`);
  si no lo es, la decisión es `head_not_reviewed` sin llegar a comparar.
- **Riesgo conocido.** Un documento en vuelo con `reviewed_head` abreviado sigue siendo la
  base de la próxima revisión incremental. Si esa abreviatura se volvió ambigua, el diff del
  revisor falla o vuelve vacío. Termina tras una revisión más de cada tarea así; no se
  corrige.
- **Sin señales nuevas.** No se agrega ni se mueve ninguna métrica, etiqueta, span, clave del
  documento ni prompt; `prompts.fingerprint` no cambia. Los rechazos anteriores por
  `head_not_reviewed` de heads sin mover venían del sha abreviado (apostrophe GH-103 / PR
  #108, probablemente también #198).

## Adenda (2026-10-07): un PR cerrado sin mergear no es candidato, y `pr_not_open` va segundo (GH-209)

El poller imprimía cada vuelta `auto-merge #N -> left to the human: open_findings` para una
tarea entregada cuyo PR se cerró sin mergear. La tarea nunca recibe `closed_at` (el barrido
de cierres sólo lo escribe para un PR `MERGED`), así que seguía siendo candidata, y la razón
impresa era engañosa: un PR que no está abierto no dice nada de revisión, aprobación ni
hallazgos. Esta adenda corrige la razón y corta el bucle.

**Tabla de rechazos.** Reemplaza **sólo en el orden** a la de "La decisión": cada condición
queda igual. Es el orden real del cuerpo de `auto_merge_decision`, que rechaza en la primera
que falla:

| `reason` | Se rechaza cuando |
|---|---|
| `not_ready` | la tarea no está en `ready_for_review` |
| `pr_not_open` | el PR no está `OPEN` o no se pudo leer |
| `not_approved` | la unidad revisada (la subtarea `integration`, o la única) no está aprobada |
| `head_not_reviewed` | el head del PR no es el que Tech Lead revisó (`reviewed_head`), o alguno se desconoce |
| `open_findings` | queda un hallazgo `blocking` o `important` abierto (el pliegue `rules.open_findings`) |
| `eval_set_unreadable` | no se pudo leer el set de evaluación: nada prueba que el issue esté fuera |
| `eval_set` | el issue está en el set de evaluación |
| `guarded_path` | el diff toca un camino guardado |
| `merge_failed` | `Tracker.merge` ya falló `MERGE_CALLS_MAX` veces sobre este head |
| `checks_failed` | los chequeos grabados cubren este head en este master y fallaron (si no lo cubren, se pasa a la condición siguiente) |
| `attempts_exhausted` | los chequeos ya corrieron `MERGE_ATTEMPTS_MAX` veces sobre este head y el master volvió a moverse |
| `master_moved` | lo da sólo el verbo, tras su último fetch: el master se movió entre los chequeos y el merge |

No se agrega `pr_closed`: `pr_not_open` ya cubre mergeado, cerrado e ilegible. El literal
`MergeRefusal` y su docstring sólo mueven `pr_not_open` a continuación de `not_ready`; el
resto de su orden (`eval_set` antes de `eval_set_unreadable`, `merge_failed` al final) ya
discrepaba del cuerpo antes de este cambio y no se toca.

**El salto.** `rules.pr_abandoned(state)` es un predicado puro, verdadero sólo para `"CLOSED"`.
`poll.gather_merges` lo llama tras leer el PR: una tarea cuyo PR lee `CLOSED` no da candidata
ni línea, **cualquiera sea su `status`**. El poller **no escribe nada** en el documento: ni
`closed_at`, ni `delivery_outcome`, ni otra clave. Se rechazó que el barrido de cierres
escriba `closed_at`: haría que el poller escribiera resultados juzgados, y hoy sólo lo hace
`agentic close`, que corre un humano. `pr_abandoned` decide sólo la candidatura a merge, nunca
si una tarea está cerrada. `auto_merge_decision` sigue siendo el único lugar que decide un
merge automático: el salto sólo puede descartar una tarea, nunca volverla candidata.

Sigue igual: un PR ilegible (`None`, o `ValueError`/`OSError` al leerlo) llega a la decisión
y se rechaza como `pr_not_open`, con su línea cada vuelta (antes salía `head_not_reviewed`);
un PR `MERGED` imprime una línea `pr_not_open` en la vuelta anterior a que el hijo de cierre
escriba `closed_at`; un PR reabierto, o con un head nuevo, vuelve a ser candidato en la
lectura siguiente, porque no se recuerda nada entre vueltas.

**Segundo cambio de comportamiento.** Una tarea en un estado distinto de `ready_for_review`
cuyo PR está `CLOSED` ya no imprime `not_ready` cada vuelta. Y para un PR no abierto con una
falla anterior (aprobación, head, hallazgos) la razón impresa pasa a ser `pr_not_open`.

**Costo que queda por vuelta.** Cada documento cerrado sin mergear sigue costando una llamada
a `gh` por vuelta, la misma que ya hace `gather_closes`, y `awaiting_merge` sigue forzando un
fetch del upstream por vuelta. Ambos escalan con la cantidad de esos documentos, no con el
tamaño de los datos, y terminan cuando un humano corre `agentic close`. El verbo
(`agentic merge --issue N` a mano) no cambia sus lecturas previas a la decisión (prune,
quitar el checkout huérfano, `fetch_commit`, `changed_paths`): el nuevo orden sólo cambia la
razón que informa, nunca su costo.

Riesgos conocidos de esta adenda:

- **Se pierde la última señal automática.** Condición: el PR lee `CLOSED`, el documento tiene
  `pull_request` y no tiene `closed_at`, sea cual sea su `status`. Incluye un PR cerrado por
  una persona, por borrar la rama o por una limpieza. Esa tarea queda sin juzgar, fuera del
  Scorecard e invisible para el poller. Sólo `agentic close --all` o `agentic close --issue N`
  actúan sobre ella. Seguimiento: reportar estas tareas por una lectura que el humano ya
  corre, en un issue aparte.
- **Tres lectores del estado del PR.** Interpretan la misma población por separado: la
  candidatura a merge (`rules.pr_abandoned`), el barrido de cierres del poller (sólo
  `MERGED`) y `agentic close`. Unificarlos alcanza al Scorecard, así que es otro issue.
- **El enum no se verifica en ejecución.** `PullRequest.state` es un `Literal`, pero
  `GhTracker` pasa el valor de GraphQL sin comprobarlo. Un cambio de ortografía cae en una
  línea `pr_not_open` visible, nunca en silencio. El test del adaptador lo vigila.

No se agrega ni se mueve ninguna métrica, etiqueta, span, clave del documento ni prompt;
`prompts.fingerprint` no cambia.

## Adenda (2026-10-07): el merge apunta al pull request guardado, nunca al número del issue (GH-211)

El paso 9 llamaba `Tracker.merge(number, head_sha)` con el número del **issue**, y el adaptador
corría `gh pr merge <número>`. Cuando el issue y su pull request tienen números distintos
(GH-209 y el PR #210), `gh` rechazaba el merge; cuando el número del issue es el de otro PR
abierto, sólo `--match-head-commit` impedía mergear el PR equivocado. Esta adenda reemplaza,
por nombre, `Tracker.merge(number, head_sha)` del paso 9; el texto de ese paso queda como
estaba.

- **La llave.** `Tracker.merge(reference, head_sha)` recibe la referencia al pull request que
  `deliver` guardó en el documento (la URL), la misma llave que ya usa
  `Tracker.pull_request(reference)`. Nunca recibe un número de issue. El caso de uso pasa la
  referencia como un `str` opaco.
- **Quién la lee.** Sólo el adaptador la interpreta, con el mismo `pull_request_number` que
  usa `pull_request(reference)`.
- **Qué recibe `gh`.** `gh pr merge` recibe el número ya extraído, no la URL, y resuelve el
  repositorio desde `product_dir`, exactamente como `pull_request`: toda llamada a `gh` corre
  con `cwd=product_dir`. Así la lectura y el merge ven el mismo repositorio. Por eso la URL no
  se pasa a `gh`: podría llegar a un repositorio que la lectura nunca miró.
- **Una referencia ilegible.** El verbo se detiene en su primera lectura de `pull_request`,
  con `tracker_error`, antes de escribir la intención y antes de correr los checks. Dentro del
  adaptador, `merge` la lee antes de cualquier llamada a `gh` y un fallo es
  `MergeCallFailed("gh_unreadable")`, nunca un `ValueError` pelado. No hay clase nueva de
  `MergeFailure`.
- **Lo que no cambia.** El orden de la intención y del método, `_after_failure`, la elección
  del método y las clases de fallo por paso siguen igual.

No se agrega ni se mueve ninguna métrica, etiqueta, span, clave del documento ni prompt;
`prompts.fingerprint` no cambia.

## Adenda (2026-10-07): un merge-checks rojo dice qué falló y por qué (GH-212)

Un `merge_checks` con `passed: false` no decía qué check falló ni qué imprimió; un humano
tuvo que correr los siete de nuevo. Ahora el registro lo dice. La decisión de mergear no
cambia: `auto_merge_decision` y `MergeRefusal` siguen leyendo solo `passed`.

- **Claves de `merge_checks`.** `head`, `master`, `passed` y `duration_s` conservan nombre y
  sentido. Se agregan `checks` (una entrada `{name, passed, tail?}` por check declarado, en el
  orden declarado, y `tail` solo en las que fallaron) y `failed_step` (solo cuando `passed` es
  falso). Ambas se leen con `.get` (`[]` y `None`). Una entrada del `witness` que discrepa va al
  final; una que coincide no se registra; un paso de `setup` rojo es una entrada con el nombre de
  su clave.
- **`failed_step`** toma un valor del conjunto cerrado `worktree | conflict | setup | no_checks |
  witness | checks`. Lo arma `presubmit.merge_checks_record`, la única función que construye el
  registro; `passed` es la misma expresión de antes, movida ahí.
- **El tail.** Se limpia (secuencias ANSI CSI/OSC fuera, caracteres de control salvo `\n` fuera,
  tabs a cuatro espacios), luego las últimas `TAIL_LINES = 30` líneas, luego los últimos
  `MERGE_TAIL_CHARS = 2000` caracteres. Se guarda como lista de líneas: un escalar de varias
  líneas rompe la cirugía de una línea de `record_closure`. Solo se muestra; nunca se parsea ni
  se ramifica sobre él.
- **Tres superficies.** El log del hijo (`log`, con el resumen y cada tail indentado), la línea
  del poller (`... left to the human: checks_failed (Failed: tests)`, solo para `checks_failed`
  y solo si el registro es de ese head) y el comentario `Auto-merge refused:` (primera línea
  idéntica a la de siempre, luego el resumen y los tails, luego `Left for the human to merge.`).
  Cada tail va en una cerca con un acento grave más que la racha más larga que contiene; solo en
  el comentario, `@` y `#` seguidos de un carácter de palabra reciben un U+200B. El comentario
  no pasa de `MERGE_COMMENT_MAX = 60_000`: se sueltan tails desde la última entrada hacia atrás y
  los nombres siempre quedan.
- **Dedupe.** `checks_failed` compara (primera línea, línea de resumen): los mismos checks
  fallando callan aunque el tail cambie; otros checks fallando en el mismo head comentan de
  nuevo. Toda otra razón compara solo la primera línea, como antes.
- **Por qué no se reintenta antes de rechazar.** Convertiría un rojo en un merge, en el único
  camino que mergea sin un humano. Con el check nombrado, un humano puede decidir si fue un
  flake. Queda como issue de seguimiento.
- **§7.** No se agrega ni se mueve ninguna métrica, etiqueta ni atributo de span; las claves
  nuevas del documento son `merge_checks.checks` y `merge_checks.failed_step`, solo agregadas.
  `prompts.fingerprint` no cambia.
- **Con ADR-0046.** El merge sigue sin correr nunca una forma affected-only: un CI verde y fresco
  ocupa el lugar de la corrida completa del merge, así que el producto que declara `ci` y
  `affected_checks` debe correr la suite completa en ese CI. El camino local (sin `ci`, o con el
  CI verde pero viejo) corre las formas completas como dice ADR-0046.
- **§8.** Se ensancha: la salida de los checks y del `setup` del propio producto, limpia y
  acotada, llega al comentario del issue y al frontmatter. Quienes la ven son quienes ya leen el
  documento de tarea, donde `checks_markdown` ya copia los tails rojos. Costo: a lo sumo
  (checks + witness) × 2 KB por registro rojo, que se parsea en cada ronda del poller.
- **Riesgos conocidos.** Nada redacta secretos: un check o paso de `setup` que imprima uno lo
  publica. La salida de instalación ahora puede aparecer en un comentario. Unos 14 KB de
  frontmatter se parsean por ronda en una tarea roja. Un head cuyo último comentario vino del
  código anterior recibe un comentario más. Un flake queda nombrado, no reintentado.

## Adenda (2026-10-07): un producto que declara su CI lo usa como puerta de merge (GH-216)

Un producto con CI de GitHub en cada pull request ya corría ese CI antes de que el sistema
llegara al merge, y el sistema lo ignoraba: repetía todos los checks en la máquina compartida.
El resultado fueron dos casos del 2026-10-07: un PR aprobado con el CI rojo (apostrophe#146) y un
PR con el CI verde que la puerta local rechazó por carga (apostrophe#147). Esta adenda cambia la
puerta solo para el producto que lo pide.

- **Opt-in, sin detección.** `.agentic/stack.yaml` gana la clave `ci`: la lista de nombres exactos
  de check-run que gobiernan el merge (lista no vacía de textos no vacíos, sin duplicados; una
  clave mal formada es un `ValueError` que nombra la clave y la fuente). Se lee en la base de la
  tarea, como `checks` (ADR-0016, ADR-0044). Sin la clave el producto sigue el camino local de
  esta ADR sin ningún cambio, y no hay un fallback por detección de "no hay checks": un CI que no
  reporta nada sería leído como verde por quien no lo declaró. Un job condicional o una matriz se
  declaran con los nombres que GitHub reporta (`check (3.12)`, nunca `check`); `SKIPPED` cuenta
  como rojo, así que un job condicional no se declara.
- **Un solo veredicto.** `ci.ci_state` (dominio) es el único lugar donde el CI se clasifica
  verde, rojo o pendiente, desde los valores enum crudos de GraphQL; nada lee stderr ni prosa. El
  nombre se compara exacto, nunca por prefijo. Un nombre declarado que nunca se reporta es
  pendiente y queda en `missing`. Un valor desconocido es rojo, nunca verde.
- **El head debe ser el revisado.** El reporte se lee en una sola consulta GraphQL junto con su
  oid de commit; cuenta solo si ese oid es completo y `same_commit` con el head del PR y con el
  head revisado. Otro head es `wait`, nunca verde. Un reporte ilegible (`CiUnreadable`, causa
  `gh_unavailable` o `gh_unreadable`) es distinto de un reporte legible al que le falta un check.
- **`wait`, una decisión nueva.** `auto_merge_decision` gana el tipo `wait` y las razones
  `ci_failed`, `ci_missing` y `ci_unreadable`. El CI pendiente, un head distinto y un reporte
  ilegible esperan: el verbo sale sin escribir el documento, sin comentar y sin mover
  `merge_attempts` ni `merge_failures`, y la siguiente ronda lo reintenta. La espera tiene un tope
  declarado (`CI_WAIT_MAX_S = 3600`, un valor declarado, no medido), medido desde `pushed_at`
  (solo si `pushed_head` es el head del PR) o desde el `createdAt` del PR; nunca desde la fecha de
  un commit. Pasado el tope, un pendiente se rechaza como `ci_missing` y un ilegible como
  `ci_unreadable`. El CI rojo se rechaza como `ci_failed`, con una línea por check (nombre,
  conclusión, enlace) y sin tails. `ci_missing` nombra los checks declarados que nunca se
  reportaron; `ci_unreadable` nombra `gh` y la clase de causa, nunca un check del producto. El
  dedupe de GH-212 aplica sin cambios.
- **Frescura: se vuelve a los checks locales, no se reejecuta el CI.** El CI corre sobre el PR
  mergeado con su base; si master se movió desde entonces el resultado puede no valer. Se eligió
  no reejecutar el CI (`gh run rerun`) ni empujar un commit vacío: ambos mueven o repiten un head
  que el Tech Lead ya revisó. El CI verde cuenta como fresco solo si la base con la que corrió es
  el master actual, o si `Workspace.contains` responde `yes` (el head contiene a master, tras
  traer ambos shas). Un `contains` que no se puede leer cuenta como viejo, nunca como fresco.
  Verde y fresco: `agentic merge` no crea worktree, no corre `setup` ni checks, y mergea. Verde y
  viejo: sigue el camino local de esta ADR, sin cambios, y un check local rojo es `checks_failed`
  con los nombres, para el humano.
- **La puerta de `base_sha` falló.** Saber la base del CI exigía `pull_requests[0].base.sha` de
  las corridas de Actions; en este repositorio `pull_requests` viene vacío en cada corrida, así
  que `base_sha` queda siempre `None` y la frescura sale solo de `contains`. El poller nunca llama
  a git: lee con `ci_fresh=None` y solo decide si lanzar el verbo. Consecuencia: un head que no
  contiene a master cae al camino local, y el timeout por carga de apostrophe#147 puede repetirse
  en ese camino más angosto.
- **Claves del documento.** `auto_merge_via` (`ci` o `local`) se escribe solo si el producto
  declara `ci`; una clave ausente se lee como `local`. `auto_merge_ci` lista `{name, link}` de las
  corridas en que se apoyó y se escribe en el mismo `record_closure` que la intención; un merge por
  CI no escribe `merge_checks`. El comentario `Auto-merged:` nombra los enlaces. `deliver` guarda
  `pushed_head` y `pushed_at` en el documento del checkout del producto, sin hacer ningún commit
  después del push. Todas son claves nuevas, solo agregadas y leídas con `.get`.
- **El poller.** Ante un `wait` agrega una línea
  `auto-merge #N -> waiting: ci <pending|missing|unreadable> <nombres o causa> (<n>s of 3600)`,
  con `?` si no hay ancla; no imprime la línea de rechazo antes del tope. Lanza el verbo solo para
  `merge` o `run_checks`.
- **Lado de la revisión.** Si la base de la tarea declara `ci`, el Tech Lead recibe una sección
  `### CI` escrita por el sistema, con cada check declarado en el head revisado (estado y enlace)
  y el mismo check en el último commit de la rama base. Un check declarado rojo en el head lo
  registra el código, no el revisor: un hallazgo `blocking` (`process-suite-red`, ubicación
  `CI: <nombre>`, con el enlace de la corrida como evidencia), o una `observation` con ambos
  enlaces si el mismo check también está rojo en la rama base (ya era un rojo previo). No se
  duplica un enlace que ya aparece en la evidencia de otro hallazgo de la misma salida, y el
  veredicto se deriva de los hallazgos como siempre, así que una aprobación sobre un CI rojo sale
  `returned`. Los dos prompts de revisión ganan una línea que lo dice, por lo que
  `prompts.fingerprint` cambia para `tech_lead_review` y `tech_lead_review_light`.
- **Límite conocido de la revisión.** `deliver` empuja y abre el PR después de la revisión de
  integración, así que en una corrida nueva la revisión suele no tener CI que leer; la guarda de
  revisión solo dispara al reanudar o revisar de nuevo un head ya empujado. La guarda que siempre
  aplica es la puerta de merge. Mover el push antes de la revisión de integración queda como
  issue de seguimiento.
- **§7.** No se agrega, mueve ni renombra ninguna métrica, etiqueta ni atributo de span. Las
  claves nuevas del documento son las de arriba. Hace falta un `bl-*` nuevo al mergear por el
  `prompts.fingerprint` movido.
- **§8.** Se ensancha: el sistema lee check-runs, estados y corridas de workflow por `gh` con las
  credenciales del usuario; no escribe nada nuevo en GitHub. Costo: una llamada GraphQL por
  candidato por ronda del poller, una por pasada de revisión y una llamada `gh api` en el verbo,
  solo para productos que declaran `ci`; crece con los candidatos abiertos, no con el tamaño de los
  datos. La carga local baja: los checks locales corren solo cuando el CI es verde pero viejo.
- **Riesgos conocidos.** Un `gh` ausente o ilegible espera hasta el tope y luego se rechaza. La
  declaración rige desde la tarea posterior al merge, porque el stack se lee en la base. Si
  `deliver` muere entre el push y `finish`, el reloj cae al `createdAt` del PR. El dedupe de
  enlaces depende de que el revisor no cite uno literalmente.

## Adenda (2026-10-08): la sección CI llega bajo un solo encabezado (GH-226)

- El revisor lee `## CI`, escrito por `context_for`; `ci_review.py` no escribe ningún encabezado
  propio en el cuerpo de la sección (antes lo empezaba con `### CI` y el revisor veía los dos).
- Esto reemplaza, por nombre, la `### CI` que la adenda de GH-216 dio como nombre de la sección que
  mencionan los prompts de revisión; los dos prompts ahora nombran `## CI`.
- `prompts.fingerprint` cambia solo para `tech_lead_review` y `tech_lead_review_light`, y se pide un
  `bl-*` nuevo al mergear.
- No se mueve ninguna métrica, etiqueta, atributo de span ni clave del documento.

## Adenda (2026-10-16): el merge y los chequeos no cuentan contra el tope (GH-263)

El 2026-10-16 un PR aprobado y mergeable de apostrophe (GH-135, PR #241) esperó unos 15 minutos
detrás de dos corridas largas (GH-237, GH-166) que ocupaban los dos slots de
`AGENTIC_MAX_CONCURRENT_RUNS=2`, y el poller sólo escribió `nothing to do this round`. Un
`agentic merge --issue 135` a mano lo mergeó en pocos minutos.

- **Decisión.** Los hijos que no corren modelo quedan **exentos del tope**, no sólo con
  precedencia: darle precedencia no ayuda cuando los dos slots ya están ocupados por corridas de
  horas, y estos hijos gastan CPU y tiempo, no sesión ni plata. Terminar lo entregado primero era
  la regla del operador.
- **Esto reemplaza, por nombre,** dos frases de la adenda de GH-178: "un merge nunca le saca el
  lugar a trabajo de roles" y "un hijo de merge por vuelta, en un slot sobrante".
- **Tipos.** `rules.RunKind = Literal["role", "merge", "land_checks", "land_model"]` y
  `rules.counts_against_cap(kind)`, el único lugar que decide si un hijo cuenta: un `match`
  exhaustivo que termina en `assert_never`, verdadero para `role` y `land_model`. `run_kind_of`
  asigna el tipo a cada paso de `land`: `rerun` y `file_followups_and_land` son `land_checks`; el
  resto, y las recuperaciones sin paso, `land_model`. Todo `sync_master` es `land_model`, aun el
  limpio: `landing_sync.sync_master` reabre la tarea y lanza un `resume` (una pasada de modelo)
  cuando el merge toca los paths revisados, choca al correr o falla el sync o el push, y nada de
  eso se sabe antes de correrlo; un hijo exento nunca lanza un `resume`.
- **Registro.** Cada registro de corrida gana `kind`; uno ausente, desconocido o ilegible se lee
  como `role`. Se escribe una vez, a un temporal y `os.replace`, y no se reescribe mientras el hijo
  corre. `merge` se registra como `merge`; `run` y `resume` como `role`.
- **`--run-kind`.** El poller lanza `agentic land --issue N --run-kind {land_checks,land_model}`
  (por defecto `land_model`). `land` compara su tipo con el paso que recalcula: un hijo
  `land_checks` que encuentra un paso que gasta modelo no registra nada, no lanza nada y devuelve
  `skipped/run_kind_mismatch`.
- **Cota combinada de uno.** A lo sumo un hijo exento (`merge` o `land_checks`) vivo en la
  máquina y a lo sumo uno arrancado por vuelta, el merge antes que el `land`. La cota es del lado
  del plan y sólo rige para lo que arranca un poller: un `agentic merge` o `agentic land` directo
  de una persona no se frena ni se rechaza al registrarse.
- **Orden.** Las acciones exentas van al final de `PollPlan.actions`, para que la espera de hasta
  60 s a que un hijo se registre nunca demore una acción de rol. Un `land_model` sigue pidiendo un
  slot sobrante y va después del lanzamiento.
- **Un hijo por tarea.** `gather_merges` salta toda tarea que ya tiene un hijo registrado vivo de
  cualquier tipo en este producto, con la misma lectura de `live()` que el conteo.
- **Líneas de espera.** `poll_plan` devuelve `PollPlan(actions, deferred)`; cada `Deferred`
  (`no_slot` o `exempt_busy`) es una línea del poller, y una vuelta con una espera nunca escribe
  `nothing to do this round`.
- **§7.** No se agrega, mueve ni renombra ninguna métrica, span, atributo de span, etiqueta, clave
  del documento ni prompt; `prompts.fingerprint` no se mueve. Lo nuevo: las líneas de espera del
  poller, la línea de resultado `run_kind_mismatch` y el campo `kind` del archivo de registro de
  corridas, que vive fuera de todo repo.
- **§8.** Se ensancha: el poller puede correr un hijo `merge` o `land_checks` por encima de
  `AGENTIC_MAX_CONCURRENT_RUNS`. Costo: CPU y tiempo de pared, no sesión ni dólares. El costo por
  vuelta no crece con el tamaño de los datos: una lectura más de los registros vivos, que el poller
  ya hacía.
- **Riesgos conocidos.** Un `agentic land` directo de una persona se registra como `land_model` y
  cuenta aunque su paso sólo reejecute chequeos: se equivoca hacia retener trabajo. El poller
  clasifica con el sha de upstream que memorizó y el hijo recalcula después; un desacuerdo estable
  repite `run_kind_mismatch` cada vuelta y sólo se ve en la línea del hijo. Un conjunto de chequeos
  exento corre junto a hasta `cap` corridas de rol; si la máquina aún se sobrecarga, la palanca es
  el valor de esa cota y no el tope. Los registros escritos antes de este cambio no tienen `kind` y
  cuentan como `role` hasta que mueren.

## Adenda (2026-10-16): un aterrizaje entregado usa un cupo reservado, no queda exento (GH-270)

Caso: GH-131 (PR #252) y GH-247 (PR #259), aprobados y con `merge_conflict`, esperaron horas `land #N waits: no_slot` porque dos corridas largas de rol ocupaban el tope. Mover el aterrizaje antes del lanzamiento no alcanza: con `available_slots == 0` la precedencia no desaloja a nadie.

Decisión: `rules.LAND_HEADROOM = 1`. Un aterrizaje `land_model` puede arrancar mientras las corridas vivas que cuentan (`role` + `land_model`) sean menos que `AGENTIC_MAX_CONCURRENT_RUNS + LAND_HEADROOM`. Lanzamientos, reanudaciones y retomas usan el tope sin más. `counts_against_cap` no cambia. Se descartó la exención: el costo real del aterrizaje es la reanudación que lanza (`agentic resume --detach`, registrada como `role`), que ya cuenta, y una cota aparte no acotaría nada. Se descartó la expropiación: cambiaría corridas en curso.

- Orden: cierres, retomas, reanudaciones debidas, el aterrizaje `land_model` más bajo, el lanzamiento, hijos exentos. Con `R` = retomas + reanudaciones de la vuelta, `slots_left = max(available - R, 0)` y `L = land_slots - R`: si `slots_left > 0` y `L > 0` consume un cupo del plano; si `slots_left == 0` y `L > 0` usa el reservado y no consume; si `L <= 0` queda `Deferred(no_slot)`. `poll_plan(..., land_slots=None)` equivale a `available_slots`; `run_once` pasa `max(cap + LAND_HEADROOM - live, 0)` con `live` sin recortar.
- El aterrizaje no arranca mientras `account_paused`: una pausa `account_limit` de este producto, ni agotada ni persistida, espera su calendario (`Deferred(..., "pause_waiting")`). No mira pausas `upstream`/`network` ni el pacing. Riesgo conocido: el 429 de otro producto de la misma cuenta no se ve; el costo es casi nulo porque el 429 llega en el primer turno.
- Hueco aterrizaje-reanudación: `spawn_and_mark` escribe `resume_spawns`/`resume_spawned_at` y después espera, hasta `REGISTER_WAIT_S`, una entrada `(producto, tarea, kind="role")`; si vence, lo registra en una línea y termina (qué responde `land` cuando vence lo reemplaza la adenda GH-1555 de ADR-0048: la marca queda y la respuesta es `stopped` con `resume_not_registered`). `_await_registration` gana `kind` y `product` opcionales; sin ellos, igual que antes. El registro sigue siendo la única fuente de `live`.
- §8: las corridas vivas que cuentan pueden llegar a tope + 1 (con el tope por defecto de 1, dos sesiones), sólo por un aterrizaje o su reanudación; a lo sumo uno a la vez por máquina, acotado por tarea por `LANDING_PASSES_MAX` y `LANDING_SYNCS_MAX`. Un `sync_master` limpio retiene el cupo lo que dura su `agentic land`; no se parte en dos clases en esta tarea.
- §7: sólo se mueve una línea de poll (`pause_waiting`); ninguna métrica, etiqueta, atributo ni clave de documento.

## Adenda (2026-10-23): el conflicto tiene dos lecturas y un solo hecho (GH-326)

Caso: el PR #324 (GH-320) quedó `CONFLICTING` en GitHub, que no corre los workflows de `pull_request` sobre un PR en conflicto; el CI nunca reportó y el poller esperó `CI_WAIT_MAX_S` como `ci_missing` antes de que `land` actuara. La sonda `merge-tree` de GH-255 no lo detectó; el material no dice si devolvió `False` sobre un master fresco, si midió contra un `upstream.sha` viejo o si `conflict_probe_wanted` era falso.

Decisión: `MergeFacts.conflicts` sigue siendo un solo hecho, derivado en un solo lugar, `rules.merge_conflicts_from`. Es `True` cuando GitHub lee `CONFLICTING` y esa lectura se hizo sobre la cabeza (`head_oid`) y la punta de la base (`base_oid`) que el poller o el verbo están decidiendo (`same_commit` con `pr_head` y `current_master`); en cualquier otro caso (`MERGEABLE`, `UNKNOWN`, sin lectura, cabeza vieja, base distinta o ausente) vale lo que dio la sonda, sin cambios. `UNKNOWN` (GitHub aún calcula) no es un conflicto: se relee en la vuelta siguiente, sin espera añadida. `assess_merge` y `merge_task` pasan por la misma función, y el verbo la vuelve a consultar en su última mirada antes de `Tracker.merge`.

- Sin valor nuevo en `MergeRefusal`: la negativa sigue siendo `merge_conflict`, fuera de `COMMENTED`, y `landing_step` no cambia. Cada línea de log de `merge_conflict` nombra su origen, `github` o `probe`: texto libre, no una etiqueta.
- Un conflicto que GitHub ve y git no puede repetir `sync_master`; lo acota `LANDING_UNSYNCED_MAX` por sha de upstream.
- §7: ninguna señal se mueve. §8: dos campos escalares más en una consulta GraphQL que ya se hace una vez por tarea y por vuelta; el costo sigue siendo proporcional a los PR abiertos.

## Adenda (2026-10-26): terminar antes de empezar (GH-362)

Caso: desde 2026-10-12 el poller de apostrophe escribió `land #N waits: no_slot` 139 veces, y el 25 de octubre el aterrizaje de agentic-system #352 esperó mientras corridas de apostrophe llenaban cada cupo. El Cupo reservado de GH-270 es de un producto: el poller de A no ve que el de B llena la máquina mientras un aterrizaje de A espera. Esta adenda enmienda la de GH-270; no cambia `counts_against_cap` ni `LAND_HEADROOM`.

Decisión, dos reglas del plan:

- **Espera de aterrizaje.** Cada poller, con el `plan.deferred` de la vuelta, publica en el registro de corridas qué aterrizajes `land_model` suyos esperan cupo (`holds_launches`: sólo `Deferred("land", _, "no_slot")` y `Deferred("land", _, "land_queued")`; `exempt_busy` y `pause_waiting` nunca publican). La escritura va dentro de `registry.exclusive()`, justo después de `poll_plan` y antes de `execute`, así que ninguna salida deja el registro de la vuelta anterior: una vuelta sin espera borra el archivo. El archivo es `waiting/<sha256(raíz de tareas resuelta)[:12]>.json` con `{product, root, written_at, boot_id, since, issues}`, entero, junto a `launches/` y `spend/`. Mientras otra raíz tenga un registro fresco, `poll_plan(others_landing=True)` retiene todo arranque que cuenta y está por debajo de un aterrizaje: lanzamientos, reanudaciones y retomas de cualquier fase. Los aterrizajes, los cierres y los hijos exentos no se retienen; un producto nunca se retiene a sí mismo (compara su clave de raíz).
- **Vencimiento sin que el escritor lo limpie.** El adaptador descarta un registro más viejo que `rules.LAND_WAIT_TTL` (15 min), uno de otro `boot_id` y uno ilegible (con una nota); no decide nada más: si un registro retiene algo lo decide `rules.poll_plan`. Un poller muerto nunca retiene a otro por más de 15 minutos, y uno vivo reescribe cada vuelta.
- **Cercanía.** `rules.CLOSENESS = ("launch", *PHASES, "delivered", "land")` y `rules.closeness(state)`; `poll_plan` arranca retomas y reanudaciones en orden `(-rango, tipo, issue)`, la retoma antes que la reanudación a igual rango, y el aterrizaje compite con el rango de `land`. Con un `run_once` de producción (`H = A + 1` o `H = A = 0`) arrancan los mismos hijos que antes y sólo cambia el orden de las acciones. Reparto del cupo, con `A = available_slots`, `H = land_slots` y `n` las retomas y reanudaciones que podrían arrancar:

  | caso | aterrizaje | retomas y reanudaciones, en orden de rango | el lanzamiento ve |
  |---|---|---|---|
  | `account_paused` | `Deferred(pause_waiting)` | `min(n, A)`, plano | `A - started` |
  | `H <= 0` | `Deferred(no_slot)` | ninguna | 0 |
  | `H > 0`, `A > n` | cupo plano | las `n`, plano | `A - n - 1` |
  | `H > 0`, `A <= n`, `H > A` | cupo reservado | `A`, plano | 0 |
  | `H > 0`, `A <= n`, `H == A` | cupo plano | `A - 1`, plano | 0 |

  Retomas y reanudaciones nunca usan el cupo reservado y a lo sumo un aterrizaje arranca por vuelta.
- **Aterrizaje contra aterrizaje (primero en llegar, primero en aterrizar).** Dos productos con un aterrizaje esperando se disputan el único cupo reservado de la máquina; gana la espera más vieja. `rules.land_queued_behind(own_since, own_key, others)` es verdadero cuando algún registro vigente de otra raíz tiene un `since` anterior al propio, y a igual `since` gana la `root_key` menor; un producto sin espera propia todavía (`since` nulo) va detrás de cualquier registro vigente. `run_once` lo calcula de la misma lectura de `land_waits` y se lo pasa a `poll_plan(earlier_land_wait=...)`: mientras es verdadero, el aterrizaje `land_model` que habría arrancado queda `Deferred("land", n, "land_queued")` y no ocupa cupo (el siguiente sigue en `no_slot`; `pause_waiting` gana si hay pausa por límite de cuenta; los hijos exentos no se tocan). `land_queued` abre una Espera de aterrizaje igual que `no_slot` (`holds_launches`): publica un registro que conserva su `since` (`land_wait_since`), así que conserva su lugar en la fila, y `scripts/poll_waits.py` cuenta las dos razones como la misma espera abierta. La espera más vieja no va detrás de ninguna, así que no hay interbloqueo; un escritor muerto vence a los 15 minutos y libera la fila. Riesgo conocido, acotado: si el registro propio se pierde (vence o se borra a mano) mientras el aterrizaje espera, el producto vuelve a empezar con `since` nulo y cede ante cualquier registro vigente hasta que publique el suyo; pierde su lugar, no el aterrizaje.
- **Costo asumido.** Un producto con varios aterrizajes seguidos retiene los arranques de los otros mientras dure su cola; es el precio de terminar antes de empezar.
- **Fuera de alcance.** La serialización de los hijos exentos (`exempt_busy`, adenda de GH-263) no cambia; una corrida lanzada a mano nunca se retiene ni se rechaza, sólo cuenta en `registry.live()` contra el tope; y esta adenda no afirma que el tiempo hasta el merge mejore: lo que mide `scripts/poll_waits.py` es la espera del aterrizaje en el diario del poller.
- **§7.** No se agrega, mueve ni quita ninguna métrica, span, etiqueta, clave del documento ni prompt; lo nuevo es el archivo `waiting/` del registro, fuera de todo repo. **§8.** Un archivo más por producto; el costo por vuelta es lineal en el número de productos (dos o tres) y no crece con los datos.

## Adenda (2026-10-27): una ganancia inerte del master no invalida los chequeos (GH-353)

Caso: `merge.run_checks` corre la suite entera cuando el master se movió desde el pase registrado, aunque lo que el master ganó no pueda cambiar ningún chequeo. Con varias tareas en vuelo el master se mueve entre vueltas, y cada suite de ~30 minutos retrasa también a las demás tareas aprobadas (un solo hijo de merge o `land_checks` por máquina, GH-263). Esta adenda enmienda la regla de reutilización de GH-326/GH-335 (`checks_head == pr_head` y `checks_master == current_master`); no cambia la negativa de la regla de solapamiento.

Decisión:

- **La regla.** Un pase registrado sobre un master anterior sigue valiendo cuando la **ganancia** del master desde ese pase (`git diff <master de la fila>..<master actual>`) es **inerte**: tiene al menos un camino, ninguno cae en el conjunto nunca-inerte y todos coinciden con algún glob que el producto declara. Lo calcula una sola función pura, `domain/master_gain.py` (`gain_inert`, `masters_covered`); ningún adaptador, poller ni nodo lo repite.
- **La negativa del solapamiento se mantiene.** "Volver a correr sólo si el diff del master toca los archivos del PR" sigue rechazada: los caminos de la tarea no entran en la regla, porque caminos disjuntos pueden chocar semánticamente. Lo único que se mira de la tarea es que no edite `.agentic/stack.yaml` (ahí vive la declaración) y que se conozca su lista de caminos; si no, no está cubierto. Para los productos que declaran `merge_disjoint`, ver la adenda de 2026-11-29 (GH-1241).
- **`merge_inert`.** Clave opcional del stack, lista de globs, leída de la cabeza del PR (no del master): una tarea que cambia la declaración la cambia en su propia cabeza, y la regla se niega. **El sistema no trae ningún valor por defecto**: sin declaración, o con una vacía, todo producto decide exactamente como antes. Declararlo es una promesa del producto de que ningún chequeo lee esos caminos.
- **Nunca inerte.** Definido una vez en `master_gain.py`, ningún glob declarado lo puede habilitar: `.agentic/stack.yaml`, todo `.agentic/**` salvo `.agentic/tasks/*.md`, `.github/**`, `CODING_STANDARDS.md`, un camino fuera del repo y todo lo que `check_results.env_drifted` marca (manifiestos y locks a cualquier profundidad, caminos que un comando de setup nombra). No pregunta a `rules.guarded_path`.
- **El comparador.** Segmento a segmento, con `posixpath.normpath` y sensible a mayúsculas: `*`, `?` y `[...]` no cruzan un `/`; un segmento `**` entero vale cero o más segmentos (`docs/*.md` no coincide con `docs/a/b.md`; `docs/**` sí). El cargador del stack rechaza, con `glob_refusal`, un glob `empty`, `absolute`, `backslash`, con un segmento `..` o con el primer segmento como patrón (`wildcard_root`: `**`, `*`, `*.md`, `**/x`). `docs/**` y `.agentic/tasks/*.md` se aceptan.
- **Ante la duda, se corre.** No cubierto: un master de fila que no es ancestro del actual o desconocido, un diff que falla, una ganancia vacía entre shas distintos, un stack de la cabeza ilegible o no traído, un `merge_inert` ausente o vacío, una tarea que edita `stack.yaml`. Un caso, una prueba.
- **Un master por fila.** Cada fila de `merge_checks` registra el master sobre el que corrió (`master`); una fila de un documento viejo, sin la clave, cae al `master` del registro, y las filas del nodo `full_checks` no llevan ninguno (nadie las lee como `merge_checks`). Una repetición (`rerun_record`) ya no sella con el master nuevo filas que corrieron sobre el viejo.
- **Una decisión cubierta no gasta intento** y deja `auto_merge_inert_from`, los masters de fila sobre los que se apoyó el merge, junto con la intención.
- **Costo aceptado.** Un `rerun` del aterrizaje cuyas filas conservadas corrieron sobre un master que la ganancia no cubre lleva a una suite completa; antes se sellaba el master nuevo sobre filas que no lo habían visto.
- **El punto 2 del issue** (el último chequeo completo de la corrida cuenta como `merge_checks`) lo entrega ADR-0065: con el master sin moverse desde la base, el árbol integrado es el de la cabeza y la puerta de merge reutiliza los pases de `full_checks` por clave. `full_checks` no pasa a ser una segunda fuente de `merge_checks`.
- **Riesgo residual.** Un glob declarado es la promesa de que ningún chequeo lee ese camino. Una tarea que agrega una prueba que lee un camino declarado inerte lo vuelve vivo, y nada lo detecta. Por eso la lista de un producto se escribe estrecha (`.agentic/tasks/*.md`, no `docs/**` si sus pruebas leen `docs/`).
- **§7.** No se agrega ni se mueve ninguna métrica, span ni etiqueta; la única clave nueva del documento es `auto_merge_inert_from`. **§8.** Una lectura `contains` y una `gain_paths` por master de fila distinto y por llamada del verbo de merge, sólo cuando el master se movió, el producto declara `merge_inert` y ninguna negativa previa a los chequeos aplica.

## Adenda (2026-10-27): los chequeos que el plan exige se suman a los del stack (GH-371)

apostrophe #432 se mergeó con dos criterios de hecho sin cumplir ("el CI pasa en master", el cambio de `ci:`) porque su stack tenía `ci:` comentado: la puerta de merge sólo leía el CI de un producto que lo declara, y nada convertía "el CI en verde" en un hecho.

- **El plan nombra los chequeos.** `TechPlan` gana `ci_required` (los nombres de job que los criterios del issue necesitan en verde sobre la cabeza del PR, copiados de los ids del workflow) y `ci_none_reason` (una línea que explica por qué el issue no exige ninguno); vale exactamente una de las dos formas. También gana `required_paths` (opcional): caminos de los que el diff integrado debe tocar al menos uno (por ejemplo `.agentic/stack.yaml`). Un documento escrito antes lee las tres como vacías y decide exactamente como antes.
- **Una sola función decide los nombres.** `rules.ci_gate_names(declared, plan_required)` devuelve `CiGate(names, plan_only)`: los declarados por el stack primero, luego los del plan, sin duplicados. `MergeFacts.ci_required` es esa unión y `MergeFacts.ci_plan_only` los que sólo el plan nombra. Ningún otro sitio arma esa lista.
- **Los nombres del plan son necesarios, nunca suficientes.** Un CI verde, fresco y confiable que cubre sólo nombres del plan no decide `merge`: pasa a los chequeos locales (`run_checks` o `checks_failed`). Rojo, pendiente e ilegible se comportan como siempre, de modo que el CI rojo con chequeos locales verdes ya no mergea (`ci_failed`).
- **`required_paths`.** `rules.required_paths_missing(required, touched)` devuelve los caminos exigidos cuando el diff no toca ninguno; lo usa la revisión en otra subtarea. Que el diff toque `.agentic/stack.yaml` no prueba que `ci:` se haya descomentado.
- **Enmienda a ADR-0062.** El trabajo del tracker sigue sin retener un merge, pero un chequeo que el plan exige sí.
- **§7.** No se agrega ni se mueve ninguna métrica, span ni etiqueta de negativa.
- **Un chequeo rojo también en la rama base escala (paso `escalate`).** Cuando la negativa es `ci_failed` y cada chequeo requerido que falla en la cabeza también está rojo en el último reporte de CI de la rama base (`ci.red_on_base`, `MergeFacts.ci_red_on_base`), `landing_step` devuelve `escalate`: el aterrizaje no relanza, no arregla, no diagnostica, no reinicia ni corta un slice, porque ningún pase del Developer repara un rojo que el master ya tiene, y el diagnosticador gastaría un modelo para llegar a la misma pregunta. Escribe una escalación de la clase existente `questions` cuya razón dice "also red on the base branch" y da los nombres y los enlaces de ambas corridas (cabeza y base); el paso corre sin modelo (`run_kind_of`: `land_checks`), no depende del conjunto `LIVE_STEPS` (`landing_plan.ALWAYS_TAKEN`: no gasta nada y no tiene despliegue que retener) y queda en `landing`, de modo que se toma una vez por cabeza. Si sólo una parte de los nombres está roja en la base, o no se leyó la base, el camino es el de siempre (`rerun`, luego `fix`). **Riesgo residual:** rojo en ambas ramas no prueba el mismo fallo; el sistema puede escalar un caso que el Developer habría arreglado, y por eso la razón no afirma una causa externa. **§7.** El único valor nuevo de un conjunto cerrado es el paso de aterrizaje `escalate`; ninguna clase de escalación ni etiqueta de negativa se agrega.
- **Integración: el invariante "mismo paso de aterrizaje" cede ante el de "rojo también en la base".** Un documento escrito antes, cuyo stack declara `ci: [web]` y cuyo `web` está rojo en la cabeza y en la base, ahora aterriza como `escalate` y no como `rerun`, porque `with_red_on_base` lee la base para todo chequeo requerido, también los del stack. Ambas reglas no pueden valer a la vez para esa entrada; se eligió la de escalar sin modelo. Restaurar la anterior es una condición en `with_red_on_base` (omitir la lectura de la base cuando el plan no trae `ci_required`), a costa de que un rojo del stack también en master vuelva a gastar una repetición y un pase del Developer.

## Adenda (2026-10-28): un head en conflicto con CI ausente no espera la hora (GH-395)

Las PR #390 (GH-374) y #394 (GH-375) quedaron `CONFLICTING` tras mergearse #361: GitHub no corre los workflows `pull_request` sobre un head en conflicto con su base, el CI nunca reportó y el poller esperó `ci_missing` ronda tras ronda mientras `agentic land` respondía `decision_wait`. **La causa raíz no se pudo reproducir desde el disco:** los documentos de ambas tareas guardan la lista `landing` (`refusal: ci_missing`, `verdict: sync`) pero no la lectura de GitHub (`mergeable`, `baseRefOid`); sólo se sabe que `facts.conflicts` no valía `True`. El arreglo cubre las dos causas que ese dato permite (una base leída un paso atrás de `current_master`, y un `UNKNOWN` seguido de un `CONFLICTING` sobre otra base); una sonda `merge-tree` limpia con la base igual a `current_master` no queda cubierta.

- **Un valor nuevo, `ci_blocked_by_conflict`.** Cuando GitHub lee `CONFLICTING` sobre el head (`rules.github_conflicting`, la única otra lectura de `mergeable` además de `merge_conflicts_from`, que no cambia) y ningún nombre exigido tiene resultado en un reporte legible del mismo head (`rules.ci_never_coming`), `auto_merge_decision` rechaza con ese valor en la misma ronda, aun si la base leída va atrás. Un CI en rojo, pendiente con algún resultado, ilegible o de otro head decide como antes. El significado de `ci_missing` no cambia.
- **Aterrizaje.** El paso es `sync_master` una sola vez por par (head, sha del upstream) y después `diagnose`; el contador es `LandingSpent.conflict_ci_syncs_on_pair`, que sólo calcula `landing_plan.spent`. **Nunca gasta `LANDING_CONFLICT_SYNCS_MAX`** (no está en `CONFLICTING_SYNC_REFUSALS`), pero sí el techo de syncs por tarea y el de no logradas. No entra en `COMMENTED`, como `merge_conflict`: lo resuelve el sistema con `sync_master`, y si ese paso se agota el aterrizaje cae en el diagnose, que tiene su propio aviso. No se escribe un texto de evidencia propio para este valor: ninguna ruta de `_refuse` lo mostraría.
- **Costo frente a hoy.** Se ahorran la hora de espera y el diagnose previo a la primera sync (unos 2,5-3,5 USD por vuelta en GH-374). Se pierde algo: un conflicto real leído sobre una base atrasada recibe 1 sync por par, no 2 por sha.
- **§8.** Una lectura de CI más por pull request abierto y por ronda mientras dure el conflicto, como cualquier espera de CI. **§7.** Sin señal nueva; `MergeRefusal` gana un valor de su conjunto cerrado.

## Adenda (2026-11-04): un nombre exigido que ninguna corrida lleva no se espera (GH-485)

apostrophe GH-543 exigió `pytest` y `e2e`, ids de jobs de matriz cuyas corridas se llaman `pytest (areas-1, …)` y `e2e (1)`…`e2e (4)`: el CI estaba verde y el nombre nunca apareció. La puerta esperaba la hora entera y rechazaba `ci_missing`.

- **Un valor nuevo, `ci_unknown_names`.** `auto_merge_decision` lo da dentro de la rama pendiente, después de `ci_failed` (el rojo gana) y de `ci_blocked_by_conflict`, cuando `MergeFacts.ci_unreported` (calculado con `ci.unreported` en `poll.with_ci` y en el trozo de aterrizaje) no está vacío y `ci_waited_s >= 2 * CI_POLL_S`. Por debajo de ese piso, o sin ancla, espera como antes. `MergeFacts.ci_reported` lleva los nombres que sí reportaron, para el texto.
- **Aterrizaje.** `landing_step` lo mapea a un único `escalate` por (cabeza, nombres), con los nombres ordenados en la entrada `landing` (`names`); no gasta `LANDING_PASSES_MAX`, ni syncs ni diagnóstico, y nunca llega a `exhausted()` ni a un reinicio. Con otros nombres sobre la misma cabeza se publica de nuevo (`escalation_recorded(..., names=)`, `already_dispatched(..., names=)`).
- **Texto.** `ci.unreported_text`, el mismo del nivel completo (ADR-0064): defecto de planificación, la cabeza, los nombres que sí reportaron y dónde se arregla (`ci_required` del documento, o `ci:` del stack en master), con `agentic resume`.
- **§7.** `MergeRefusal` gana un valor de su conjunto cerrado. **§8.** Sin lecturas nuevas.

## Adenda (2026-11-04): la Cola exenta y los rechazos que no escriben nada (GH-500)

El 2026-11-04, entre las 15:10 y las 16:45 (-03), el PR #493 de agentic-system (GH-478) estaba en conflicto con master. Cada ronda del poller arrancaba `merge #478`, que terminaba en `refused: merge_conflict` sin escribir nada, y cinco PR limpios, aprobados y verdes esperaron unos 90 minutos con `exempt_busy`: el único hijo exento de la máquina iba siempre a `sorted(merges)[0]`, y un merge que rechaza de inmediato sigue siendo candidato y vuelve a ganar.

- **Orden justo.** `exempt_queue.rank` ordena por `(último intento o primera vez visto, merge antes que aterrizaje, raíz, issue)`: arranca quien más espera. Un merge que acaba de intentarse queda al final. Con cero registros el orden es el de antes (todos los merges, luego los aterrizajes, el issue más bajo primero). Los registros se guardan en el registro de corridas por `(producto, issue, tipo)`, nunca por el número de issue solo, y sólo un hecho los borra (tarea cerrada, sin PR, PR mergeado o abandonado).
- **Cesión entre productos.** Cada poller publica la espera de su cabeza, con TTL, como la Espera de aterrizaje, y cede mientras la de otra raíz es más antigua (empate: la raíz menor). Un candidato en `backoff`, ocupado o en una vuelta `held` no se publica. **Compromiso:** un poller muerto retiene el cupo compartido a lo sumo `EXEMPT_WAIT_TTL`, el mismo trueque que se aceptó para la Espera de aterrizaje.
- **Constantes** (definidas una vez en `domain/exempt_queue.py`): `EXEMPT_WAIT_TTL` = 15 min, `EXEMPT_REFUSAL_BACKOFF` = 30 min, `EXEMPT_STARVED_AFTER` = 20 min.
- **Backoff sólo para `ci_untrusted_no_dispatch`.** El verbo escribe `merge_refusal: {reason, head, master, at}` y `gather_merges` no devuelve el merge (`Deferred(..., "backoff")`) mientras el head y el master coincidan según `rules.same_commit` y no haya vencido `EXEMPT_REFUSAL_BACKOFF`. Esto estrecha a propósito la lista del pedido: `master_moved` lo resuelve el orden de la cola (su par nunca coincide con el de la ronda siguiente, así que `last_attempt` lo manda al final), y `merge_conflict` pasa al aterrizaje.
- **Cambio de comportamiento: `merge_conflict` en la última mirada.** Antes (GH-255) se rechazaba sin escribir nada, ronda tras ronda. Ahora escribe la fila `merge_conflict` (GH-492) y la ronda siguiente lo rechaza desde el documento y entrega al aterrizaje (`sync_master`); no escribe intención, contador ni comentario.
- **Visibilidad.** Un candidato que lleva más de `EXEMPT_STARVED_AFTER` en `exempt_busy` (hijo vivo, cesión o el hijo de esta ronda) produce una sola línea `agentic: poll: <tipo> #N starved: <min> min behind <quién>`, donde quién es `product P task T kind K` o `yielding to product P`. Las rondas de `backoff` no cuentan. `scripts/poll_waits.py` cuenta `backoff` y lista la línea como informe.
- **Supuesto sin verificar:** el intervalo del poller (el timer de systemd, fuera del repo) es de uno o dos minutos.
- **§7.** Sin métrica, atributo de span ni etiqueta nueva: sólo líneas del poller con campos cerrados y el valor cerrado `backoff` de `Deferred`. **§8.** Una lectura de archivo pequeña por raíz y por candidato y ronda; ninguna llamada nueva a GitHub.

## Adenda (2026-11-07): un id de matriz nombra todas sus expansiones (GH-535)

El 2026-11-07 las corridas despachadas de apostrophe GH-407 (cabeza `17696ed`, corrida 42387276980) y GH-399 (cabeza `9cbd333`, corrida 42387272918) terminaron `success` con todos los jobs en verde, y las dos tareas escalaron como `unreachable/jobs_missing`: sus planes exigían `pytest`, un job de matriz cuyas corridas se llaman `pytest (areas-1, …)`, y ninguna se llama `pytest`. El límite de GraphQL no fue la causa. **Esto reemplaza la lectura de GH-485 para los ids de matriz:** allí un id de matriz era el defecto del plan; ahora es un nombre válido que vale por todas sus expansiones.

- **Un solo comparador, `domain/ci.py` (`matches`, `runs_of`).** Un nombre declarado (`ci:` del stack, `ci_required` del plan, el job de `ci_covers`) coincide primero de forma exacta; las coincidencias exactas salen del conjunto de corridas y sólo después, para el nombre sin corrida exacta, se busca la expansión `<id> (<valores>)`. Nunca hay coincidencia por prefijo pelado, y una corrida pertenece a lo sumo a un nombre.
- **Veredicto por nombre:** rojo gana a pendiente y pendiente a verde; si cualquier corrida del nombre está saltada, el nombre queda saltado (como un job simple saltado). Un nombre que sólo coincidió por expansión nunca está en verde mientras `report.runs_completed` no sea `True`, porque una matriz dinámica puede seguir creando jobs.
- **Atribución por nombre declarado.** Lo que identifica un chequeo (la ubicación del hallazgo de CI, las filas de `full_checks` y su `failed_step`, `landing.checks`, `ci_red_on_base`) usa el nombre declarado, tomado de `CiVerdict.red` / `red_names` y `FullTierVerdict.red`; el nombre expandido sólo aparece en textos, evidencia y enlaces. Para un nombre que coincide exacto, los dos vocabularios son el mismo texto y no hay migración.
- **El plan.** `ci_workflow.check_run_names` acepta el id de un job de matriz; sigue rechazando el id de un job con otro `name:` literal y el nombre que ningún job lleva. `ci_unknown_names` queda sólo para un nombre que no es ni una corrida ni una matriz.
- **Riesgo conocido.** Una matriz con un `if:` por expansión se juzgaría saltada; hoy ningún producto la tiene (en apostrophe, `pytest` y el job de shards de e2e sólo tienen `if:` a nivel de job) y cambiar la regla es otra decisión.
- **§7.** No cambia ningún conjunto cerrado de valores, señal ni etiqueta. **§8.** Sin lecturas nuevas: se cruzan las mismas corridas de un reporte con los nombres declarados.

## Adenda (2026-11-08): la expansión truncada por GitHub también es del id (GH-556)

GitHub trunca los nombres largos de job y el paréntesis de cierre se va con el corte: los shards de `pytest` de apostrophe llegan como `pytest (always, tests/architecture … tests/op...` y `pytest (areas-1, tests/customers ... tests...`. `matches` sólo aceptaba `<id> (<valores>)` cerrado, así que `runs_of` no le daba corridas a `pytest`, `unreported` lo nombraba, el nodo de CI escaló «defecto de planificación» (apostrophe GH-601) y la puerta de merge rechazó con `ci_unknown_names` (apostrophe GH-399, PR #615). Los tests de GH-535 y GH-548/GH-555 usaban nombres cortos y nunca ejercieron un nombre truncado.

- **La regla, en el mismo comparador (`ci._is_expansion`).** Además de la forma cerrada, que no cambia, una corrida es expansión truncada de `<id>` cuando su nombre empieza por `<id> (`, lo que sigue no está vacío, termina en `...` o en `…` y no contiene `)`. Nunca prefijo pelado (`e2e` no es `e2e-shard (1...`), nunca plegado de mayúsculas, y la corrida exacta sigue teniendo precedencia. Un nombre resuelto sólo por expansión, truncada o no, sigue sin estar nunca en verde mientras `report.runs_completed` no sea `True`.
- **Límite rechazado.** Una lista de valores truncada que contiene un `)` (`pytest (a (b), c...`) no se acepta: distinguirla de una forma cerrada con texto detrás exigiría adivinar dónde cortó GitHub. Está escrito en los docstrings de `matches` y `runs_of`.
- **Riesgo aceptado.** Un job sin truncar cuyo nombre literal sea como `pytest (loading...` se tomaría como expansión de `pytest`; hoy no existe ninguno.
- **Alcance.** Todos los consumidores pasan por `runs_of`/`_claims` y heredan el arreglo; `domain/ci_workflow.py` lee nombres sin truncar en tiempo de plan y no cambia, y `superseded_or_cancelled` tampoco (dos shards que se truncan al mismo texto no se prueban aquí).
- **§7.** Sin señal, etiqueta ni conjunto cerrado nuevo. **§8.** Misma lectura lineal en las corridas del reporte; el input no alcanza nada nuevo.

## Adenda (2026-11-07): la ruta exigida por el plan se puede revisar tras una decisión del humano (GH-538)

apostrophe GH-538 exigió cuatro archivos bajo `.agentic/tasks/GH-491-evidence/`, que el presubmit rechaza. El humano decidió commitear la evidencia en `scripts/design/evidence/GH-491/`, pero la decisión no llegó a `required_paths`: el chequeo de integración siguió leyendo la lista original y rechazó cada diff durante 53 USD.

- **El plan no exige lo que el sistema no versiona.** `schemas.TechPlan` rechaza una entrada de `required_paths` que `rules.forbidden_paths` rechaza, y esa función se apoya sólo en `rules.unstageable`: no hay una segunda lista de prefijos.
- **Revisión.** Tras una decisión del humano, la revisión de la unidad revisada (`rules.reviewed_unit_name`) puede mover o quitar rutas con `revised_required_paths`, `revision_decision` y `revision_reason`. `rules.path_revision` la acepta sólo si cita la última `### Decision N` de `Human`, ninguna revisión anterior la cita, `revision_reason` la transcribe en una línea, la lista no es igual a la vigente ni más larga que la del plan, y ninguna ruta es una que `forbidden_paths` rechaza. Un rechazo deja una línea del sistema en la sección de la revisión con una razón cerrada (`not_reviewed_unit`, `nothing_to_revise`, `no_decision`, `not_latest`, `decision_used`, `unchanged`, `adds_paths`, `forbidden_path`) y la lista vigente no se mueve. Sólo la salida de la revisión que decide llega a `path_revision`; una revisión sombra nunca escribe `required_paths_revisions` (ADR-0088).
- **Registro.** `required_paths_revisions` es una lista que sólo crece; cada registro guarda `revises` (la lista del plan en ese momento), `paths`, `decision`, `reason` y `at`. La lista vigente es `rules.required_paths_in_force`: la de la última revisión cuyo `revises` es igual a la del plan, exacta y en orden; si no hay, la del plan. Un registro anterior a un nuevo plan deja de coincidir solo.
- **Lo que no cambia.** El texto del plan, `required_paths` y el cuerpo del pull request conservan la lista original. La fila del sistema conserva su texto («the integrated diff touches none of the plan's required paths»); el aviso de una decisión sin usar (`rules.revision_hint`) va en su `evidence`.
- **§7.** Sin métrica, atributo de span ni etiqueta nueva. **§8.** Todo es lineal en las entradas y corre una vez por revisión.

## Adenda (2026-11-15): el poller llena los cupos libres y lanza primero lo que más desbloquea (GH-836)

Caso: la espera previa a la primera corrida es el 63 % de las horas de ciclo en agentic-system y el 85 % en apostrophe. Parte de esa espera la agregan las reglas de lanzamiento: una ronda lanzaba un solo listo, la Espera de aterrizaje de un producto detenía los lanzamientos del otro (5,7 h + 2,8 h de cola en agentic-system y 32,7 h + 12,0 h en apostrophe por esos dos frenos) y el orden era el número de issue. Esta adenda enmienda la de GH-362 (la Espera de aterrizaje ya no retiene lanzamientos) y no cambia `counts_against_cap` ni `LAND_HEADROOM`.

- **Varios lanzamientos por ronda.** `rules.poll_plan` lanza tantos listos como cupos libres queden después de cierres, retomas, reanudaciones y el aterrizaje. El ritmo de gasto (`paced_launch_fits`) se evalúa por cada lanzamiento y cuenta como vivos los que la misma ronda ya decidió; el primero que no cabe corta la lista.
- **Los productos no se retienen entre sí.** `others_landing` ya no retiene lanzamientos y sigue reteniendo reanudaciones y retomas como hasta ahora; `rules.holds_launches` es verdadero solo para `Deferred` de tipo `land`. El aterrizaje con modelo sigue entrando por `LAND_HEADROOM` aunque los cupos estén llenos.
- **Un resume propio que espera su calendario** (`some_resume_still_waiting`) sigue reteniendo los lanzamientos del mismo producto, como hoy. Ya es de un solo producto; redefinirlo es de #839.
- **Guardas compartidas que se conservan, y por qué.**
  - El tope de concurrencia de la máquina: las corridas de ambos productos comparten CPU, memoria y cuenta.
  - `LAND_HEADROOM`: el único cupo por encima del tope, de la máquina.
  - El ritmo de gasto, sobre el gasto de toda la máquina: la cuenta de modelo es una sola.
  - El piso de espacio: los discos son de la máquina.
  - La Cola exenta y el cupo de chequeo: la única Corrida exenta es de la máquina.
  - `account_paused` es del propio producto: lee solo la pausa del producto que decide, así que la pausa de uno no frena al otro.
- **Orden de lanzamiento (`domain/launch_order.py`, función pura).** Cuenta los dependientes transitivos de cada issue entre los issues abiertos sin documento, con protección ante ciclos y sin leer nada. Las aristas de los candidatos de la cola salen de `blockers_of`, el predicado de bloqueo que `gather_launches` ya usa (dependencia nativa y, de respaldo, el cuerpo); las del resto de los abiertos salen de sus líneas `Blocked by:`, con una sola lectura `open_issue_refs()` por ronda. Si esa lectura viene cortada o falla, el conteo usa solo `blockers_of` y el diario lo dice en una línea; nunca se completa con otra lectura. Se lanza primero el de más dependientes y, a igualdad, el número de issue menor. Los relanzamientos (`reruns`) no son un caso especial: compiten con esa misma clave. Una dependencia solo nativa de un issue que no está en la cola pesa 0, porque no hay una lectura barata de la dependencia nativa de todos los abiertos y la lectura extra costaría una consulta por issue; el cuerpo, que sí se lee, es el respaldo.
- **Razones cerradas del diario.** Todo candidato no bloqueado que `poll_plan` no lanza termina en exactamente un `Deferred("launch", n, razón)`, con la primera razón que aplique en esta precedencia: `space_held`, `schedule`, `resume_waiting`, `pacing`, `no_slot`. Los bloqueados siguen en la línea `queue-blocked`. Ninguna razón de tipo `launch` abre la Espera de aterrizaje.
- **Brazo del experimento.** Se asigna después de `poll_plan`, solo a las acciones `launch` y en el orden en que salen; un relanzamiento conserva el brazo de su registro, lo cual no es asignar.
- **§7.** Solo se agregan líneas al diario del poller; no se agrega, quita ni mueve ninguna señal de medición. **§8.** Una llamada `gh issue list` más por ronda y trabajo O(issues abiertos + aristas) en memoria; el lock de la máquina se retiene, como mucho, `lanzamientos × REGISTER_WAIT_S`, el mismo techo que ya existe para las reanudaciones. Ninguna entrada nueva alcanza algo que antes no alcanzaba.

## Adenda (2026-11-28): un cupo exento por producto, no uno por máquina (GH-1226)

Corrige la adenda de GH-500 (Cola exenta); no la reescribe. El 2026-11-28, hacia las 16:00 (-03), el poller de apostrophe decía `merge #1070 waits: exempt_busy` y `merge #1070 starved: 514 min behind product agentic-system task GH-1217 kind merge`: apostrophe no mergeaba nada desde las 12:03 mientras agentic-system mergeaba #996, #1209 y #1215, y había 38 PR entregados esperando.

- **Causa.** Publicar la espera estaba condicionado al estado ocupado de toda la máquina (`exempt_queue.startable(busy=...)`, con `len(running) - live` sobre el registro de todos los productos). Mientras un producto tenía un hijo exento vivo, el otro no publicaba su `ExemptWait`, así que `behind` nunca veía su `since`: el hijo terminaba y el poller del primero volvía a tomar el cupo. La línea `starved` informaba, pero nada cambiaba.
- **Decisión.** Un cupo por producto, con `EXEMPT_SLOTS_MAX` = 2 hijos exentos vivos como máximo en la máquina (constante única en `domain/exempt_queue.py`). `exempt_queue.live_exempt` cuenta en un solo lugar los hijos propios, los de la máquina y los de otros productos (`holders`, ordenados por producto y tarea). `startable` pierde `busy`: un producto publica la espera de su cabeza aunque otro tenga un hijo vivo. `behind(own, others, free)` cede si no queda cupo libre en la máquina o si las esperas ajenas que ordenan antes que la propia llenan los libres; el orden sigue siendo `(since, root_key)`.
- **Por qué ya no hace falta el cupo único.** Los núcleos de la máquina los protege el Cupo de chequeo (ADR-0070): `merge.py:1212`, `landing_slice.py:146` y `landing_adr.py:400` piden `CheckPriority.LAND`. Además, los dos productos declaran `ci:`, así que la puerta de merge no corre la suite local.
- **Carrera.** El plan, la publicación y `execute` con `await_registration` corren dentro de `registry.exclusive()`, así que el tope se hace cumplir ahí. El único exceso posible es el de un hijo que se registra después de `register_timeout_s`.
- **Quién retiene.** Con el tope lleno, el que se nombra es uno de los hijos vivos elegido por una clave estable (`product`, `task_id`), no por antigüedad: la línea `starved` es un informe, no una medición. El orden de nombrado es: el hijo exento propio, la espera ajena que ordena antes (`yielding to product P`), el primero de `holders`.
- **Con los dos productos de hoy, el tope y la cesión entre productos no se activan nunca:** dos productos con un hijo cada uno dejan `free` en 0 sólo para un tercero. Su única evidencia es una prueba con tres productos.
- **Compromiso:** un poller muerto sigue contando su espera hasta `EXEMPT_WAIT_TTL`.
- **§7.** Sin señal, valor de `Deferred`, atributo de span ni etiqueta nueva; las líneas del poller conservan su forma (`scripts/poll_waits.py` no cambia). **§8.** Sin lecturas nuevas: sólo se publica la misma escritura pequeña en rondas en que antes no se podía.

## Adenda (2026-11-29): confianza del aterrizaje para productos con `merge_disjoint` (GH-1241)

Caso: cada vez que el master se mueve, el merge vuelve a correr los chequeos del producto y, si el producto declara `ci:`, una corrida fresca de `merge_ci` (ADR-0080, adenda GH-463), aunque lo que el master ganó no toque nada de lo que el pull request cambió. Con varias tareas aprobadas en vuelo, cada master nuevo repite la suite sobre cambios que ya la pasaron. Esta adenda es la parte 2 de 6 de GH-1228: solo escribe las decisiones; el código lo construyen las otras partes.

Decisión:

- **Qué deja de valer.** Solo para un producto cuyo stack declara `merge_disjoint: true` dejan de valer dos cosas: (a) la viñeta «La negativa del solapamiento se mantiene» de la adenda GH-353, que esta adenda nombra y reemplaza para ese producto, y (b) la corrida fresca de `merge_ci` de ADR-0080 (adenda GH-463). Todo otro producto decide, byte a byte, como hoy.
- **La clave.** `merge_disjoint` se lee solo con `Stack.merge_disjoint(revision)`, en la cabeza del PR y en la punta del upstream traída. Se leen las dos porque el poller decide la lectura de salud por producto sin ningún PR de por medio, y porque un PR que enciende la clave en su propia cabeza no confía en sí mismo: el upstream da `not_declared`, que significa `full`. `merge_inert`, en cambio, se lee solo de la cabeza.
- **Riesgo semántico.** Caminos disjuntos pueden chocar semánticamente. Ese riesgo no cambia y se acepta a cambio de una red de seguridad posterior al merge, como hace Google TAP (post-submit).
- **La regla `merge_trust.delta_verdict`.** Devuelve un veredicto `trust`, `affected` o `full` con una causa cerrada. Solo ella decide: ningún adaptador, poller ni verbo lo recalcula. Toda entrada ilegible, vacía o dudosa (caminos, master verde que no es ancestro del actual, stack no traído) da `full`. Los caminos que anulan la confianza vienen solo de `master_gain.never_inert`, de `affected_fallback` del stack y de `docs.paths`; ninguna parte define una segunda lista. Un PR con registro `stack_parent`, legible o no, da `full` con causa `stacked` antes de leer la ganancia. La ganancia es `git diff <master verde>..<master actual>`, leída con el `Workspace.gain_paths` existente.
- **Orden.** Primero `masters_covered` (ganancia inerte, adenda GH-353). La regla de confianza corre solo si eso no cubrió y solo donde el master del pase registrado, o del par de `merge_ci`, difiere del actual; por eso los miembros de los carriles rápidos no cambian. La confianza es una segunda ruta al mismo hecho `masters_covered=True`, con otra causa.
- **`affected`.** Mientras los productos tengan un solo job de CI, los consumidores leen `affected` como `full`. `forward_base` no se reutiliza: su G mide el checkout del Developer, no un pase de aterrizaje.
- **D-2ed419a0 se sigue cumpliendo.** El CI de GitHub decidió la suite sobre la cabeza (`full_checks`) y sobre el master verde tomado como referencia, y el CI de push del master juzga lo que el merge agrega. Cambia cuándo decide el CI, no quién. No hace falta un hallazgo externo.
- **Red de seguridad.** Hay un archivo de salud del master por producto, escrito solo por el poller a partir del CI de push del master. `HEALTH_MAX_AGE_S = 900`; `trust_open` es verdadero solo con una lectura verde y fresca. `TRUST_UNVERIFIED_MAX = 3`. Los culpables y la cuenta de confianzas sin verificar salen de la misma función pura `merge_trust.ledger` sobre el historial de primer padre; nada lleva su propio contador. Un historial ilegible, o un `last_green` que no es ancestro, da un ledger desconocido y `trust_open` falso. Mientras el master está rojo, el poller imprime `agentic: poll: trust held: master red at <sha>, last green <sha>`.
- **Issue de master rojo.** Lleva las etiquetas `agentic` y `needs-triage`. Hay como mucho uno abierto por producto (marca `<!-- agentic-master-red: <product> <red_sha> -->`), uno por cada `red_sha` en toda la historia, y ninguno cuando el bloque de flakes del CI (ADR-0085) cubre todos los tests rojos. El cuerpo lo arma un solo constructor, `merge_trust.fix_issue_body`, solo con shas de 40 hex validadas, enteros (números de issue y de PR salidos de los documentos de tarea) y frases fijas; nunca asuntos de commits ni otro texto de terceros. Hecho: el poller no lee `needs-triage`. Solo `agentic` mete un issue en la Bandeja y solo `agentic-hold` retiene un lanzamiento, así que una corrida arranca con el `red_sha`. Es una excepción explícita a la convención de GH-690 (issues abiertos por el sistema sin `agentic`), acotada por los tres límites anteriores; el dueño la detiene quitando `agentic` o poniendo `agentic-hold`. Riesgo residual: un rojo externo o un flake no cubierto arranca una corrida con solo el `red_sha`.
- **Registro `merge_trust`.** Un registro por merge de un producto que declara la clave, armado por un solo constructor. El `mode` efectivo es lo que el merge realmente omitió: un merge que corrió todo nunca se registra como `trust` ni `affected`. Va separado del `verdict` y la `cause` de la regla, y el registro lleva además el master verde, el master actual, la cabeza y `at`. La línea `CI relied on: …` del comentario de merge se arma solo desde ese registro, con la misma regla de shas, enteros y frases fijas.
- **§7.** Salidas nuevas: el archivo de salud, la línea `trust held` del poller, el issue de master rojo, el registro `merge_trust` y la línea `CI relied on:` del comentario. No se agrega ni se mueve ninguna métrica, span ni etiqueta; los valores cerrados de `cause` son datos del documento, no etiquetas.
- **§8.** Qué se permite ahora y a quién: un merge puede omitir los chequeos del producto, y `merge_ci` si el producto declara `ci:`, solo cuando el producto optó, `delta_verdict` dice `trust`, la salud del master es verde y más joven que 900 s, y hay menos de 3 merges de confianza sin verificar. Costo: por ronda y por producto que declara la clave, una lectura del CI de push del master y una lectura acotada del primer padre, más una lectura `gain_paths` por par en el verbo de merge, solo cuando el master se movió. Es lineal en los productos que declaran la clave, no en la cola; la antigüedad queda acotada por los 900 s.

## Adenda (2026-12-24): un 5xx de GitHub al mergear es `gh_transient` (GH-1517)

Un error de servidor de GitHub se clasificaba como `gh_rejected`, igual que una protección de
rama. Corrige la viñeta «Conjunto cerrado», incluida la frase «No se lee stderr para elegir
la clase».

- **Conjunto cerrado.** `MergeFailure` = `no_merge_method`, `gh_unavailable`,
  `gh_unreadable`, `gh_rejected`, `gh_transient`.
- **Cómo se elige.** Por el estado HTTP y nada más del texto, leído solo con `http_status`:
  500 o más, en `gh pr merge` o en el `repo view` previo, es `gh_transient`. Un timeout, el
  límite de tasa y un GitHub inalcanzable no cambian de clase, aunque su salida traiga un
  estado. Un error de `pr merge` sin estado HTTP sigue siendo `gh_rejected`. La llamada de
  merge no se reintenta. El umbral no es el conjunto que se reintenta: un 501 es
  `gh_transient` y no se reintenta (ADR-0050, [adenda GH-1517](0050-toda-llamada-a-gh-tiene-un-limite-de-tiempo.md#adenda-gh-1517)).
- **Cuenta.** No es terminal ni se saltea el contador: suma en `merge_failures.count`.
- **Efecto en un pull request `OPEN`.** Un 5xx de `repo view` antes era `gh_unreadable` y
  conservaba el registro `merge_trust`; ahora lo borra, que es correcto porque el merge nunca
  se mandó. Un 5xx de `pr merge` escribe lo mismo que escribía `gh_rejected`.
- **Riesgo conocido.** Un 504 que sí mergeó, con el pull request todavía leído como `OPEN`,
  borra el registro `merge_trust`, hasta que una parte posterior de GH-1490 lo trate.

No se agrega ni se mueve ninguna métrica, etiqueta, span ni prompt.

## Adenda (2026-12-25): un 5xx no gasta el presupuesto de merge, espera y reintenta (GH-1518)

Corrige las viñetas «Cuenta» y «Efecto en un pull request `OPEN`» de la adenda GH-1517.

- **Dos contadores.** El registro `merge_failures` (`domain/rules.py:merge_failure_record`, el
  único que lo escribe) suma en `count` las clases contadas y en la clave opcional `transient`
  las de `UNCOUNTED_MERGE_FAILURES` (`gh_transient`), con la fecha en la opcional `transient_at`.
  `merge_failure_facts` es el único lector. Un registro viejo se lee sin transitorios ni espera,
  y un `gh_transient` ya sumado en `count` sigue contado para ese head.
- **Espera.** `transient_merge_delay` da 120, 240, 480, 960 y 1800 s (tope). Nadie duerme:
  mientras `merge_delay_left` no es `None`, `auto_merge_decision` contesta `wait`, el poller no
  lee el CI (`application/poll.py:assess_merge`, `merge_retry_line`) y el verbo devuelve
  `stopped`/`transient_wait`. Un head nuevo pone `transient` en cero y conserva la espera.
  Antes de leer el pull request, la tanda de CI de la ronda (`gather_merges`) lo deja afuera
  según `recorded_delay_left`, la misma espera leída para el head del registro: si el head se
  movió, a lo sumo ese CI se lee solo en vez de en tanda.
- **Cota.** A los `MERGE_TRANSIENT_MAX` (6) transitorios del mismo head la decisión es
  `merge_failed`, con un solo comentario y sin séptima llamada.
- **Efecto en un pull request `OPEN`.** Si el merge no se mandó (`merge_sent=False`, el
  `repo view`), `application/merge.py:_after_failure` no vuelve a leer el PR: borra
  `auto_merge_head` y repone el `merge_trust` anterior. Si se mandó, borra solo
  `auto_merge_head` y el registro `merge_trust` queda, como tras `gh_unreadable`. Un PR `MERGED`
  cierra la tarea; una lectura que falla deja la intención.
- **Lo que sí cuenta.** Los chequeos o el CI que se repiten porque el master se movió durante la
  caída siguen contando para sus propios topes (`MergeFacts.attempts`).
- **Límites conocidos.** `_withdraw` todavía puede borrar un registro de confianza anterior tras
  otras clases; la cota gastada usa el camino de aterrizaje de `merge_failed` hasta la parte 3
  de GH-1490; los merges de rebanadas (`application/landing_slice.py`) y del playbook
  (`application/playbook_land.py`) no esperan entre llamadas.
