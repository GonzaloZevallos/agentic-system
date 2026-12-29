---
status: accepted
date: 2026-10-05
---

Enmendado por ADR-0056.

# Los roles aprenden de sus devoluciones: un Reflector propone, un curador de código aplica, una persona fusiona

Dentro de una tarea el ciclo funciona: `## Tech Lead: findings` lleva lo que las
revisiones dejaron abierto y un Developer devuelto retoma su propia conversación. Entre
tareas no pasa nada: lo que un rol hizo mal en una no llega a la siguiente, salvo que la
sesión orquestadora note el patrón y abra un issue (#174 y #175 fueron así). El README
ya diseñaba la mejora del proceso de PjM (ventana de 10 tareas cerradas, revertir si la
métrica empeoró, resumen cada 10), pero ningún prompt ni código la implementaba. Este
ADR decide el mecanismo entero; sale del pedido de GH-182.

El patrón es el de ACE (Agentic Context Engineering, Zhang et al., 2025): un reflector
lee una trayectoria terminada y extrae lecciones; un curador las funde en un playbook
por rol como **deltas incrementales** (agregar, fusionar, retirar, con contadores),
nunca como reescritura, porque reescribir colapsa el contexto y lo sesga hacia la
brevedad. Se recorta a lo que este sistema ya registra: las devoluciones traen una
categoría cerrada (ADR-0016), una ubicación y evidencia.

## Un rol nuevo, el Reflector, y no PjM ni dos roles

El humano autorizó agregar, cambiar o quitar roles para este issue. Se decidió por los
méritos, y los costos de cada opción son:

| Opción | Costo | Por qué pierde o gana |
|---|---|---|
| **Un rol nuevo, Reflector (slug `reflector`, actor, 18 roles)** | Un rol más en la lista y un prompt | **Gana.** Corre fuera de toda tarea, una vez por tarea cerrada, y solo carga las devoluciones y las revisiones que las originaron |
| Dentro de PjM | Cada tarea paga en el contexto de PjM las revisiones que PjM no necesita para enrutar | PjM es el router: su costo se paga en todas las tareas, y cargarle las revisiones lo cobraría siempre. Además PjM no puede ser juez de su propia mejora |
| Dos roles, reflector y curador | El doble de costo por tarea, y las reglas de fusión pasan a ser algo que un modelo puede olvidar | El segundo paso es contabilidad pura: deduplicar, sumar un contador, respetar un tope. El código lo hace mejor, con pruebas |
| Un rol en dos pasos | Igual que dos roles | El segundo paso sigue siendo contabilidad |

## El curador es código

`playbook.apply` (en `core/process/domain/playbook.py`) solo agrega, fusiona, suma una
cita a o retira **un** ítem por delta, contra el playbook que dejó el delta anterior. No
cuesta turnos, sus reglas tienen pruebas unitarias y ningún camino de código toma texto de
un modelo y escribe un playbook entero. Le corresponde decidir qué deltas se aplican; el
Reflector solo propone.

- Un `add` se rechaza salvo que cite una tarea cerrada cuyo `return_history` tenga esa
  categoría, del conjunto cerrado `FindingCategory`, con ese `slug` como responsable
  (`playbook.accountable`). Una tabla única, `(tipo de tarea, categoría, ¿integración?) →
  slug`, alimenta tanto `accountable` como `PLAYBOOK_ROLES`, y todo slug de ella es un rol
  de `roles.ROLES`.
- Una lección es una línea de a lo sumo 240 caracteres, sin salto de línea, backtick,
  `{{` ni `http(s)://`; `apply` rechaza otra cosa. Un playbook tiene a lo sumo 12 ítems:
  pasado el tope hay que fusionar o retirar antes de agregar.
- Un `add` cuyo texto normalizado coincide con uno rechazado, con el mismo slug y
  categoría, se rechaza.

## El playbook vive solo en el overlay del producto

`Prompts.playbook(role)` lee `.agentic/playbooks/<slug>.yaml` del overlay del producto
(ADR-0005). El default del sistema está vacío: una lección pertenece al producto donde
ocurrió el error, y lo aprendido sobre los prompts de este sistema y sobre el código de
un producto son cosas distintas. `load_prompt` agrega una sección `### Playbook` **después**
de rellenar los placeholders, así que no se agrega ningún placeholder y
`preflight.PLACEHOLDERS` queda igual.

## La regla del hash y qué frase de ADR-0019 reemplaza

Este ADR reemplaza, por su nombre, la frase de ADR-0019 «el hash se calcula sobre el texto
crudo». Ahora `Prompt.hash` es `prompt_hash(raw)` con el playbook vacío y
`prompt_hash(raw + "\n" + sección)` con uno no vacío: un cambio de playbook es un cambio de
prompt para comparar. Con el playbook vacío o ausente el texto y el hash son byte a byte los
de hoy. No edita ADR-0005 ni ADR-0019. Reemplaza, además, el diseño de «Mejora del
proceso» de PjM del README, para el mecanismo de lecciones; lo demás de esa sección sigue.

Cada tarea registra `playbooks[slug]`, el hash de la sección con la que corrió el rol por
primera vez, que nunca se pisa; un hash distinto más tarde va a `playbooks_changed[slug]`.
`prompts` sigue siendo «gana el último». El único atributo de span nuevo es
`agentic.role.playbook_hash`. El prompt `reflector.md` corre fuera de las tareas, así que
nunca entra en el `prompts_fingerprint` de una; desde la primera lección fusionada, el
fingerprint de ese rol en ese producto se mueve, a propósito.

## La ventana

La comparación corta segmentos de tareas cerradas que comparten un hash de sección por
rol; la ventana es de 10 tareas por lado y solo cuenta el brazo `default`. Excluye las
tareas con `playbooks_changed` para ese slug y es **no concluyente** con menos de 10 por
lado o si cruza más de una `system_baseline`. Una categoría estrictamente peor propone
retirar el ítem más nuevo que introdujo; 3 devoluciones de una misma categoría para un
mismo rol dentro de la ventana, pese a que hay un ítem, se vuelve una propuesta de chequeo
mecánico en el resumen. Esto es la ventana de 10 y 10 del README, no una corrida del set de
cinco por delta, que sería demasiado cara.

## El camino de escritura y el marcador

`agentic reflect` es un verbo propio; el poller lo llama tras los cierres, solo cuando el
producto tiene tareas elegibles. Toda escritura va a un worktree sobre `agentic/playbook`
y a **un** pull request candidato abierto por producto, nunca con la etiqueta `agentic`.
El cuerpo lleva un bloque bajo el marcador `<!-- agentic:playbook -->`, que es el registro
durable de lo ya reflejado y lo rechazado (el mismo patrón de marcador de ADR-0034).

- Un PR cerrado sin fusionar deja sus tareas como reflejadas y sus `add` como rechazados.
- Un PR fusionado rechaza un `add` solo si falta en el archivo del playbook **en el commit
  de fusión de ese PR**, nunca en `HEAD`.
- Los rechazos persisten en `.agentic/playbooks/rejected.yaml`, los registros en
  `reflected.yaml` y cada 10 tareas cerradas un resumen va a `summaries/<n>.md`, cuyo texto
  es también el cuerpo del PR. Va ahí porque las propuestas de retiro son deltas del mismo
  PR: la persona revisa números y cambios en un solo lugar, y el archivo sobrevive al PR.
- Nada escribe en un documento de tarea cerrado, un checkpoint de tarea, un issue ni la
  rama por defecto del producto. Un fallo del Reflector, del curador o del verbo nunca
  cambia, falla, escala ni reabre una tarea.

`reflect_task` (`application/reflect.py`) arma el input **en código** desde el
`return_history` y las secciones de revisión de las que salieron esas devoluciones: ningún
prompt le pregunta al modelo qué hallazgos se bajaron. Descarta lo no atribuible; sin
devoluciones atribuibles no llama al modelo. Corre en el modelo del actor con
`reflect_max_budget_usd` (1 USD por intento) y devuelve el resultado, sin escribir nada.

## Seguridad (§8)

Lo que el sistema puede hacer ahora: crear y actualizar una rama, `agentic/playbook`, en el
producto, y abrir o actualizar un PR sobre ella con las credenciales de `gh`. El texto de
una lección es texto de modelo derivado de revisiones, que pueden citar issues y diffs.
Llega al prompt de un rol solo por un PR fusionado por una persona; `apply` rechaza
saltos de línea, backticks, `{{`, `http(s)://` y todo lo que pase de 240 caracteres, y el
cuerpo del PR dice que cada lección debe leerse antes de fusionar.

## Costo

A lo sumo `reflect_max_tasks_per_run` (5) tareas × 2 intentos × 1 USD = 10 USD por
invocación. La cota diaria es esa por la cantidad de ciclos del poller que encontraron
tareas elegibles. La primera corrida de un producto sin ledger llega hasta `first_pass_floor`, no hasta
`now` (adenda de ADR-0056); el relleno más profundo sigue siendo explícito con `--since`. `reflect` no emite métricas (la precedente es ADR-0034): su costo
queda en `reflected.yaml` y en el bloque del PR.

## Riesgos conocidos

- **La ventana se seca.** Las tareas excluidas (hash cambiado, línea de base cruzada, otro
  brazo) la adelgazan, y muchas comparaciones quedarán sin concluir. El resumen dice cuántas.
- **«Un caso particular del producto» es juicio del modelo.** Solo lo controla la revisión
  del PR.
- **Editar a mano el cuerpo del PR puede borrar el marcador**; las tareas de ese PR se
  reflejan de nuevo.
- **El informe de aceptación es un acto humano tras fusionar**: con unas 10 tareas con el
  playbook vivo, comparadas con las 10 anteriores, como comentario del issue.
- **El mapeo de la n-ésima devolución a la n-ésima entrega de la revisión** es una
  aproximación: una devolución que agotó el límite del par escala sin registrarse en
  `return_history`, y desfasa en una las siguientes. El Reflector lee entonces la revisión
  vecina, no una inventada.

## Qué no cambia

Ninguna familia de métricas nueva, ninguna `FindingCategory`, ningún valor de
`EscalationClass`, ningún cambio a `ROLE_RETRIES` ni a los topes. Fuera de alcance:
fine-tuning, cambiar categorías o severidades, y aplicar solos los cambios mayores (orden
de etapas, roles), que siguen siendo propuestas para el humano.

## Adenda (GH-1650): un ítem inválido ya no cuesta el playbook entero

- **Dos lectores, una regla.** `playbook.parse` sigue estricto y `playbook.read` saltea el
  ítem inválido y lo lista en `Reading.invalid`; los dos validan con `playbook.parse_item` y
  el mismo paso de ids duplicados. Una falla del archivo entero levanta en los dos. El
  prompt usa `read` (`FilesystemPrompts.playbook`) y nombra por stderr cada entrada salteada
  con `playbook.report_line`: archivo, id o posición y un código de `playbook.Reason`.
- **La reflexión lee tolerante y reescribe.** `reflect_run.load_playbooks` y las lecturas de
  los commits de fusión usan `playbook.read`, `playbook_candidates.read_candidates` y
  `read_archived`. Reescribir tras esa lectura es seguro porque toda escritura lleva las
  entradas inválidas, iguales como datos. Lo salteado no cuenta como ausente: su id y su
  lección quedan reservados (`playbook.reserved_for`; un candidato inválido no reserva nada)
  y una lección presente pero inválida en el commit de fusión no se anota como rechazada. La
  secuencia está en `docs/architecture/flujos/reflexion.md`.
- **Qué sigue estricto.** El aterrizaje (`playbook_land.content_verdict`) responde
  `invalid`. `reflected.yaml` y `rejected.yaml` son la memoria de lo pagado y lo rechazado y
  no admiten lectura parcial.
- **El poller lanza también cuando no puede leer.** Si `reflect_run.pending` levanta un
  error de los que `poll.reflect_lines` ya atrapaba, lanza el mismo `reflect --all` y nombra
  la clase del error. Enmienda la frase de arriba «el poller lo llama tras los cierres, solo
  cuando el producto tiene tareas elegibles», la cota diaria de «Costo» (pasa a contar los
  ciclos que lanzaron un hijo) y la de ADR-0056 «lanza `reflect` cuando `pending` no está
  vacío».
- **Límites conocidos, sin backoff.** Un ítem malo en un commit de fusión viejo ya no lanza
  en cada ronda un hijo que falla; una falla del archivo entero en ese commit sí, con su log
  y sus lecturas de `gh`. Por el código de `reflect_run.gather` y `_todo` (no se corrió), ese
  hijo falla antes de llamar al modelo. Una entrada salteada puede pasar inadvertida: solo la
  nombra una línea en stderr. Una falla del archivo entero, incluida la del playbook o el
  `candidates.yaml` de un commit de fusión viejo, detiene toda reflexión hasta que una
  persona actúa. La segunda entrada de un id duplicado pasa a ser válida cuando la primera
  sale. Una falla transitoria de `gh` en `pending` también lanza un hijo. Una fecha
  imposible sin comillas (`2026-13-01`) hace levantar a `yaml.safe_load`, así que falla el
  archivo entero.

## Adenda (GH-1659): las reglas del estado de la rama `agentic/playbook`

La rama nunca se pone al día con default después de que su PR se fusiona. Esta parte agrega
las reglas y la parte 2 las conecta. Viven en
`agentic/core/process/domain/playbook_branch.py`, sin I/O.

- **Tablas de decisión puras**, para que el orden de las filas viva en un solo lugar.
- **Hechos de tres valores** (`Containment` de `domain/ci.py`): una lectura fallida nunca
  pasa por un «no» y no reemplaza la rama; da `Stop` con su motivo.
- **`needs_head`**: «no leído» no es «ilegible» (`HeadUnreadable`); el head del PR se lee
  solo cuando una fila lo necesita, sin meter un callable en el dominio.
- **Default conocido**: solo con `ref != "HEAD"`, sha y `fetch_failed` falso sobre la
  respuesta de `Workspace.upstream()` (`application/ports.py`, `Upstream`). Si no, no hay
  fast-forward ni lease por «está en default».

### Rama local (`local_verdict`)

Con default conocido, la primera fila que aplica:

| Hechos | Veredicto | Por qué |
|---|---|---|
| tip en default | `fast_forward` | no hay nada que perder y no hace falta el PR |
| PR indeterminable o head necesario ilegible | `Stop` | no se sabe si el trabajo se publicó |
| PR abierto o nunca hubo | `keep` | el trabajo sigue vivo |
| terminado, tip en su head | `replace` | ya se publicó entero |
| terminado, merge base de tip y head fuera de default | `replace` | la rama arrastra commits del PR que default no tiene |
| terminado, merge base en default | `keep_and_deliver` | hay commits que ningún PR llevó |

La fila del merge base fuera de default cubre un PR cerrado sin fusionar y también uno fusionado
con squash o rebase: ahí el contenido sí llegó a default, pero con otros sha. En los dos casos,
un PR nuevo desde esta rama volvería a proponer esos commits. El reemplazo archiva además los
commits locales que no están en el head, o sea que ningún PR llevó: quedan en la rama archivada
(`archive/playbook-<tip>`, el nombre que hoy usa `reflect_run.reflect`) y a la rama nueva solo
pasa lo que `rebuild_ledger` toma de su ledger.

Sin default conocido: PR indeterminable, `Stop`; abierto o nunca hubo, `keep`. Terminado, la
primera fila: `fetch_failed` o sin sha, `Stop`; head no leído, `needs_head`, o ilegible,
`Stop`; tip igual a `HEAD`, `keep`; tip en el head, `replace`; tip en `HEAD`, `replace`; merge
base fuera de `HEAD`, `replace`; merge base en `HEAD`, `keep_and_deliver`. Una rama cuyo tip
es el commit del que partiría el reemplazo no se reemplaza, y sin ese commit tampoco.

### Tip remoto (`remote_verdict`)

| Hechos, en orden | Veredicto | Por qué |
|---|---|---|
| ausente o ancestro del tip local | `push` | no se pisa nada |
| no se pudo traer | `Stop` | un sha ilegible no es descartable ni «adelantado» |
| en default conocido o en el head del PR terminado | `Lease` sobre ese sha | ya está publicado |
| adelante, PR abierto | `fast_forward_then_push` | son commits del PR vivo |
| divergido, PR abierto | `merge_then_push` | se conservan los dos lados |
| adelante o divergido sin PR abierto | `Stop` | nadie responde por esos commits |

### Entrega (`delivery`)

El punto de partida es default si se conoce, si no el sha de `upstream()`. Sin sha, el tip
cuenta como no contenido. Con PR indeterminable, `Stop`. El `Stop` de la tabla remota gana.

| Hechos | Push | PR | Por qué |
|---|---|---|---|
| PR abierto, tips distintos | sí | actualizar el cuerpo | hay commits nuevos |
| PR abierto, tips iguales | no | nada | ya está entregado |
| sin PR abierto, contenido | no | nada | no hay nada que entregar |
| sin PR abierto, no contenido, tips distintos | sí | abrir | falta publicar |
| sin PR abierto, no contenido, tips iguales | no | abrir | falta solo el PR |

Las tablas remota y de entrega toman el tip local **después** de actuar sobre la tabla local:
sus hechos se calculan con la rama ya movida. Antes de preguntar ancestría hay que traer el
sha, porque `GitWorkspace.is_ancestor` responde `False` para un objeto ausente. Sin ancestro
común, `GitWorkspace.merge_base` levanta y el hecho llega como `unknown`.

### El ledger tras un reemplazo (`rebuild_ledger`)

La base es `playbook_candidates.merge_ledgers` sobre el ledger del tip nuevo, el del head del
PR terminado, el del `HEAD` principal y los bloques de PR: gana la primera fuente, así que
ninguna clave del tip sobre el que se escribe se pierde. De la rama archivada solo entran las
entradas que esperan reintento (`Entry.waits_retry`) y no están hechas en la base, y la
entrada completa y hecha de una clave que la base conoce solo por un bloque, que no trae más
que el costo. Los contadores salen solo de las fuentes publicadas. Las claves omitidas se
calculan contra el ledger devuelto, por hechas y por `decisions`, para poder nombrarlas.

`keys_still_due` deja del lote lo que falta: una clave `@review` sale si está hecha, una
`@decision` solo si además sus `decisions` cubren las del documento. El lote nunca crece.

### Dos diferencias con el texto del issue

- La entrada en espera que se traslada toma `decisions` y `applied` de la base (0 y vacío si
  no hay). `decisions` es la cuenta de la última lectura buena: si esa lectura solo existe en
  la rama archivada, conservarla saltearía esa decisión y la lección se perdería.
- Sin default conocido, un PR terminado sin sha de `upstream()` detiene: no hay commit del que
  partiría el reemplazo.

### Demoras y riesgos conocidos

Una lección que nunca llegó a un PR nunca se anota como rechazada. Los commits sin entregar, y
un PR que no se pudo abrir, esperan a la próxima tarea recién cerrada.

- Un commit fallido deja el worktree sucio y las corridas siguientes fallan hasta limpiarlo.
- Un ledger ilegible en una rama vieja detiene la corrida antes de la puesta al día.
- Un conflicto real con ediciones del dueño hace fallar cada corrida hasta que se resuelva.
- Una tarea omitida se paga dos veces y puede abrir dos veces una lección del sistema.
- Un fetch fallido que `GitWorkspace.upstream` informa como `HEAD` todavía puede reemplazar
  desde un `HEAD` viejo: no se pierde trabajo, pero el PR nuevo puede tener conflictos.

## Adenda (GH-1668): el aviso cuando la reflexión falla seguido

Tres corridas fallidas seguidas de `agentic reflect` abren un issue en el tracker del producto;
las siguientes reemplazan su cuerpo y la primera que funciona lo cierra
(`application/reflect_notice.py`). Lo que la corrida imprime, devuelve y levanta no cambia.

- **Qué es un fallo.** Una corrida que levanta una `Exception`, un lote cortado por el entorno
  (`Outcome.stopped`) o un lote donde fallaron todas las tareas (`domain/reflection_health.py`).
  Funciona la que además llega a leer los playbooks; la que no tiene nada que hacer no dice nada.
- **Dónde vive la racha.** En `<padre de run_registry_dir>/reflection/<clave>.json`, fuera de todo
  checkout para sobrevivir a la rotación de stage0. La clave es `reaping.product_key` del
  directorio resuelto del producto.
- **Sin etiqueta.** El aviso es para una persona: con `agentic` el sistema lo tomaría como tarea.
- **Escritura atómica repetida.** `adapters/reflection_record.py` copia la de otros adaptadores
  en vez de compartirla, para no tocarlos en este cambio.
- **Costo.** A lo sumo una corrida fallida por vuelta del poller; desde el tercer fallo, un
  listado más una actualización o una creación.

Límites conocidos:

- Los fallos anteriores al lock (armar los puertos, argumentos, "not a git repository") no cuentan.
- Una deuda sin pagar espera otra corrida (el poller no cambia), y un cierre reintentado puede
  repetir su comentario.
- La cola puede vaciarse con el issue abierto: tareas `failed` para siempre, o un ledger
  commiteado antes de una entrega fallida.
- Una tarea sin hechos cuenta en `reflected` y puede tapar un fallo total.
- Un issue cuyo cierre falló conserva la cuenta vieja durante hasta dos fallos nuevos.
- No hay backoff.
- Checkouts separados o movidos llevan rachas separadas pero comparten el issue: uno puede
  cerrarlo y el otro abre uno nuevo en su próximo fallo desde el tercero.
