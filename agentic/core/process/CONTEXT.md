# Proceso

Los roles, la tarea y su documento, el camino y sus reglas, y la corrida de cada rol. Es
el dominio central del sistema: los otros dos contextos lo conocen, él no los conoce.

## Language

### Actores

**Rol**:
Un agente con responsabilidad fija dentro del proceso. Hay 19.
_Avoid_: agente (a secas, cuando se habla de uno concreto)
_Campo_: role — CrewAI, como atributo de su Agent; el resto del campo dice `agent` a secas

**Humano**:
Aprobador y destino de los escalados. Revisa en lote, una vez por día.
_Campo_: human-in-the-loop — estándar (LangGraph, OpenAI Agents SDK, Google ADK)

**PjM** (Project Manager):
El rol que clasifica, enruta, registra todo, controla loops y cierra.
_Avoid_: Lead, orquestador
_Campo_: de la organización de software humana; el patrón agéntico es supervisor (LangGraph) u orchestrator (Microsoft Agent Framework)

**PM** (Product Manager):
Dueño del PRD y del conocimiento de producto, que destila al aprobar el PRD y, en una feature con UI, otra vez en su validación final, conciliando las capacidades con el diff entregado (ADR-0075). El sistema escribe y commitea lo que PM devuelve; Tech Lead no revisa esa prosa. El commit queda en `close_docs`, y el predicado `rules.head_reviewed` lo acepta como cabeza revisada solo si su padre es la cabeza revisada y todas sus rutas están bajo `docs/product/`.
_Campo_: de la organización de software humana

**Pensador**:
Rol que produce: Product Analyst, UX Designer, UI Designer, Developer, Tech Writer, Reflector. En el código y en los prompts se llama `actor`.
_Campo_: actor — Reflexion (Shinn 2023), que lo define junto a Evaluator y Self-Reflection; generator en Cobbe 2021 y Lightman 2023

**Tech Writer**:
Pensador independiente, sin validador propio (ADR-0058). Escribe los textos de cara a una persona que una feature con `touches_copy` toca, sobre el flujo y el diseño validados, y después de la implementación los revisa. Sus aprendizajes pasan por el Reflector como los de los demás roles.
_Avoid_: redactor, copywriter (el rol revisa contra criterios del producto, no inventa una voz)
_Campo_: technical writer / content designer — del diseño de contenido

**UI Lead**:
Validador de UI Designer (ADR-0040): valida el diseño de pantallas sobre el flujo validado y, en la validación final de PM, juzga las comparaciones.
_Avoid_: Design Lead
_Campo_: sin término de arte

**QA Performance**:
Validador cuya fuente propia es la medición del sistema: el sistema mide la pieza integrada contra los presupuestos del plan (ADR-0059) y el rol lee la tabla, no corre ningún comando. Lo convoca Tech Lead en el plan (`performance`), existe por sí solo sin QA Lead, y su veredicto (`approved`, `returned`, `unverified`) puede devolver el trabajo a la integración o dejar el auto-merge en manos del humano (ADR-0060).
_Avoid_: QA Lead, benchmark
_Campo_: sin término de arte; lo más cerca es el performance gate de un pipeline de CI, que compara una medición con un umbral pero no tiene un rol que la lea

**Ejecutar**:
Escribir archivos del producto y correr comandos sin aprobación por comando. Solo Developer ejecuta, dentro de una jaula: su checkout, un tope de costo y lo que el sistema le niega aun así. Correr los chequeos del producto sin escribir no es ejecutar: Tech Lead, al revisar, lee el código y el diff y corre los chequeos sobre el test que respalda una objeción, y los entrevistadores escriben únicamente el glosario y los ADRs.
_Campo_: sin término de arte para el permiso; el campo nombra el mecanismo (tool use), no la autonomía que le concede

**Validador**:
Rol que revisa a un pensador aportando una fuente que el pensador no tuvo. Tech Lead es un validador que además escribe el plan, y luego lo revisa en cada subtarea y en la integración; el Tech Lead efímero valida ese mismo plan antes de que exista, trayendo un modelo distinto del que lo escribe. En el código y en los prompts se llama `verifier`, no `judge`: el judge opina y el verifier ejecuta, y desde ADR-0016 el Tech Lead corre los chequeos que respaldan cada objeción.
_Avoid_: revisor, judge
_Campo_: verifier — Cobbe 2021 y Lightman 2023 ("Let's Verify Step by Step"); Evaluator en Reflexion, critic en CriticGPT, LLM-as-a-judge en Zheng 2023

**Par**:
El rol que devuelve y el rol que recibe la devolución. Las devoluciones se cuentan por par; cuando hay subtarea, por subtarea.
_Campo_: sin término de arte

**Tech Lead efímero**:
Segundo Tech Lead que existe solo durante la entrevista técnica, con un modelo distinto del de Tech Lead y prompt de adversario. Entrevista a Tech Lead; no decide. No es un rol de la lista: es el entrevistador del pingpong.
_Campo_: sin término de arte

**Crítico del plan**:
Rol que revisa una sola vez el borrador en frío del Tech Lead bajo el brazo `plan_review=critic`, en contexto nuevo y con el modelo distinto del que escribe el plan. Es adversario: devuelve hallazgos con evidencia e invariantes propuestos, y el Tech Lead revisa el plan una sola vez. No es un rol de la lista: es el revisor del plan en esa ruta, como el Tech Lead efímero lo es en la entrevista.
_Campo_: sin término de arte

**Estimador previo**:
Rol sin herramientas que lee el pedido y estima el costo y los archivos de la tarea antes de que exista el plan. Corre en toda tarea cuya asignación nombra `plan_review`, para medir el control en la misma escala. No es un rol de la lista. Si falla, la tarea va a la entrevista.
_Campo_: sin término de arte

**Dimensionador temprano**:
Llamada sin herramientas (`DEFINITION_SIZER`) que corre justo después de que PM aprueba el PRD de una función, antes del diseño y del plan, y decide si la tarea es claramente enorme (más de dos veces un tope) y se parte ya, con partes que citan el PRD. Lo que decidió queda en `early_split` del documento: filas con veredicto (`split` o `go`) y causa (`over`, `fits`, `close`, `sizer_failed`, `parts_refused`). Si sigue pendiente lo dice `rules.early_size_due`; `rules.after_definition` elige entre él, el diseño y el plan, y el nodo `early_size` lo ejecuta. Falla abierta: una falla o unas partes rechazadas dan `go`, una segunda falla cierra la medición y solo el tope de la tarea escala (ADR-0110).
_Campo_: sin término de arte

**Ruta de planificación**:
La decisión de qué etapa de solución toma una tarea, `interview` o `critic`, y lo que quedó registrado en `plan_route` del documento: estimación previa, umbral, ruta, si estuvo mal ruteada y cómo salió el crítico (`ran`, `failed` o `skipped`). `route` decide antes del plan con la estimación previa; `regate` lo repite con la estimación del borrador y manda a la entrevista a la que lo alcanza. Son funciones puras de `plan_route`; el nodo del plan solo las llama.
_Campo_: sin término de arte

**Developer integrador**:
El Developer que termina de unir las subtareas en la rama de tarea: lo que la integración incremental no pudo mergear solo, y el trabajo de integración que el plan declare. Corre solo si hay algo de eso; sin conflicto y sin trabajo declarado, la rama ya está unida y va directo a su revisión. La revisión de la pieza integrada, en cambio, corre siempre. Cuando la tarea tiene una sola subtarea, no hay integración: la rama de esa subtarea es la rama de tarea.
_Campo_: sin término de arte

**Rol proactivo**:
Rol con reloj propio que genera tareas o insumos sin que nadie se lo pida.
_Campo_: ambient agent — LangChain (Chase, enero de 2025): un agente que escucha un flujo de eventos en vez de un mensaje humano. Google ADK usa el nombre sin definirlo

**Reflector**:
El rol que, con una tarea ya cerrada, lee sus devoluciones, hallazgos, observaciones de diseño y decisiones humanas, y propone lecciones puntuadas para el rol al que cada una se le puede atribuir (ADR-0056). Solo propone: no escribe ningún playbook, y lo que propone lo decide el curador, que es código. No corre dentro de ninguna tarea.
_Avoid_: PjM (el que mejora el proceso en el diseño original), curador (como si fuera un rol: es código), crítico
_Campo_: reflector — ACE, Agentic Context Engineering (Zhang et al., 2025), que lo separa del curador; Reflexion (Shinn 2023) llama self-reflection a lo que un agente se dice sobre su propio intento

**Puerta del Reflector**:
Por dónde una tarea cerrada entra a una reflexión (ADR-0056). `Gate` es `review` o `decision`; `Door` es un documento con su gate. `review` admite toda entrega que aterrizó (`merged`, `merged_with_changes`, `auto_merged`) y cuenta desde su `closed_at`; `decision` admite solo las decisiones humanas de una tarea que terminó sin entrega (descartada, dividida, PR cerrado, escalada con el issue cerrado) y cuenta desde el fin de la tarea. Cada puerta cuenta desde `started_at` del ledger; sin ledger, desde `first_pass_floor`: la N-ésima más reciente de las dos puertas, con N = `reflect_max_tasks_per_run`.
_Avoid_: filtro de elegibilidad, cola
_Campo_: sin término de arte

**Cupo de chequeo**:
Los núcleos que una puerta de entrega tiene reservados mientras corre sus chequeos, anotados en un ledger compartido por toda la máquina (ADR-0070). Una cuarta parte de los núcleos es una reserva que sólo usan las puertas más cercanas a terminar (aterrizaje e integración); una puerta de subtarea nunca la toca. Cuando la espera se agota, la puerta toma el cupo mínimo y queda marcada como vencida: se anota por encima de la cota, sin quitarle nada a la reserva. Lo que espera un cupo no cuenta contra el timeout de los chequeos.
_Avoid_: slot, permiso, cuota
_Campo_: semáforo contando entre procesos (Dijkstra) con prioridades y envejecimiento; la reserva es la de un scheduler de lotes (Slurm, `reserved cores`)

**Playbook**:
Las lecciones de un rol en un producto, a lo sumo 12, como datos versionados en el repo del producto; entra al prompt del rol como una sección propia después de rellenar los placeholders. Solo cambia por deltas (agregar, fusionar, sumar una cita, retirar), nunca reescrito entero. Lo que `keep` no deja pasar espera en `candidates.yaml`, y lo que dejó de aplicar se archiva en `archived.yaml` sin borrarse, con su causa: `stale` (pasaron `ARCHIVE_AFTER` tareas del rol sin un MERGE o suma de cita) o `score` (puntaje 0 o menos). El puntaje (`score`) es 2 más `helpful` menos `harmful`: `helpful` sube (hasta un tope) por cada tarea del rol que corrió con la lección sin devolución en su categoría, `harmful` por cada devolución en ella, y solo cuando ninguna otra lección del rol comparte la categoría. Con un playbook vacío el prompt y su hash son los de siempre.
_Avoid_: memoria, guía de estilo, contexto aprendido
_Campo_: playbook — ACE (Zhang et al., 2025), donde son bullets con contadores de ayuda y daño que un curador mantiene con deltas incrementales

**Lección**:
Una línea imperativa de a lo sumo 240 caracteres, para un rol, atada a una categoría (de hallazgo, de diseño o de decisión humana) y a las tareas cerradas que la citan, con una confianza de que es general y la cuenta de tareas donde apareció. Se rechaza lo que tenga salto de línea, backtick, llaves dobles o un enlace, y una que una persona ya rechazó no vuelve a proponerse.
_Avoid_: regla, tip, instrucción (la instrucción es el prompt)
_Campo_: item — ACE, el bullet del playbook; lesson learned en Reflexion

### Trabajo

**Tarea**:
Unidad de trabajo que entra al sistema. Siempre de un tipo: bug, feature o platform enhancement.
_Avoid_: ticket, issue (el issue es la bandeja, no la tarea)
_Campo_: task — estándar (CrewAI, Google ADK, Temporal); instance en SWE-bench

**Subtarea**:
Parte de una tarea que Tech Lead asigna a un Developer.
_Campo_: subtask — usado por MetaGPT y CrewAI, sin definición compartida entre frameworks

**Camino**:
La secuencia de roles que recorre una tarea según su tipo, solo de ida. Adónde vuelve una devolución lo decide el motivo, no el camino.
_Avoid_: flujo, pipeline
_Campo_: workflow — estándar (Microsoft Agent Framework, OpenAI, Google ADK, Temporal, CrewAI Flows); graph, con node y edge, en LangGraph

**Tamaño**:
Cuánto es la tarea según PjM al clasificarla: `small`, `normal` o `large`. Una pantalla nueva o un flujo nuevo nunca es `small`. Se guarda en el documento de la tarea (GH-591) y, junto con los riesgos y la etiqueta del dueño, decide el camino inicial; la parte 1 sólo lo registra y nada rutea por él todavía. Un tamaño ausente se lee como `full`, nunca como pequeño.
_Avoid_: complejidad, estimación (la estimación es dinero y archivos, de Tech Lead)
_Campo_: sin término de arte; en SWE-bench la dificultad es una etiqueta de la tarea

**Riesgo**:
Un id de una lista cerrada que PjM marca cuando la tarea toca una zona delicada. Son seis y el sistema los trae: `data-migration`, `money-rounding`, `authn-authz-sessions`, `tenant-isolation`, `user-data-deletion` y `public-api-break`; el producto suma los suyos como áreas de riesgo (glosario de Conocimiento) y la comparación es exacta. Un riesgo ausente, un id desconocido o un stack ilegible dan siempre `full`: una lista vacía de riesgos es un hecho que PjM afirma, nunca lo que queda cuando no se pudo mirar. Un riesgo marcado y válido hace `full` el camino salvo que el dueño ponga `path:light`.
_Avoid_: peligro, alerta
_Campo_: risk flag en los esquemas de revisión de cambios; sin definición compartida

**Promoción**:
El único cambio de `path` después de clasificar, y sólo de `light` a `full`: `task_path.promote` lo hace, una vez, y guarda de qué rol vino, por qué (`plan_over_cap`, `risk_area`, `owner` o `role`, más una línea de hasta 240 caracteres) y cuándo. No es una devolución ni un escalado: no toca ningún contador. Bajo la etiqueta del dueño `path:light` no aplica nada y lo dice. `initial_path` queda siempre junto a `path`, y `path_cause` explica sólo el camino inicial, nunca la promoción. No confundir `path` (el camino de la tarea, `light` o `full`) con el **Camino** de arriba (la secuencia de roles según el tipo).
_Avoid_: escalado, devolución, degradación
_Campo_: sin término de arte

**Ruta ligera**:
El camino `light` de una feature o un bug (GH-591): del clasificador va directo al plan, y se salta la definición, la validación de PM, el diagnóstico, la rama de diseño y los textos; los verificadores `final_validation_due`, `copy_review_due` y `qa_performance_due` dan falso, y el plan no convoca `performance` ni pasa de 2 subtareas (sin la etiqueta del dueño `path:light` el sistema lo **promueve** con `plan_over_cap`; con ella `plan_check_for` lo rechaza). La puerta de merge no cambia. Sólo `task_path.path_for` la decide y sólo `task_path.promote` la deja. Los roles (Tech Lead, Developer) y la red `risk_hits` no promueven: dejan un `promote_request` en su subtarea (o `plan_promote_request` en el plan), y el turno serializado del sistema aplica el primero en el orden fijo `risk_area`, `role`, `plan_over_cap`. Tras una **Promoción** el sistema manda la tarea a `define` o `diagnose` (`rules.promotion_route`) y no despacha subtareas hasta que corra. Un documento sin `path` es `full`.
_Avoid_: camino corto, fast path, atajo
_Campo_: sin término de arte

**Etapa de definición**:
Tramo del camino de feature entre Product Analyst y el PRD. Estrictamente secuencial.
_Campo_: sin término de arte

**PRD**:
El texto de PM que gobierna el resto de la tarea: comportamiento, flujo, diseño y, de los textos, lo que PM deja a la sección `Tech Writer` (ADR-0058).
_Avoid_: spec, requerimientos, definición única (el nombre anterior del mismo término)
_Campo_: de producto humano. `spec` en el mundo agéntico viene pegado a un flujo de archivos (GitHub Spec Kit: `/specify` → `/plan` → `/tasks`) que no es el nuestro

**Flujo**:
Lo que UX Designer escribe por cada job del PRD cuando la tarea toca UI: desde dónde empieza la persona hasta el job cumplido, cada paso con su pantalla, lo que puede salir mal y cómo se recupera, a dónde vuelve y cuántos toques lleva. Es la evaluación de la experiencia: la fricción se mide en pasos contra el job. Lo valida UX Lead y PM lo consolida en el PRD. Si la tarea no cambia el flujo, lo dice y nada más.
_Avoid_: user journey, crítica de pantallas (evaluar lo diseñado sin escribir el flujo)
_Campo_: user flow — del diseño de interacción; el conteo de pasos contra la tarea viene del modelo KLM (Card, Moran y Newell, 1980)

**Recorrido**:
Lo que hace UX Lead para validar un flujo: recorre el prototipo del producto en un navegador, paso a paso por cada job, y compara con el flujo escrito. Cada hallazgo nombra la pantalla y el paso. Es su fuente propia: el UX Designer escribió el flujo sin recorrerlo.
_Avoid_: revisión heurística (una lista de criterios sin navegar no es fuente propia)
_Campo_: cognitive walkthrough — Wharton, Rieman, Lewis y Polson (1994). Donde el flujo pasa por una pantalla que el prototipo no tiene, ese tramo se evalúa sobre el texto y el hallazgo lo dice ("sin prototipo")

**Revisión de textos**:
Lo que hace Tech Writer después de la implementación, en el nodo `verify`, junto con la validación final y los demás verificadores de la cabeza integrada: compara los textos del diff con los vigentes y con `WRITING_STANDARDS.md`. Sus hallazgos son `important` u `observation`, nunca bloqueantes: no devuelve ni forma par, y un importante se corrige en el pase final (ADR-0053), una sola vez por tarea. Solo ese nodo escribe y salda las filas de textos, que llevan el identificador `copy:<n>.<i>:<ubicación>`.
_Avoid_: validación de textos (no valida ni devuelve), aprobación de textos
_Campo_: content review / copy edit

**Textos vigentes**:
Lo que la revisión de textos compara contra el diff: la sección `Tech Writer`, intacta (el sistema nunca la reescribe), más una entrada aparte que calcula el sistema con los `proposed` de las filas de textos ya saldadas.
_Campo_: sin término de arte

**Diseño de pantallas**:
Lo que UI Designer escribe sobre el flujo validado cuando la tarea toca UI: por cada pantalla que la tarea toca, qué pantalla del diseño del producto aplica (o cómo armar una nueva con sus componentes, si no existe), sus estados y lo que el PRD obliga a cambiar. Lo valida UI Lead, PM lo consolida en el PRD y cada brief de front nombra las suyas. La fidelidad que pide es igual a ojo: misma estructura, jerarquía, tipografía, colores, espaciado y componentes.
_Avoid_: spec visual (el glosario evita spec), visual
_Campo_: design spec / redlines — del handoff entre diseño y desarrollo

**Observación al diseño**:
Fricción que UX encuentra en el diseño del humano sin que impida cumplir el job. No pausa la tarea: se sigue con el diseño tal cual, como supuesto, y la observación le llega al humano en el pull request para que decida después. Si el problema sí impide cumplir el job (falta una pantalla o un estado que el PRD exige), no es observación: es pregunta para el humano. El sistema nunca cambia el diseño del humano por su cuenta.
_Avoid_: hallazgo (lo de un validador sobre un pensador), sugerencia
_Campo_: sin término de arte

**Desviación del dibujo**:
Algo visible que un rol entregaría distinto del dibujo aprobado (Dibujo aprobado). A diferencia de una observación, la tarea espera: el escalado la nombra con un número estable y el dueño responde por ese número, nunca por la clave interna (`ruta:elemento`). Ningún rol escribe el número ni el registro; los asigna el sistema. En el código: `Departure`, `departure_key`, `departure_question`, `DepartureRecord`, `departure_records` y `add_drawing_departures`. La respuesta del dueño: `DepartureAnswer` (veredicto, por comentario o por bandera, y cuándo), `verdicts` y `answers` (la gramática de las líneas `Drawing <n>: accept|reject` de sus comentarios) y `DrawingEscalation` con `add_drawing_escalation` (las rondas y los números ya preguntados).
Cómo responde el dueño: a cada número con una línea `Drawing <n>: accept|reject` en un comentario, o con `agentic resume --issue N --drawing <n>=accept|reject`, repetible (`--drawing`). Los comentarios se leen con `comments_since` desde el último `Escalated:`, sin contar los demás comentarios del sistema; la última línea gana entre comentarios, una contradicción dentro de un mismo comentario deja el número sin responder, y la bandera gana sobre el comentario (`drawing.flag_verdicts` solo lee las banderas; quien las superpone es `resume`). La tarea no se reanuda hasta que cada número abierto (`drawing_answer.unanswered`) tenga veredicto, y `drawing_answer.applicable` decide a qué fila llega cada uno; una decisión suelta sin números espera. Las respuestas llegan al estado por `Resumption.drawing_answers`, y el bloque del escalado muestra los comandos por número, que arma `drawing_answer.prompt_lines`. Hay como máximo `DEPARTURE_ESCALATIONS_MAX` (3) rondas: después la causa es `drawing_cap` (`drawing_answer.prompt_cause` nombra cuál de las dos pregunta). El documento de la tarea las muestra en `## Drawing departures`.
Qué pregunta y cuándo: `DrawingEscalation.stage` dice qué puerta preguntó, `plan` o `delivery`; un `stage` ausente se lee `delivery`, y `add_drawing_escalation` guarda `stage` solo cuando gana `plan` (gana la ronda mayor; a igual ronda decide `_STAGE_RANK`). `drawing_answer.escalation_patch(..., stage=...)` lo escribe. El registro `drawing_escalation` se persiste en el documento, así que el tope de rondas y la etapa sobreviven a una reanudación reconstruida desde él. `drawing_answer.plan_split` es el único lugar que lee el veredicto de una desviación que declara el plan: reparte en `PlanSplit` (`accepted`, `rejected`, `open`, sin repetir claves) y entrega en `rejected_numbers` la clave y el número de cada rechazada. `drawing_answer.plan_resume` dice si la respuesta del dueño reabre el plan (pausa viva, al menos una fila respondida y `stage` `plan`) y `drawing_answer.resume_patch` es la única composición del parche de reanudación: el único que pasa `drawing_plan` a `rules.resumed`, que entonces escribe `plan_due`. GH-1004: si el dueño aceptó todas las desviaciones que declaró el plan retenido (`plan_held`), con una decisión de solo líneas de veredicto (`drawing.only_verdicts`) y sin promoción, `drawing_answer.plan_stands_pre` (pura) lo dice y `plan_stands` le suma el chequeo de estimación que `resume.prepare` corre otra vez (`Resumption.plan_recheck`, que el nodo `pause` recibe por `answer()`); entonces `resume_patch` restaura las subtareas del plan retenido en lugar de planificar de nuevo, y sigue siendo la única composición del parche. No cubre las desviaciones de las entrevistas ni de la entrega, ni las tareas con promoción.
_Avoid_: Observación al diseño (la observación sigue con el diseño tal cual y le llega al humano en el pull request; la desviación espera la decisión del dueño antes de entregar)
_Campo_: sin término de arte

**Comparación**:
Una pantalla del prototipo y la misma pantalla de la app de muestra, lado a lado y del mismo ancho. La saca un comando del producto. El Developer mira las suyas antes de entregar y UI Lead las juzga en la validación final de PM.
_Avoid_: par de capturas (Par ya es el rol que devuelve y el que recibe), screenshot diff (no se compara pixel a pixel)
_Campo_: visual comparison; el vecino estricto es visual regression testing, que sí compara pixeles

**Flag**:
Marca de alcance sobre una tarea, como "toca UI" o "toca textos", tomada del vocabulario de flags del producto. Los propone Product Analyst y los valida PM; el set validado reemplaza al propuesto.
_Campo_: sin término de arte

**Dictamen**:
Lo que Product Analyst dice de un bug después de reproducirlo y compararlo con la definición vigente de la capacidad: bug, comportamiento esperado o sin definición. PM lo valida, y cuando no había definición decide y escribe la que faltaba. Es al camino de bug lo que el PRD es al de feature: lo que gobierna el resto de la tarea. En el código se llama `Diagnosis`, y la palabra de PM sobre él, `Ruling`.
_Avoid_: diagnóstico (el nombre en el código, no el concepto), veredicto (eso es lo de PM sobre el dictamen), triage
_Campo_: triage — de los trackers (Bugzilla, Mozilla): confirmar que se reproduce y asignar prioridad y dueño. Acá el dictamen es sólo la comparación contra la definición; prioridad y dueño los fija el camino

**Pieza integrada**:
El código de todas las subtareas unido en la rama de tarea y revisado por Tech Lead. Lo une el sistema, subtarea por subtarea apenas cada una se aprueba; el Developer integrador resuelve lo que esa unión no pudo hacer sola y el trabajo de integración que el plan declare.
_Campo_: sin término de arte

**Ola**:
El conjunto de subtareas que el sistema despacha junto: cada una con su Developer y su revisión, en paralelo con las demás. Desde el ADR-0068 ya no hay barrera entre olas: una subtarea arranca apenas sus dependencias están aprobadas, sin esperar a las hermanas, hasta la cota `max_parallel_subtasks`. Una devolución se atiende cuando el turno del sistema, que corre solo después de cada terminación, la dejó lista. El nombre queda para el conjunto que `rules.dispatched_subtasks` considera listo en un momento dado.
_Avoid_: lote, fan-out (el mecanismo, no el concepto)
_Campo_: super-step — LangGraph, tomado de Pregel: los nodos que corren en paralelo son el mismo super-step. Nombra el paso del grafo, no el conjunto de subtareas

**Rama de tarea**:
La rama del producto donde termina el código de una tarea, una por tarea. Cada subtarea trabaja en su propia rama, aislada de las otras, y el sistema las trae acá.
_Campo_: branch — de git, no del campo agéntico

**Archivado**:
Lo que el sistema hace con lo que dejó la corrida anterior de una tarea cuando esa tarea se reinicia de cero: commitea en cada worktree lo que nadie commiteó, los saca, y renombra la rama de tarea y las de sus subtareas bajo `archive/run<N>-<commit del sistema>/`, la de tarea primero. El documento de tarea se commitea solo ahí, por el sistema y después del renombre, sobre la rama de tarea ya archivada (ADR-0078). No borra nada, y por eso una corrida vieja se puede leer después; el issue recibe una línea diciendo bajo qué prefijo quedó. `N` es el número de archivado de esa tarea, y que la rama de tarea se renombre antes que las de subtarea es lo que hace visible un archivado que se cortó a la mitad: un reintento lo termina en el mismo prefijo en vez de abrir otro.
_Avoid_: borrado, limpieza (el archivado no borra), backup
_Campo_: sin término de arte

**Restauración**:
Lo que `agentic restore --issue N --from archive/run<N>-<commit>` hace para traer de vuelta una tarea archivada que ya estaba entregada y aprobada, sin una corrida nueva: copia las ramas desde el prefijo del archivo en los commits que el documento registra (la de tarea en el que su revisión aprobó, cada una de subtarea en su `reviewed_head`), escribe el documento con un registro en `restorations` que corta la lista `landing` (lo anterior al corte es de la corrida archivada y no decide nada), reabre el pull request y salda las filas de plan de `PM: final validation` por la misma regla que el aterrizaje. No renombra ni borra ramas del archivo, no empuja un commit que el pull request no llevara ya y no toca etiquetas ni el estado del issue. Una por tarea (otro prefijo se rechaza: `already_restored`), y una tarea restaurada nunca se reinicia: el aterrizaje sincroniza con master o escala. Un reintento termina lo que falte desde lo observado.
_Avoid_: desarchivado, rescate
_Campo_: sin término de arte

**Corrida**:
Una ejecución del sistema sobre una tarea, desde que entra hasta el cierre o el escalado.
_Avoid_: run, ejecución
_Campo_: run — estándar (LangSmith, Langfuse, OpenTelemetry); session en Google ADK y el Claude Agent SDK, thread en LangGraph

**Corrida de rol**:
Una ejecución de un rol dentro de una corrida. Una tarea tiene tantas como roles visitó,
contando repeticiones.
_Campo_: invoke_agent — OpenTelemetry GenAI semantic conventions, hoy en estado Development. Es el único nombre preciso que existe: LangGraph dice super-step, OpenAI y el Claude Agent SDK turn, CrewAI iteration, Google ADK agent call, SWE-agent step

**Corrida exenta del tope**:
Un hijo de merge o un hijo de `land` que sólo chequea: no corre ningún modelo y no cuenta contra el tope de concurrencia. A lo sumo una está viva por máquina y a lo sumo una se arranca por vuelta. Un aterrizaje que gasta modelo (`land_model`) no es una corrida exenta: cuenta contra el tope y, cuando no queda cupo, usa el Cupo reservado para aterrizaje.
_Avoid_: corrida libre, non-counting run
_Campo_: sin término de arte
Quién la recibe lo decide la Cola exenta.

**Cola exenta**:
El orden en que los merges y los aterrizajes `land_checks` de todos los productos de la máquina compiten por la única Corrida exenta del tope. Arranca el candidato que más tiempo lleva sin intento (el instante de su último intento, o de su primera vez visto); a igualdad, un merge antes que un aterrizaje, y luego la raíz y el número de issue. Sin registros, es el orden de siempre: todos los merges antes que los aterrizajes, el issue más bajo primero. Un merge que acaba de rechazarse queda al final. Cada poller publica la espera de su cabeza (con TTL) y cede ante la más antigua de otra raíz; un candidato en `backoff`, ocupado o en una vuelta retenida no se publica. Un merge rechazado por `ci_untrusted_no_dispatch` no se reintenta sobre el mismo head y master hasta que uno cambie o venza `EXEMPT_REFUSAL_BACKOFF`; el poller dice una vez, tras `EXEMPT_STARVED_AFTER`, quién tiene el cupo. Las constantes viven en `domain/exempt_queue.py`.
Desde GH-588 solo compite la Cabeza del orden de aterrizaje de cada producto; los demás pull requests entregados esperan sin candidato, salvo los miembros de los Carriles rápidos (GH-681, GH-1213; a lo sumo `LANES_MAX`). Los merges siguen siendo uno por ronda, por esta misma Corrida exenta única.
_Avoid_: turno, cola de merges

**Orden de aterrizaje**:
La lista única, por producto, de los pull requests entregados y abiertos, del aprobado hace más tiempo al más reciente (`landing_queued_at`, que escribe `deliver` si falta y `restore`, y solo el reinicio del aterrizaje borra). Solo el primero se integra, se revisa y aterriza (salvo los miembros de los Carriles rápidos, a lo sumo `LANES_MAX`, que bajan por el camino normal de merge; los merges siguen siendo uno por ronda, por la única Corrida exenta); los demás esperan aprobados, con el `merge-tree` de solo lectura como único chequeo (ADR-0090). Es lo que decide `domain/landing_order.order` (GH-621), y nadie más ordena. Una Cabeza lenta no lo retiene: al agotar su presupuesto cede y pasa detrás de los que no cedieron (ver Cabeza del orden). El único escritor del presupuesto es `_record_turn` del poller.
_Avoid_: merge queue, merge train, cola de merges
_Campo_: GitHub merge queue, GitLab merge trains, Bors («not rocket science rule»), Zuul

**Cabeza del orden**:
El pull request que el orden de aterrizaje pone primero: el que tiene un pase de aterrizaje vivo y, si no, el de `landing_queued_at` más viejo (desempate por issue, sin sello al final), salvo que la tarea sea de una persona (`landing.waits_on_human`: escalada, `needs-human`, parada deliberada (`agentic stop`; un lock muerto sin marca no retiene), o una negativa de `HUMAN_OWNED_REFUSALS`, entre ellas `open_escalation`, que conserva solo una pausa de tracker, `owner_decision_unbuilt` o un `Escalated:` vivo), que nunca es Cabeza. Un hilo del issue que no se pudo leer (`thread_unread`) no es de una persona: esa Cabeza espera (`wait`), sin escribir nada, y la ronda siguiente vuelve a leerlo; si la lectura sigue fallando, cede por `HEAD_BUDGET`. Tampoco lo es un hijo apilado cuyo padre no llegó al upstream (`stacking.held`, el campo `stack_held` del miembro): sale de la elección como una tarea de una persona. Solo la Cabeza puede ser candidata de `found` o `lands`, salvo los miembros de los Carriles rápidos (a lo sumo `LANES_MAX`), que entran en `found` junto a ella; los merges siguen siendo uno por ronda, por la única Corrida exenta. Desde GH-621 la Cabeza tiene presupuesto: `HEAD_BUDGET` (45 min) de tiempo observado como Cabeza o `HEAD_STEPS_MAX` pasos sin resolver sobre su sha; al agotarlo cede (`head_yields`, una línea del poller) salvo que esté ocupada (un hijo vivo, que conserva el turno vía `resumed`) o solo le falte el merge. Una ronda retenida no observa nada.
_Avoid_: primero de la cola, turno
_Campo_: head of the queue

**Carril rápido**:
Los miembros que, mientras la Cabeza espera su turno, pueden bajar por el camino normal de merge junto a ella: a lo sumo `LANES_MAX` (3), disjuntos de las rutas empujadas de la Cabeza y disjuntos entre sí. Un carril se abre con la Cabeza en cualquier estado (ocupada, integrando o ociosa), siempre que haya Cabeza, se conozcan sus rutas, le queden `head_syncs_left >= 2` (`LANE_SYNCS_MIN`) y su propio merge no sea el hijo exento de la ronda: ni `head_merging` (su decisión de merge es una de `LANE_DECISIONS`, y el verbo está por actuar sobre ella) ni un hijo `merge` o `land_checks` suyo, que `rules.counts_against_cap` dice que no ocupa cupo. La Cabeza no tiene por qué estar integrando. Cada miembro es un pull request esperando con una decisión de merge en `LANE_DECISIONS` (`merge`, `ci_run` o `run_checks`, nunca un `refuse` ni un `wait`; `lane_decision_of`) y sin backoff, limpio (`merge-tree` sin conflicto) contra el master actual; no se exige que su rama contenga el master: el hijo `merge` corre la misma puerta de siempre, con la evidencia sobre el par (head, master actual). Los miembros se eligen en orden de `(queued_at, issue)`, uno por uno, mientras sus rutas no toquen las de la Cabeza ni la unión de los carriles ya elegidos. Cada merge del carril le cuesta a la Cabeza una `sync_master`, por eso se exige `LANE_SYNCS_MIN` a toda Cabeza.
Las razones por las que un miembro limpio no recibe un carril son los valores de `LaneReason`, su única fuente: `no_head`, `head_merging`, `head_paths_unknown`, `head_sync_budget`, `member_paths_unknown`, `paths_overlap` (con la Cabeza), `lane_overlap` (con otro carril ya elegido), `lanes_full` (ya hay `LANES_MAX`), `not_merge_ready`, `backed_off` y `stack_parent_unmerged` (un hijo apilado cuyo padre no llegó al upstream, `stacking.held`, que gana a las demás). `head_not_integrating`, `holds_master_unknown` y `lacks_master` se conservan en el tipo, pero ya nada las produce: quedan solo para leer datos ya escritos. El poller dice cada razón como `waiting (clean, <texto>) behind #H`; con el merge de la Cabeza como hijo exento de la ronda, ningún carril se abre (`lanes_open` con `head_exempt`) y dice `waiting (clean, head merging) behind #H`; los que sí se abren dicen `fast lane beside #H (<hijo de la Cabeza>|idle, <decisión admitida>)`. La admisión se refresca por cada par `(pr_head, master)`. Los merges siguen siendo uno por ronda: todos pasan por la única Corrida exenta, y el siguiente se juzga contra el master nuevo en la ronda siguiente. Lee solo git local y una lectura del pull request de la Cabeza por ronda; la decisión no escribe en ningún documento.
Desde GH-681 (parte 2) el poller deja un registro informativo que ninguna decisión lee, y que solo escribe `landing_lane`, nunca en una ronda retenida ni en el documento de una tarea con un hijo vivo o un lock: `lane_admitted` (`{head_issue, pr_head, master, at, decision}`) y `lane_recorded` (un instante o `not_lane`) en el documento del miembro, y `lane_merges` (`{issue, pr_head, master, merged_at, decision}`, hasta `LANE_MERGES_MAX` = 20) en el de la Cabeza. `decision` es un valor cerrado (`merge`, `ci_run` o `run_checks`), nunca texto, y una entrada vieja sin él se lee como desconocida; ninguna decisión lo lee. Se anota el merge cuando `auto_merged_at` es posterior a `lane_admitted.at` y el verbo de merge conservó el `pr_head` y el `master` admitidos (`lane_merge_verdict`); otro sha da `not_lane`, que significa «no demostrablemente un merge del carril» y nunca es un conteo de merges de la Cabeza. Un merge hecho a mano en GitHub no escribe `auto_merged_at` y no se anota. El registro vive fuera de `landing` porque `rules.landing_pass` lee la última entrada de esa lista y `landing_order.unproductive_steps` cuenta sus entradas.
En el código se llaman `Order.lanes`, `LANES_MAX`, `lanes_open`, `lane_ready`, `lane_reason` (el predicado, el tope y las razones, solo en `domain/landing_order.py`) y `landing_lane` (`application/landing_lane.py`, que transcribe los hechos y no decide).
_Avoid_: merge paralelo, atajo, fast track
_Campo_: sin término de arte

**Cupo reservado para aterrizaje**:
El único cupo por encima del tope de concurrencia que sólo puede usar un aterrizaje que gasta modelo (`land_model`) de una tarea entregada: ni un lanzamiento, ni una reanudación, ni una retoma lo usan. Lo ocupa el aterrizaje mientras vive y, después, la reanudación que lanzó, que el aterrizaje espera ver registrada antes de terminar; así las corridas vivas que cuentan llegan a lo sumo al tope más uno. No es una exención: el aterrizaje y su reanudación cuentan. No arranca mientras una pausa por límite de cuenta del mismo producto espera su calendario. Lo que ve el resto de los productos mientras ese aterrizaje espera es la Espera de aterrizaje.
En el código se llama `LAND_HEADROOM`.
_Avoid_: exento, slot extra, cupo libre
_Campo_: sin término de arte

**Espera de aterrizaje**:
El hecho que un producto publica en el registro de corridas mientras un aterrizaje con modelo (`land_model`) suyo espera cupo (`Deferred` `no_slot` o `land_queued`): lo reescribe cada vuelta del poller y lo borra la primera vuelta sin esa espera. Vence solo, sin que su escritor lo limpie, a los 15 minutos (`rules.LAND_WAIT_TTL`) o con otro arranque de la máquina, así que un poller muerto no retiene a nadie. Mientras otro producto tiene una vigente, este no arranca reanudaciones ni retomas; desde GH-836 ya no retiene lanzamientos (ni siquiera los de otro producto) y ninguna razón de espera de un lanzamiento la abre. Los aterrizajes, los lanzamientos, los cierres, los hijos exentos y las corridas lanzadas a mano no se retienen. Un producto nunca se retiene a sí mismo. Entre aterrizajes de productos distintos gana la espera más vieja (a igual `since`, la raíz de menor clave): el otro queda `land_queued`, publica su propia espera y conserva su lugar.
En el código es `rules.holds_launches` (qué `Deferred` la abre) y `rules.LandWait` (lo publicado).
_Avoid_: reserva, bloqueo, cola de aterrizaje
_Campo_: sin término de arte

**Espejo del tablero**:
Lo que el poller mantiene en el GitHub Project para que el dueño vea en un solo lugar en qué está cada issue de ambos productos: una Tarjeta por issue, escrita desde hechos que el poller ya calculó. Es una salida: ninguna decisión del sistema lee el valor de un campo del Project, sólo sus ids de nodo. Lleva la memoria de lo enviado y solo envía lo que cambió, así que una vuelta ociosa no llama al Project. Sin `AGENTIC_BOARD_PROJECT` no existe. El sistema nunca escribe Bloque ni Hito y nunca borra un ítem (ADR-0073).
En el código es `domain/board.py` y el puerto `Board`.
_Avoid_: dashboard, sincronización, tablero de verdad
_Campo_: sin término de arte

**Etapa**:
El estado de una Tarjeta, uno de cinco: Te necesita, En curso, Próximo, En pausa, Hecho. Se decide por precedencia (limpiada, Hecho, En curso, Te necesita, En pausa, Próximo) con un mapa cerrado de los valores de `Status` del documento; solo `board.card` la calcula. Una Tarjeta sin Etapa (`None`) es la de un padre dividido o un issue cerrado hace más de siete días (`HECHO_DAYS`): el espejo limpia su Etapa y nunca le agrega un ítem. El adaptador la encuentra como el campo SINGLE_SELECT `Etapa` o, si no existe, como el `Status` incorporado cuando trae las cinco opciones; solo `_etapa_field` la resuelve.
_Avoid_: estado, status, columna
_Campo_: `Status` de GitHub Projects; la API conserva el nombre `Status` al renombrarlo

**Tarjeta**:
Los cinco valores que el Espejo del tablero escribe para un issue: Etapa, Motivo, Costo USD, Inicio y Fin. Su huella (un hash de los cinco) es lo que la memoria de lo enviado compara para saber si hay algo que enviar.
En el código es `board.Card`.
_Avoid_: ítem, fila, entrada
_Campo_: ítem de GitHub Projects

**Motivo**:
Por qué una Tarjeta está en su Etapa, como texto corto (por ejemplo `corriendo` o `espera #N`); nunca lo lleva Hecho. Reemplaza al antiguo Bloqueo, que solo cubría las tarjetas trabadas.
_Avoid_: Bloqueo, razón, causa
_Campo_: sin término de arte

**Cercanía**:
Qué tan cerca de aterrizar está una tarea: el orden en que el poller arranca lo que cuenta contra el tope en una vuelta (reanudaciones, retomas y aterrizajes con modelo; el lanzamiento va último, y su orden propio es el Orden de lanzamiento). Se ordena launch < definition < plan < development < review < delivered < land: una tarea con pull request está en `delivered`, una sin ella está en la fase más avanzada que alcanzó una de sus corridas (la más lejana, no la última), y una sin corridas está en `definition`. En el código es `rules.closeness`, un índice en `rules.CLOSENESS`; a igual cercanía decide el número de issue.
_Avoid_: prioridad, urgencia, proximidad
_Campo_: sin término de arte

**Orden de lanzamiento**:
El orden en que el poller lanza los issues listos de una ronda, que sale tantos como cupos libres queden: primero el que más issues abiertos sin documento esperan, de forma transitiva, por él (a igualdad, el número de issue menor). Las aristas de los candidatos de la cola salen del predicado de bloqueo (`blockers_of`) y las del resto de los abiertos, de sus líneas `Blocked by:`; con la lectura de abiertos incompleta cuenta solo las primeras. Una dependencia solo nativa de un issue fuera de la cola pesa 0. Los relanzamientos compiten como cualquier otro candidato, y el brazo del experimento se asigna después, en este orden. Cada listo que no sale queda con una sola razón cerrada (`held`, `space_held`, `schedule`, `resume_waiting`, `pacing`, `no_slot`). Un issue con la etiqueta agentic-hold no se lanza, reanuda ni retoma y espera con la razón `held`; sigue bloqueando a sus dependientes.
En el código es `domain/launch_order.py`.
_Avoid_: prioridad, Cercanía, Orden de aterrizaje
_Campo_: sin término de arte

**Revisión de stack**:
Lo que corre `agentic stack review`: Tech Lead en modo proactivo con el efímero como adversario, sobre un producto, sin tarea detrás — sin PjM, sin issue del que vino, sin rama, sin documento bajo `.agentic/tasks/`. Nunca cambia el stack directo: siempre termina en un issue de platform enhancement del producto, sin la etiqueta `agentic`, con el diff propuesto a `.agentic/stack.yaml`, el `CODING_STANDARDS.md` completo y el borrador del ADR del producto que explica la elección contra el Brief. Sin Brief no decide: termina en un issue `needs-info` que lo pide, y no propone nada (ADR-0025). Una propuesta que el propio camino dejó abierta bloquea una nueva hasta que el humano actúe (ADR-0034).
_Avoid_: cambio de stack, migración (ninguna corrida cambia código: siempre propone)
_Campo_: sin término de arte

**Huella de tarea**:
El conjunto de rutas del repo que una tarea se espera que toque; la admisión la usa para no arrancar un candidato que pisa a una tarea en curso. Sale del cuerpo del issue por dos vías: la lista bajo `Files` (cada viñeta se lee con la regla de lista: cualquier ruta relativa al repo, aunque no tenga extensión, como `scripts/deploy`) y los fragmentos con comillas invertidas fuera de bloques de código (regla estricta: debe parecer un archivo, o sea una última parte con punto, un nombre de `FILE_NAMES` o una extensión de `ROOT_EXTENSIONS`; un directorio, un glob, una ruta absoluta o con `..` no entra). Solo se descarta lo que no puede ser una ruta de archivo; el resto de la lista sigue siendo una huella conocida.
Un único paso privado de limpieza (`_clean`: sin `./`, sin barras duplicadas) fija la forma de toda ruta que entra a una huella o se compara, y `normalise` descarta además lo que `ignored` marca: lo generado para el presupuesto de tamaño (lockfiles por nombre, más los globs generados y de docs que pasa quien llama) y lo que cubre un glob `footprint_ignore`. Los tests, los docs escritos y los prompts se quedan. Más de 40 rutas (contadas tras deduplicar) no es una huella sino **desconocida**.
Desconocida es `None`; vacía no existe nunca (`frozenset()` no es una huella: cero rutas es `None`). Un candidato desconocido siempre se admite y no bloquea a nadie. Los puntos calientes (hotspots) se leen como grupos: dos rutas que caen bajo el mismo glob chocan aunque no coincidan, y por eso cada huella guarda una sola vez los índices de los que toca. Quien tiene una ruta es un titular, con precedencia `live` > `landing` > `external` > `human`; una tarea con varias filas queda con el titular más fuerte y la unión de sus rutas. Un candidato no espera a sí mismo ni a su padre apilado directo (el abuelo y los hermanos sí cuentan; los ciclos son legales); `blockers` los devuelve ordenados por issue y `admitted` suma al candidato como `live`.
Un glob rechazado (`master_gain.glob_refusal`) levanta ValueError nombrando el glob y la razón, nunca se descarta en silencio. Límites conocidos: un hotspot que cae entero dentro de lo ignorado no lo toca ninguna huella y nadie lo avisa, y validar los globs al cargar el stack es de una parte posterior.
En el código es `domain/footprint.py`: `Admission`, `Blocker`, `blockers`, `blocker`, `admitted`, `parse_body`, `normalise`, `ignored`.
_Avoid_: alcance, lista de archivos, conjunto de rutas vacío, solapamiento
_Campo_: sin término de arte

### Cómo se piden cosas

**Consulta**:
Pregunta de un rol al dueño de una decisión, respondida dentro de la misma corrida, sin entregar la tarea. No es devolución ni escalado y no cuenta para ningún límite. Hoy: el Tech Lead consulta a PM durante la entrevista de solución lo que la definición no dice; PM responde en la misma corrida y su respuesta aclara la definición.
_Avoid_: pregunta para el humano (eso es lo que el dueño tampoco puede decidir)
_Campo_: sin término de arte

**Entrevista**:
Rondas de preguntas de un rol a otro para afinar una decisión antes de escribirla: el entrevistador pregunta y recomienda, el entrevistado decide. Hay dos: Product Analyst entrevista a PM sobre la definición, y el Tech Lead efímero entrevista a Tech Lead sobre la solución. Tiene tope de rondas; la transcripción entera queda en el documento de tarea. Lo que el entrevistado no puede decidir va a una consulta si la entrevista tiene consultado, y si no, al humano como pregunta. Una entrevista que escala se **retoma**, no se repite: la tarea reanudada sigue desde la sección y las sesiones que ya tiene, con dos rondas más de margen sobre el tope, nunca desde cero.
_Avoid_: pingpong, consulta (la consulta es una pregunta suelta; la entrevista es la forma del trabajo)
_Campo_: sin término de arte

**Pregunta para el humano**:
Lo que el dueño de una decisión marca como fuera de su alcance: ni el issue ni el conocimiento de producto (definiciones, glosario, ADRs) lo deciden, y sin la respuesta la definición cambia. Lo que un ADR decide nunca es pregunta para el humano; lo que no cambia la definición tampoco, es un supuesto. En la definición la marca PM entrevistado; en la solución, PM consultado. El Tech Lead nunca pregunta al humano en la entrevista; lo que su plan deja al dueño va como ítem `human` (`tracker_items`), que no es una pregunta suya: el sistema lo plantea al terminar el plan como un escalado de clase `questions` con `needs-human`, y la respuesta queda registrada al reanudar (`tracker_actions_done`). Si un ítem nunca se planteó, `deliver` es una valla: termina antes de guardar, empujar, abrir el pull request o postear el comentario de listo, y conserva el checkout (ADR-0062, addendum de GH-784). Se plantea una sola vez: nadie la responde durante la corrida, así que lo ya planteado no se repite en rondas siguientes ni el Tech Lead lo vuelve a consultar. Se retira cuando una ronda posterior la resuelve: el dueño la responde y la saca de la lista. Escala la tarea con las preguntas que siguen abiertas al terminar la entrevista.
_Avoid_: duda (una duda que PM resuelve con un supuesto no es pregunta)
_Campo_: sin término de arte: el mecanismo tiene nombre (interrupt, LangGraph) y la pregunta misma no

**Supuesto**:
Decisión que el dueño toma sobre lo que ni el pedido ni el conocimiento resuelven pero no cambia la definición, y deja escrita en su respuesta. No va al humano.
_Avoid_: pregunta para el humano
_Campo_: sin término de arte

**Supuesto de entrega**:
Duda sobre el comportamiento de una entrega de especificación que el rol resuelve solo y deja escrita, sin escalar: una fila `{role, text}` de `state["assumptions"]`, de a lo sumo 240 caracteres y sin salto de línea (`assumption_text`, agregada por `add_assumptions`). El cuerpo del pull request la muestra como línea `Assumption: <texto>`.
_Avoid_: Supuesto
_Campo_: sin término de arte

**Decisión del humano**:
Lo que el humano responde a un escalado: todo lo que comenta en el issue después del último aviso del sistema. Entra al documento de tarea, la lee todo rol y no se vuelve a preguntar: vale para toda la tarea y pesa sobre lo que contradiga.
_Avoid_: respuesta, comentario
_Campo_: sin término de arte

**Handoff**:
El bloque "Para el siguiente rol" con que cierra cada sección.
_Campo_: handoff — de OpenAI (primero Swarm, después el Agents SDK), hoy vocabulario compartido con AutoGen y langgraph-swarm. Allá es la transferencia de control a otro agente; acá es el bloque de texto que se le deja al que sigue

### Cómo se entrega y se revisa

**Puerta de entrega**:
Lo que el sistema mira cuando un Developer entrega, antes de que la entrega cuente: que haya commit, que el árbol esté limpio y que los chequeos del producto pasen. Si algo falta, rechaza la entrega con el motivo dentro del mismo turno, como mucho dos veces; después la deja pasar con el resultado de los chequeos escrito por el sistema en la sección del Developer. Un rechazo de la puerta no es devolución ni fallo de rol. Si el producto declara `delivery_checks`, la puerta corre sólo ese nivel rápido (con formas afectadas si las hay) y el resto corre una vez por tarea (*Chequeo completo de la tarea*). Un chequeo rojo que no agotó su tiempo se reintenta una sola vez dentro de la misma llamada, antes de rechazar; si pasa al reintento es un Flake y la entrega pasa (ADR-0066). La puerta registra, por chequeo, la forma que corrió y su causa cerrada en `RoleRun.forms` (como mucho 50 entradas por intento, las de la última invocación que corrió chequeos): `none`, `fallback_glob`, `stack_file`, `paths_unknown`, `no_affected_form`, `stuck_full`, `script_empty`, `script_refused` y `affected_red`; las dos de script (salidas 8 y 9) son convención de este repo y en otro producto cualquier otra salida da `affected_red`.
Si la corrida da `presubmit.check_timeout` (un chequeo agotó su tiempo sin ningún test rojo) la puerta no rechaza ni gasta un rechazo: deja pasar la entrega con una línea `timeout_line` por chequeo bajo `### Checks`, marcada como no verificada, y `RoleRun.timeouts` guarda esos hechos (tope `capped_timeouts`) solo para la cabeza que la puerta chequeó en esa llamada. Un rojo real gana sobre un timeout. Cada fila que registra `duration_s` registra también `workers`, y se lee solo con `workers_of`: un pase reutilizado vuelve con workers desconocidos. Al almacén de resultados entran solo las filas donde `presubmit.storable` es verdadero; una fila con timeout nunca se guarda ni se muestra como pase.
En el código se llama `Presubmit`, el port, y `CheckoutPresubmit`, la implementación sobre el checkout de un Developer.
_Avoid_: gate, validación, hook (el mecanismo, no el concepto)
_Campo_: presubmit check — Software Engineering at Google, cap. 20: "an analysis that blocks committing a pending code change". required status check en GitHub, gated commit en Azure DevOps, admission control (validating, no mutating) en Kubernetes

**Alcance de revisión**:
Lo que cubre una pasada del revisor sobre una cabeza que avanzó desde la última aprobada, y lo decide una sola función pura, `landing.review_scope`, desde la cadena de primer padre de la punta aceptada a la cabeza (ADR-0089). Tiene tres valores. `carried`: el merge del upstream fue limpio y no hay commits propios después, la aprobación avanza sin revisión. `resolution`: hay una resolución de merge o commits propios después del primer merge, el revisor recibe solo ese texto (el remerge-diff de cada merge más el diff de los posteriores) y su veredicto cubre solo eso. `full`: todo lo demás, con la causa que lo dio (`first`, `no_merge`, `rewritten`, `own_before_merge`, `foreign_merge`, `unreadable`, `no_remerge_diff`, `over_cap`, `renumber`). `carried` tiene además la causa `regenerated` (GH-976): lo único que avanzó es un merge limpio, merges cuya resolución cae entera bajo `docs.paths`, y commits de un padre de tipo `regeneration` (un commit del sistema registrado en `reintegrations[*].regeneration`, con todos sus paths bajo `docs.paths`). Cada paso de la cadena lleva su `paths` y su tipo (`upstream_merge`, `own_commit`, `foreign_merge`, `regeneration`); un paso con texto y sin paths nunca está cubierto, y `docs` se lee en la base de la tarea. Cada pasada deja una fila en `review_scopes` (`{unit, head, base, scope, cause, at}`), que escribe solo `landing.scope_patch` en el mismo patch que mueve `reviewed_head`; nada decide a partir de ella.
En el código se llama `ReviewScope` y `ScopeCause`, el veredicto `ScopeVerdict`, y `RESOLUTION_LINES_MAX` el tope del texto.
_Avoid_: acarreo (el valor `carried` es un alcance, no el concepto), revisión parcial

**Conjunto de verificadores**:
Los verificadores de solo lectura de la cabeza integrada que aplican a la tarea (`full_checks`, `copy_review`, `final_validation`, `qa_performance`), que arrancan juntos en el nodo `verify` sobre la misma cabeza; `deliver` espera a todos. Una devolución lleva los hallazgos de todos los que devolvieron (`returned_by` el primero en orden fijo, `returned_with` los demás), un hermano que escala conserva los deltas de los demás, y los archivos de capacidad que aprobó `final_validation` se commitean una sola vez al final (`pending_close_docs`), solo si ninguno devolvió (ADR-0084).
En el código se llama `verify` (`application/verifiers.py`) y `rules.combined_return`.

**Chequeo completo de la tarea**:
La corrida de todos los `checks` del producto, sin forma afectada, una sola vez sobre la cabeza integrada y antes de abrir el pull request, para un producto que declara `delivery_checks` (ADR-0064). La hace el sistema, sin rol ni costo de modelo, en el checkout de la tarea, que exige limpio y deja limpio. Una corrida roja reabre la integración con una fila por chequeo fallido; una verde la asienta. La entrega empuja sólo con una corrida pasada de esta cabeza (o de una que difiere sólo en el documento de la tarea): sin ella no empuja y vuelve a correr. Si el producto declara `ci:`, el chequeo completo es el CI de GitHub sobre la cabeza integrada (ref `agentic-ci/<id>`) y no corre `checks` en local; si el CI no se puede usar (el push falló sin remedio, es decir una negativa permanente, o un fallo desconocido o transitorio que agotó sus reintentos (ADR-0080, adenda GH-487); ninguna corrida empezó, un job no arrancó, `gh` ilegible), la tarea escala con clase `ci`: no corre `checks` en local, no escribe registro ni devuelve la tarea, y al reanudar vuelve a entrar al nodo sobre la misma cabeza (ADR-0064, adenda GH-376 y GH-462). Una cabeza empujada cuyas corridas vivas son todas una *Corrida fantasma* se juzga con el mismo despacho, y si la corrida fresca despachada también es un fantasma, la tarea escala con clase `ci` y causa `ghost_run`, con los ids de las corridas (ADR-0080, adenda GH-601). Con `ci_dispatch`, una cabeza que toca `.github/` se publica antes de cada despacho en `refs/agentic-ci-dispatch/<id>` (nunca bajo `refs/heads/`) y esa ref sólo la borra el barrido; una corrida despachada cuyos jobs fallidos cayeron en `Set up job` o en el checkout es `checkout_failed`: CI no usable, escala con clase `ci` y nunca se cobra al Developer (ADR-0080, adenda GH-504). Sólo una cabeza que toca `.github/` en un producto sin `ci_dispatch` corre el nivel local (`ci_fallback: untrusted`). Una cabeza de confianza cuyos pushes no reciben corrida ni tras el republish (una rama anterior al disparador `agentic-ci/**`) se juzga con el mismo despacho cuando el upstream traído declara `ci_dispatch`; los nombres de `ci:` se leen en esa misma revisión y el registro lleva `dispatch_cause: no_run` y `stack_at` sin que nada decida con ellos (ADR-0080, adenda GH-531). Si en esa corrida un chequeo agota su tiempo y el stack lo mapea (`ci_covers`) a un job de CI, la fila queda diferida: no es un fallo ni un pase, el registro lo anota en `deferred`, no devuelve la tarea ni asienta hallazgos, y el merge exige que ese job esté verde en la cabeza del pull request (ADR-0064, adenda GH-453). Con `ci:`, la revisión de la unidad final puede haber empujado ya esa cabeza: ver *Empuje especulativo* (ADR-0080, adenda GH-465).
Corre dentro del conjunto de verificadores: solo y primero cuando no espera nada lento, junto con los demás cuando espera el veredicto del CI (ADR-0084). En el código se llama `full_checks`, el verificador y el registro del frontmatter.
Para un producto que declara `ci:`, la puerta de merge no corre la suite en la máquina del dueño: si ningún pase registrado cubre la cabeza sobre el master actual, pide a GitHub una corrida fresca de la cabeza fusionada con ese master (`merge_ci`) y su veredicto decide (ADR-0080, adenda GH-463). Un par que terminó `no_verdict` sobre el master actual se relee antes de rechazar `ci_no_verdict`: una corrida que terminó después de la gracia decide (ADR-0080, adenda GH-552). La relectura escribe después de leer y solo si es terminal (GH-564): un verde o un rojo decide, un `timed_out` o `unreachable` estampa `reread_at` y `reread_state` y gasta la relectura, y una corrida todavía en curso no escribe nada y la puerta espera (`ci_wait`). Una corrida viva sobre la cabeza nunca se clasifica `no_run`.
Si al construir ese par git encuentra un conflicto, queda registrado como hecho de esa cabeza y ese master (`merge_conflict`) y gana sobre el `mergeable` de GitHub: `UNKNOWN` es no leído, nunca limpio; la ronda siguiente rechaza `merge_conflict` y el aterrizaje lo resuelve, sin contador (ADR-0080, adenda GH-492).
_Avoid_: suite final, gate completo

**Corrida superada o cancelada**:
Una corrida de GitHub Actions cuyo rojo no dice nada del código. Superada: la cabeza tiene otra corrida con run id mayor (comparado como entero) y un check del mismo nombre completo (la expansión de matriz o la forma truncada tal como vino, no el nombre declarado), sea cual sea su conclusión; su check nunca decide, porque el veredicto de una cabeza es la última corrida de cada nombre (ADR-0080, adenda GH-606). Con el mismo run id (un re-run) gana el `started_at` mayor. Cancelada: su check suite terminó `CANCELLED` (su run id está en las suites que el adaptador leyó así); nunca desplaza a una anterior ya decidida, y si es lo único que tiene un nombre, el nombre queda pendiente y sus checks van en `cancelled`. Ambas las define código puro con datos estructurados (nunca logs ni prosa); un check cuyo run id no se lee no se descarta ni descarta a otro. Un rojo de una corrida superada o cancelada nunca es una devolución, una fila de hallazgo, un registro `full_checks` fallido ni un `merge_ci` rojo ni sale en la evidencia de `Auto-merge refused`: se espera la corrida más nueva, se reintenta una sola vez por cabeza (`ci_cancel_rerun`, un hecho, no una lista) o se escala con clase `ci`. El aterrizaje y la lectura de la base la leen como pendiente, nunca como roja.
En el código se llama `ci.current_runs`, `ci.cancelled_run`, `CiVerdict.cancelled`, el estado `cancelled` de `FullTierVerdict` y el reintento, `ci_cancel_rerun`.
_Avoid_: corrida roja, fallo de CI (una corrida cancelada no falló)

**Corrida fantasma**:
Una corrida de GitHub Actions en cola, sin ningún job, durante `check_timeout_s`, contado con el reloj de esta máquina desde la primera lectura que la vio así; nunca se compara con un instante de GitHub. Deja de serlo apenas una lectura la muestra con jobs o fuera de la cola, y una lectura ilegible no cambia nada. Sólo cuenta el estado de suite `QUEUED`. GitHub a veces la deja así para siempre y no se puede cancelar; sin este hecho, `full_checks` no la distingue de una corrida viva que todavía no reportó.
En el código se llama `GhostWatch` (`domain/ci.py`: `observe_report`, `observe_dispatched`, `ghosts`, `maturing`), con el campo `CiReport.queued_empty_runs` y la lectura `Tracker.watched_branch_ci`. `full_checks` despacha el workflow `ci_dispatch` del upstream cuando toda corrida viva del head empujado es una corrida fantasma, y registra `ci_ghost_dispatch` (`head`, `ghost_run_ids`, `dispatched_at`, `escalated`) y `dispatch_cause: ghost`; una página cortada de suites (`hasNextPage`) nunca crea una corrida fantasma.
_Avoid_: corrida colgada, varada, huérfana
_Campo_: sin término de arte

**Empuje especulativo**:
El push de la cabeza de la unidad final (la integración, o la subtarea única) a `agentic-ci/<id>` que hace su revisión antes de lanzar al Tech Lead, para que el CI corra mientras él lee. Sólo en un producto que declara `ci:` y `delivery_checks`, con una cabeza confiable, sin pull request y sin escalado. No salta ningún chequeo: el veredicto sigue siendo el de `ci.full_tier_verdict` y `full_checks` lo consume sólo si la cabeza aprobada es el mismo sha; si no, o si la corrida se canceló o nunca apareció, publica y espera como siempre. Una devolución descarta el registro. El push se reintenta con la misma regla que todo paso de git del camino del CI y, si aun así falla, sólo deja una línea en el log (ADR-0080, adenda GH-487). El estado guarda el hecho del push (`ci_speculation: {head, pushed_at}`), nunca un veredicto, y el registro `full_checks` gana `speculative: true` cuando consumió esa corrida (ADR-0080, adenda GH-465).
En el código se llama `speculation` (`domain/speculation.py`: `push_due`, `consumable`, `event_lost`) y `ci_speculation`.
_Avoid_: corrida local especulativa (no existe: sólo corre GitHub), caché de CI (se reutiliza por sha, no por contenido)

**Chequeo exigido por el plan**:
Un nombre de chequeo del CI que los criterios de hecho del issue necesitan en verde sobre la cabeza del pull request. Lo declara el plan (`ci_required`) y es distinto del `ci` del stack. Es condición necesaria de un merge, nunca suficiente: un CI verde que cubre sólo chequeos exigidos por el plan no decide el merge, lo deciden los chequeos locales (ADR-0045, adenda GH-371).
En el código se llama `ci_required`, `ci_plan_only` y `ci_gate_names`. El nombre es el de una corrida de chequeo del CI o el id de un job de matriz, que nombra todas sus expansiones: `pytest` vale por `pytest (areas-1, tests/…)` y por las demás (GH-535, que reemplaza la lectura de GH-485). Ya al escribir el plan, `plan_check_for` rechaza un nombre que los workflows de la base de la tarea prueban que no es de una corrida (el id de un job con otro `name:` literal; el id de un job de matriz sólo si su `name:` literal es otro), salvo que la tarea toque ese workflow; lo lee el módulo puro `domain/ci_workflow.py` (`check_run_names`) y la razón nombra el job y el nombre que sí lleva la corrida. Todo lo indecidible (`uses:`, un `name:` con `${{`, YAML ilegible) pasa y queda al chequeo en tiempo de ejecución.
_Avoid_: chequeo declarado (eso es el `ci` del stack), criterio de CI

**Ruta exigida por el plan**:
Una ruta que los criterios de hecho del issue necesitan cambiada: el diff integrado toca al menos una de las que el plan declara (`required_paths`), o la revisión de la unidad revisada agrega una fila bloqueante del sistema. El plan no puede exigir una ruta que el sistema nunca versiona (`rules.unstageable`). Después de una decisión del humano, la revisión de la unidad revisada puede mover o quitar rutas, nunca agregar: cita la última decisión sin usar y la transcribe, y el registro (`required_paths_revisions`) guarda la lista que revisó (`revises`). La lista vigente es la de la última revisión cuyo `revises` es igual a la del plan; si no hay, la del plan. El texto del plan no se reescribe.
En el código se llama `required_paths`, `forbidden_paths`, `path_revision` y `required_paths_in_force`.
_Avoid_: ruta obligatoria del issue, criterio de archivo

**Nombre de chequeo sin corrida**:
Un nombre exigido (del plan o del `ci` del stack) que ninguna corrida de chequeo de la cabeza lleva mientras todas las corridas de workflow de esa cabeza están `completed`. Es un defecto de planificación, no un CI lento ni un fallo del Developer: no escribe registro `full_checks`, no abre fila de devolución ni suma contador. Lo decide una sola función pura, `ci.unreported(report, names, confirmed)`, que sólo habla cuando `report.runs_completed` es `True` y el llamador confirma: dos lecturas completas iguales en el nivel completo, `ci_waited_s >= 2 * CI_POLL_S` en la puerta de merge y el aterrizaje. Cualquier estado desconocido es espera. El nivel completo escala con la clase `ci` y la causa `unknown_names`; la puerta de merge rechaza con `ci_unknown_names`, el aterrizaje escala una vez por (cabeza, nombres) sin gastar presupuesto, y la revisión y la línea del poller dicen «no es un nombre de chequeo de esta cabeza» en vez de `pending`. La coincidencia es exacta primero; si ninguna corrida lleva el nombre exacto, es una expansión de matriz `<nombre> (<valores>)`; GitHub puede truncarla a `<nombre> (<valores>...` (o `…`) sin el paréntesis de cierre, y esa forma también cuenta (GH-556). Una corrida pertenece a un solo nombre. Un nombre que sólo coincidió por expansión nunca está en verde mientras `report.runs_completed` no sea `True`.
En el código se llama `ci.unreported`, `unknown_names` y `ci_unknown_names`.
_Avoid_: chequeo pendiente (un nombre que nadie reporta no está pendiente), fallo de CI

**Verificación declarada**:
Una corrida larga que el producto declara en `verifications` de su stack (`{command, wall_s}`) y que el Developer pide a la herramienta `run_check` por su nombre, porque dura más que un paso en primer plano. El sistema la corre hasta su tope (`wall_s`, nunca sobre el techo `verification_wall_max_s` que fija el dueño: un valor mayor se rechaza en el arranque, jamás se recorta) y le devuelve el exit code y el log. Dentro de ella, **`not_ready`** es el resultado de una corrida que salió con el código que el producto declara en `not_ready_exit` (por convención 75): se reintenta una vez, y si la carga de la máquina estaba saturada en los dos intentos es `unverified`. Ni `not_ready` ni `unverified` son un fallo del código: nunca entran en `flakes`, nunca abren un issue de flakiness ni cuentan como devolución. Un producto sin `verifications` se comporta como antes. Ver ADR-0065, adenda de 2026-10-31.
_Avoid_: job en background (el modelo no tiene uno: la herramienta espera), chequeo largo (un chequeo es lo que corre la puerta), flake (un `not_ready` no es uno)
_Campo_: long-running verification / readiness probe — EX_TEMPFAIL (75) como convención de «reintentar más tarde»

**Presupuesto de tamaño** (`size_budget`):
Cuánto código escrito a mano admite un pull request: como mucho 15 archivos que no sean tests y 400 líneas agregadas que no sean tests, más un tope propio de 600 líneas agregadas de tests; los generados (lockfiles, `docs.paths` y `generated:` del stack, leídos del commit base) nunca cuentan, y documentación, ADRs, README y prompts sí. Los números viven solo en `size_budget`; `rules.estimate_fits` es la única puerta y la línea de 150 USD queda como chequeo secundario. Mientras no haya 10 tareas con plan y medida, lo declarado a mano se juzga por 1,5. Al entregar el sistema mide el diff y guarda `planned_size` y `actual_size`. Un plan anterior, sin campos de tamaño, se juzga con la línea de costo y 40 archivos. Ver ADR-0093.
_Avoid_: límite de archivos, tope de tamaño

**Presupuesto de chequeo**:
Los segundos que un producto declara para un chequeo suyo. Se compara una sola vez, en el *Chequeo completo de la tarea*, contra la duración de la fila que decidió el veredicto de ese chequeo (la del reintento verde si fue un Flake; un pase reutilizado cuenta con la duración guardada; un chequeo que agotó su tiempo nunca se compara), y nunca en la puerta de entrega, la de merge ni el aterrizaje. Si un chequeo lo pasa, el sistema escribe el exceso en el registro del chequeo completo; no devuelve ni bloquea nada, y no es una fila de la tabla de hallazgos. Un producto sin presupuestos se comporta como antes.
En el código se llama `check_budgets`, la clave del stack, y `over_budget`, el campo del registro `full_checks`.
_Avoid_: límite de tiempo (el *timeout* de un chequeo corta una corrida; el presupuesto sólo mide), presupuesto por nivel (el tiempo de pared de un nivel no es la suma de sus chequeos)
_Campo_: performance budget — web.dev y Lighthouse CI, un tope declarado que una corrida mide; acá el tope es del tiempo de un chequeo de la suite

**Presupuesto de la cuenta de GitHub**:
Lo que le queda a una cuenta de GitHub para pedir, por cuenta (el host más un hash del token) y nunca por producto. Tiene tres recursos, `core`, `graphql` y `search`, y de cada uno se conoce lo que queda (*remaining*) y cuándo se repone (*reset*). Se lee de `gh api rate_limit` o de los encabezados `x-ratelimit-*` de una respuesta con `budget_from`, y vale 60 s desde esa lectura. Con él, `can_start` decide si una entrega empieza o espera: espera hasta el último de los *resets* de los recursos que alcanzan menos de lo que la entrega necesita (`Wait`). Un presupuesto desconocido o vencido deja empezar a la entrega, así que el presupuesto es sólo un aviso y nunca frena por sí solo.
En el código se llama `Budget`, el valor que `budget_from` lee, y `Wait`, la espera que `can_start` devuelve.
Se guarda con `BudgetStore`, el port, que implementa `FilesystemBudgetStore` en `$XDG_CACHE_HOME/agentic/github/budget/github.com-<16 hex>.json` (directorio 0700, archivos 0600, un `flock` por cuenta con espera acotada), y `AccountKeys` saca la clave de la cuenta; como máximo se lee un `gh api rate_limit` por cuenta por minuto.
_Avoid_: límite de la cuenta (`account_limit`), Presupuesto de tamaño, Presupuesto de chequeo, cuota
_Campo_: rate limit — GitHub REST/GraphQL

**Línea del presupuesto GraphQL**:
Lo que el poller dice al final de cada ronda (`agentic: poll: ...`) y exporta como el span `agentic.gh.budget`: los puntos GraphQL de la ronda y las llamadas a `gh` por tipo. Los puntos de la ronda son de la cuenta entera (todo proceso de la máquina mueve `used`) y sólo se miden dentro de una misma ventana de *reset*; fuera de ella son `Unmeasured`, nunca 0. Las llamadas son por proceso: lanzamientos de `gh`, por `GhCallKind`, no pedidos a GitHub (un lanzamiento puede no hacer ninguno o varios). Los hijos informan sus propias llamadas bajo el consumidor `run`: en `run`/`resume` el span de la tarea lleva los lanzamientos hasta el fin de la corrida del grafo (los posteriores y una salida por `BaseException` no se cuentan); en `merge`/`land` la cuenta cubre el comando entero, como un span raíz `agentic.gh.budget` que no se exporta si todas las cuentas son 0. Los puntos estimados del *fixture* son un modelo del lado del test, nunca una medición.
Señales: el span `agentic.gh.budget` con `agentic.gh.consumer` (`poller` o `run`), `agentic.gh.calls` (una cadena `tipo=n` por tipo), `agentic.gh.graphql.remaining` y `agentic.gh.round_points` (estos dos se omiten cuando no se conocen), más `agentic.gh.consumer` y `agentic.gh.calls` en el span de la tarea. El volumen es una traza raíz por ronda del poller, más a lo sumo una por hijo `merge` o `land` que lanzó `gh`. Antes de terminar, el poller al detenerse y esos hijos vacían el exportador con un tope (`_STOP_FLUSH_CAP_S`, 5 s).
En el código se llama `gh_budget` (el módulo `adapters/otel/telemetry.py` lo implementa), `finish_invocation(calls=...)`, `_poll_budget_wiring` (conecta el poller) y `_bounded_flush` (el vaciado acotado).
_Avoid_: métrica del presupuesto (no hay medidores, ADR-0037), puntos de la tarea
_Campo_: rate limit — GitHub GraphQL

**Resultado reutilizable**:
El resultado de un chequeo que pasó, guardado bajo el nombre del chequeo, su comando exacto, el árbol (`HEAD^{tree}`) de un checkout limpio sobre el que corrió y una huella de su entorno (comandos de setup, versión de stage0, presupuesto). Cualquier puerta, de entrega, de merge o de aterrizaje, que pida el mismo chequeo con la misma clave toma ese pase en vez de correrlo de nuevo. Sólo se guardan pases, sobre árbol limpio, sin que el entorno haya derivado desde el setup, y valen 24 h; un fallo nunca se reutiliza, porque puede ser flaky. Lo firma un secreto de la máquina: una entrada sin firma válida es como si no existiera. Una fila de reintento (`rerun: true`) nunca se guarda: el primer intento falló, así que de ese chequeo no queda nada.
En el código se llama `check_key` y `env_drifted` (dominio, `domain/check_results.py`), `CheckResults`, el port, y `FilesystemCheckResults`, el almacén; una fila reutilizada lleva `reused: true`.
_Avoid_: caché de chequeos (un resultado no se invalida por tiempo sino por contenido), memoización
_Campo_: content-addressable build cache — Bazel remote cache, Nix; acá la acción es un chequeo y su entrada, el árbol de código más el entorno

**Flake**:
Un chequeo que falló y pasó al reintentar sobre la misma cabeza, dentro de la misma llamada de una puerta (ADR-0066, ADR-0085). El reintento corre solo los tests que fallaron (la forma `rerun_checks`) en la puerta de entrega, la de merge y el chequeo completo, y solo si `failed_ids` los encontró todos (`ids_complete`); si no, o si la forma queda roja sin resolver, corre una vez el comando entero. La forma puede llevar `{failed_ids}`, que el sistema rellena con los ids que `failed_ids` leyó, cada uno entre comillas de shell; un id que el sistema no puede insertar con seguridad hace que corra el comando entero. La puerta lo deja pasar, y queda registrado en `flakes` con el chequeo, la cabeza, la puerta, la fecha `at` (ISO UTC, que pone la aplicación) y los ids de las pruebas que fallaron la primera vez, que son los que `failed_ids` leyó con el patrón `test_id` del producto; el *Bloque de flakes del CI* aporta registros del mismo tipo. Solo se abre o comenta un issue en el merge, nunca dentro de un intento del Developer, y únicamente cuando una clave `(chequeo, test)` llega a `flake_issue_tasks` tareas distintas dentro de `flake_issue_days` días; por debajo del umbral no hay ninguna llamada al tracker. Registrarlo nunca cambia, demora ni rechaza una entrega o un merge. Un chequeo que agotó su tiempo no se reintenta y nunca es un Flake; uno que falla dos veces es un fallo, con la salida del reintento.
En el código se llama `flake_verdict`, `rerun_command`, `rerun_resolved` y `check_runs` (dominio, `domain/presubmit.py`), `FlakeRecord` con su reductor `add_flakes` (`domain/task.py`), `flake_key` y `keys_over_threshold` (`domain/landing.py`) y `file_task_flakes` (`application/landing_flakes.py`); una fila de reintento lleva `rerun: true`.
_Avoid_: test intermitente
_Campo_: flaky test — Software Engineering at Google, cap. 11; retries de Playwright y `pytest-rerunfailures`, que reintentan pero no registran la cabeza


**Bloque de flakes del CI**:
La línea `agentic-flakes: {"v":1,"check":"<nombre>","tests":["<id>",...]}` que un job de CI imprime con los tests que su propio reintento encontró flaky (ADR-0085). Es evidencia de la cabeza bajo prueba, no un veredicto: el chequeo completo (en su camino de CI) y la puerta de merge lo leen de los jobs de `ci:` solo si el reporte de CI es de la cabeza que juzgan, y de él salen únicamente `FlakeRecord`. Gana el último bloque por (job, chequeo); un chequeo que el stack del commit base no declara, un id largo o con salto de línea, comilla invertida, `<!--`, `-->` o `{{`, y una línea malformada se descartan; un bloque ausente o ilegible no registra nada y no cambia ningún veredicto.
En el código se llama `FLAKE_BLOCK_PREFIX`, `CiFlakeBlock`, `clean_flake_ids` y `parse_flake_blocks` (dominio, `domain/ci.py`; `scripts/ci_flakes.py` escribe el bloque con la misma limpieza), `CiLogs.flake_block` con `GhCiLogs` (`adapters/github/ci_logs.py`) y `ci_flakes.block_records` (`application/ci_flakes.py`).
_Avoid_: reporte de flakes
_Campo_: sin término de arte; lo más cerca es el reporte de tests flaky que algunas CI publican (JUnit con reintentos), que acá es una línea de log sin autoridad

**Nota al tracker**:
Una escritura informativa a GitHub (un comentario, una etiqueta que se quita o una que se pone) cuyo fallo no termina la corrida (GH-389). Si la llamada falla después de los reintentos de `gh`, no lanza: devuelve el fallo, el sistema lo registra en `tracker_failures` del documento de la tarea y la corrida sigue. El registro es una fila `{target, cls, at}` con `target` `comment`, `label` o `issue` y una clase cerrada (`timed_out`, `unreachable`, `transient`, `rate_limited`, `refused`) que sale del tipo del error, nunca de lo que `gh` imprimió; una fila por `(target, cls)` y diez como máximo. Un `gh` que no está instalado no es una Nota: la corrida falla como siempre. El aviso de escalado, el split, el discard, el solo-tracker, el comentario de listo para revisión, el push y la creación del PR nunca son una Nota: siguen fallando el paso.
En el código se llama `Tracker.note`, `Tracker.drop_label` y `Tracker.put_label` (puerto), `TrackerFailure` y su reductor `add_tracker_failures` (dominio, `domain/task.py`). El llamador `format_issue` (el issue propio de un rechazo de formato) abre por `Tracker.open_issue`, que no reintenta en `gh`: una apertura que falla queda con `target` `issue` y un comentario sobre un issue que ya existe que falla, con `target` `comment`.
_Avoid_: comentario opcional, best effort suelto (la lista de llamadores es cerrada: `merge`, `poll` (`Retakes spent:`, el aviso de las 12 h del límite de GitHub y la Nota de la retención de formato), `refusal_note`, `resume`, `stack_hold`, `format_issue` y `format_hold`)
_Campo_: best-effort notification; la contraparte de un *fire-and-forget* con registro del fallo

**Turno de escritura**:
El turno que una escritura a GitHub pide antes de lanzar `gh` para que las escrituras de toda la máquina queden a 1 s una de otra (`_SPACING_S`, GH-1083, ADR-0107). El estado es un solo archivo, `WRITE_TURN_FILE` (`write-turn`) bajo `Configuration.github_dir`, que guarda el último turno reservado (`last_slot`) como segundos de época; lo nombra un solo lugar, `composition.write_access`. El archivo se toma con `flock` y el candado nunca se sostiene mientras se duerme ni mientras corre `gh`. Qué es una escritura lo decide `is_write(args)` (por verbo, método HTTP y documento de la consulta; lo que no puede leer es una escritura) o el propio llamador con `write=` en `run_gh`, que manda sobre `is_write` (el tablero pasa su bandera). Una lectura no toma turno. Cada intento de `run_gh` toma un turno nuevo, también un reintento.
El turno de la escritura es `write_slot(last_slot, now, spacing, cap)`, es decir `max(last_slot + 1 s, now)`, y `last_slot_of` lee lo que hay en el archivo (vacío, cortado, no numérico, negativo, no finito o más de 900 s adelante de `now` cuenta como ningún turno). Un turno concedido escribe su turno reservado en cada ocasión, aunque la espera sea cero; uno rechazado no escribe nada; uno parado conserva su reserva, porque el turno ya quedó escrito antes de esperar. Un turno de espera cero se concede aunque la bandera de parada esté puesta.
El tope de espera es `min(cap_s, lo que le queda a la llamada)`: 900 s (`GH_RATE_WAIT_MAX_S`) en todo menos en los hijos de `merge` y `land`, que tienen 60 s (`GH_EXEMPT_WAIT_MAX_S`); en ese tope entran las esperas de turno y las de reintento de una misma llamada. Una espera más allá del tope se rechaza sin dormir. Un turno rechazado o parado escribe una línea, `agentic: gh <llamada> write turn refused: over the <N> s bound` o `... the wait was stopped`, y lanza `TrackerTurnRefused`; `gh` nunca se lanza y no queda nada en GitHub. Un turno concedido con espera dice `agentic: gh <llamada> waiting <N> s for its write turn`. Ninguna línea trae lo que `gh` imprimió.
`TrackerTurnRefused` es un `TrackerTransient`, y se lee como transitorio: `Tracker.note` lo devuelve como fallo `transient` en `tracker_failures`, `deliver` lo lee como `delivery_transient` y el tablero termina su escritura (`agentic: board: write stopped: <mensaje>`) sin partir el lote. Un `merge` con el turno rechazado no es `MergeCallFailed("gh_unreadable")`: no se intentó. El caso de uso retira `auto_merge_head`, no cuenta nada, no comenta y dice que el turno fue rechazado, que nada se mergeó y que la ronda siguiente reintenta (`stopped`, `turn_refused`).
Sin `access.gate` (`None`) toda llamada va como antes. `GhInbox`, `label_timeline` y `backfill_gh_read` aún no reciben el gate.
Costo: la espera de una escritura crece con las escrituras ya reservadas en la máquina, 1 s cada una; el tablero toma unos ⌈N/20⌉ turnos por ronda para N tarjetas cambiadas.
En el código se llaman `WriteGate` y `Turn` (`domain/github_access.py`), `GithubAccess.gate`, `FilesystemWriteGate` (`adapters/filesystem/write_gate.py`) y `TrackerTurnRefused` (`application/ports.py`). Es un término de Proceso.
_Avoid_: cola de escrituras, rate limit propio (el límite de GitHub es otro: Pausa por límite de GitHub), semáforo
_Campo_: client-side write throttling — la contraparte de un *rate limiter* del lado del cliente; el turno es el *ticket* de un *ticket lock* con tope de espera

**Nota de rechazo**:
El comentario `Auto-merge refused:` que el poller deja en el hilo del issue (GH-885, GH-895) cuando un pull request entregado se negó por una de las cuatro razones de `POLLER_NOTED` (`perf_unverified`, `criteria_unreadable`, `criteria_over_cap`, `stack_base_orphaned`), todas de una persona; `thread_unread` (el hilo no se pudo leer) no se comenta: no es de una persona y el aterrizaje espera. Lo dice para la Cabeza y para un pull request que espera y es de una persona, y solo si la ronda no está retenida ni es `dry_run` y la tarea no está en trabajo (`at_work`: un hijo vivo o un lock). Las palabras salen de `note_refusal` (`application/refusal_note.py`); la frase de cierre, solo de `closing_for` sobre el paso que devuelve `landing_plan.step_for` con el `turn` de la propia fila. El poller no arma texto propio, nunca publica una línea `Landing:` y no anuncia el paso. Bajo `verdict_sync_due` el comentario no lleva cierre.
El hilo del issue es la memoria; `refusal_noted` (`{head, reason, at}`, escrito con `record_closure`) solo ahorra la lectura. El poller compara el par (head de `facts.pr_head` por `rules.same_commit`, razón por igualdad) con el registro: si coincide, cero llamadas. Si difiere lee el hilo una vez con `read_comments`; si `said` (cualquier comentario anterior para ese head y esa razón, sin importar cuándo) no comenta, y si no, llama a `note_refusal`. Escribe el registro solo tras un comentario hecho o un salto por `said`. Si la lectura falla, dice `refusal note unread` y no hace nada más; si el comentario falla, el fallo va a `tracker_failures` desde una carga fresca de `ports.documents.load` y no se escribe registro. Ambos se reintentan en la ronda siguiente (como mucho una lectura y un comentario por pull request de persona y ronda). Si `record_closure` falla, la ronda sigue y la siguiente reintenta.
`said` y el verbo de merge no tienen la misma regla, a propósito: el poller salta ante cualquier comentario previo del par; el verbo solo mira el último `Auto-merge refused:` y vuelve a comentar tras otra negativa sobre el mismo head (razones A, B, A: dos comentarios y tres registros). Un comentario borrado no se repone para un par ya registrado.
Costo: cero llamadas mientras el par no cambia; una ráfaga única en la primera ronda tras el despliegue, lineal en los pull requests de personas con una de las cuatro razones; después, una lectura por par cambiado y, como mucho, un comentario del poller por razón y head.
En el código se llaman `POLLER_NOTED`, `note_refusal`, `said`, `read_comments` (`application/refusal_note.py`), `refusal_noted_record` (`domain/task.py`) y el bloque `refuse` de `gather_merges` en `poll.py`.
_Avoid_: aviso de rechazo, notificación, recordatorio
_Campo_: idempotent notification keyed by state; el registro es una caché, no la fuente de verdad

**Ganancia inerte del master**:
Lo que el master ganó desde que corrió un pase registrado, cuando ningún camino de esa ganancia puede cambiar el resultado de los chequeos: todos coinciden con un glob que el producto declara en `merge_inert` (leído de la cabeza del PR) y ninguno cae en el conjunto nunca-inerte (`.agentic/stack.yaml`, `.agentic/**` salvo `.agentic/tasks/*.md`, `.github/**`, `CODING_STANDARDS.md`, manifiestos y locks). Si lo es, el pase sigue valiendo sobre el master nuevo y el merge no corre la suite; ante cualquier duda (diff ilegible, master que no es ancestro, ganancia vacía, stack ilegible) no lo es y se corre. El sistema no declara nada por defecto (ADR-0045, adenda GH-353).
En el código se llama `gain_inert` y `masters_covered` (dominio, `domain/master_gain.py`); la ganancia la lee `Workspace.gain_paths`.
_Avoid_: diff del master que no toca la tarea (la regla de solapamiento, que ADR-0045 rechaza), caché de merge
_Campo_: sin término de arte; lo más cerca es el path filtering de CI (`paths-ignore` en GitHub Actions), que mira los archivos de un cambio para saltar un trabajo, aunque acá la lista la declara el producto y la miran sólo los caminos que el master ganó

**Testigo del checkout**:
El comando con que un producto dice dónde vive el código que sus chequeos acaban de medir: la Puerta de entrega lo corre en el checkout del Developer, antes de los chequeos y dentro de la misma mirada (hay commit y el árbol está limpio), y exige que la última línea no vacía de su salida sea una ruta absoluta que, resuelta, caiga adentro de ese checkout. Lo declara el producto en su stack, es opcional, y un producto que no lo declara tiene la puerta de siempre, byte a byte. Afirma menos de lo que parece y eso está escrito: prueba que el testigo, corrido en el mismo checkout y con el mismo entorno que reciben los chequeos, resolvió adentro; no prueba nada sobre el proceso que corrió `pytest` un minuto antes. Rechaza una sola vez, con su propio contador: el presupuesto de rechazos de los chequeos no se toca. Un desacuerdo que la puerta dejó pasar queda igual escrito en la sección del Developer, que es lo único que cruza hacia el revisor.
En el código se llama `witness`, la clave del stack, y `witness_refusal`, el veredicto puro en `domain/presubmit.py`.
_Avoid_: sonda, probe, chequeo (un chequeo es lo que el producto declara bajo `checks`; éste no lo es y no lleva su métrica)
_Campo_: witness — de la verificación formal y del testing basado en propiedades, donde un testigo es la evidencia que exhibe una propiedad; acá es el comando que el producto declara para exhibirla

**Guarda de esquema**:
Lo que el sistema mira antes de que la llamada de un rol que ejecuta a la herramienta de entrega estructurada llegue al CLI: si `schemas.validate` la rechazaría, deniega dentro del mismo turno con las claves exactas que le faltan, para que el modelo no vuelva a emitir la misma forma inválida a ciegas (issue #88). Deniega como mucho una vez por corrida; agotada esa vez deja pasar la entrega inválida, que sigue el camino de siempre: fallo de rol de esquema, reintentado. No decide nada por su cuenta — la validez sigue siendo de `schemas.validate` — y no es la Puerta de entrega: esa mira el commit, el árbol y los chequeos del producto, y esta guarda no mira nada de eso.
En el código se llama `SchemaGuard`, el port, y `RoleSchemaGuard`, la implementación que lo envuelve; corre antes que la Puerta de entrega, en el mismo `PreToolUse` sobre la herramienta de entrega.
_Avoid_: validación (el mecanismo lo es; el concepto es el rechazo con reintento adentro del turno), presubmit (esa puerta es otra)
_Campo_: sin término de arte

**Puerta de arranque**:
Lo que el sistema mira antes de gastar un peso, cuando una corrida arranca: que el producto no esté en el repositorio desde el que corre el sistema, que el vocabulario de flags cargue y que el prompt de cada rol renderice. Cualquiera de las tres que falle corta ahí con el motivo, y cortar no cuesta nada. Un aviso no es un rechazo: un stage0 con cambios sin commitear se dice y la corrida sigue, porque la deja incomparable pero no equivocada.
En el código se llama `preflight`, y el rechazo por el repositorio propio lo pregunta también el composition root: el grafo se puede invocar sin pasar por la CLI.
_Avoid_: validación, preflight (el nombre en el código, no el concepto)
_Campo_: preflight check — de aviación, vía CI/CD (Helm y los operadores de Kubernetes lo usan así). El "preflight request" de CORS es otra cosa

**Revisión**:
Pase de Tech Lead sobre la entrega de una subtarea o de la pieza integrada, con hallazgos y un veredicto que se deriva de ellos: aprobada o devuelta. Una subtarea tiene tantas revisiones como pases recibió. El motivo de una revisión devuelta es el de la fila que la devolvió, sea del revisor o del sistema.
_Avoid_: review, code review (el nombre de la skill, no del pase)
_Campo_: code review — estándar

**Revisión incremental**:
Revisión que arranca del head revisado en el pase anterior, no de la base de la subtarea, y toma la devolución anterior como lo que hay que verificar. Toda revisión después de una devolución es incremental.
_Campo_: sin término de arte; GitHub lo ofrece sin nombrarlo, como "changes since your last review"

**Head revisado**:
El commit hasta donde llegó la última revisión de una subtarea. Se guarda como el id completo del commit; uno anterior puede estar abreviado, y se compara con `same_commit`, nunca por igualdad de texto. Un resume desde el documento que encuentra la rama de la tarea en un descendiente estricto del head revisado de la integración, sin pull request, toma los commits posteriores como un incremento y manda solo la integración de vuelta a una revisión incremental; una segunda vía (`reintegrate`, GH-408) acepta la rama de la tarea movida solo por merges de subtareas aprobadas en su head revisado, en la línea del primer padre, mientras otras subtareas están devueltas: la integración vuelve a `pending`, conserva su head revisado y depende de las subtareas no aprobadas (`rules.reintegrate_patch`); cualquier otro head movido se rechaza (`rules.integration_increment`).
_Campo_: sin término de arte

**Integración incremental**:
Traer cada subtarea a la rama de tarea apenas se aprueba, en vez de todas juntas al final. Lo hace el sistema, en su turno serializado después de cada terminación (ADR-0068). Un merge que no aplica no es un fallo: queda anotado para el integrador.
_Campo_: de la integración continua, de la que toma la idea (integrar seguido y chico) y no el mecanismo

**Invariante**:
Regla del plan que toda subtarea cumple, verificable sobre el diff de una sola. La propone el Tech Lead efímero desde lo que destapó la entrevista; Tech Lead la adopta en el plan o la rechaza con motivo. Llega al brief de cada Developer y la revisión la verifica como verifica el brief y las costuras. Es el único canal entre revisiones que funciona en la primera ola, porque está escrito antes de que nadie codee.
_Avoid_: regla, restricción, contrato
_Campo_: invariant — de Design by Contract (Meyer): una condición que se sostiene en todo momento. Allá es sobre una estructura de datos o un loop; acá es sobre un plan repartido entre subtareas que no se ven

**Hallazgo**:
Lo que Tech Lead encuentra al revisar, con su lugar, la afirmación, la evidencia (el comando que corrió y su salida, o la cita del estándar o del brief), la severidad, el alcance y la categoría. Solo un hallazgo bloqueante sobre la subtarea la devuelve; el veredicto se deriva de los hallazgos. El alcance `outside` marca trabajo que la tarea no hizo o que el issue no pidió: nunca devuelve y va al único issue de seguimiento de la tarea, con la etiqueta `needs-triage`. Una objeción de comportamiento que no se reprodujo es una observación.
_Avoid_: comentario, issue
_Campo_: finding — de auditoría y seguridad de nube (AWS Security Finding Format), no de code review: SARIF dice result, que es el dato, y GitHub dice alert, que es la presentación

**Tabla de hallazgos**:
Los hallazgos de todas las revisiones de una tarea, cada uno con su estado: abierto, arreglado o descartado. Una fila es un lugar más una afirmación, y el veredicto de la primera vez es el que queda: una revisión posterior no relitiga lo que otra ya descartó. Una fila se cierra sólo porque un revisor la dio por saldada; dejar de nombrarla no la cierra, porque una revisión incremental tiene instrucción de no volver a mirar lo que ya aprobó. La única excepción es la aprobación: aprobar una subtarea cierra los bloqueantes previos de esa misma subtarea que la revisión no vuelve a levantar (ADR-0015, adenda de GH-201); la otra es una corrida aprobatoria de QA Performance, que asienta las filas abiertas de su propia ubicación, porque ninguna revisión posterior las vuelve a levantar (ADR-0060); la tercera es una corrida pasada del chequeo completo de la tarea, de versión mayor, que asienta las filas de ubicación `full_checks:<chequeo>` (ADR-0015, adenda de GH-358); la cuarta es una corrida de `PM: final validation`: aprobar asienta las filas abiertas de su ubicación de versión menor, y devolver asienta las anteriores que no vuelve a levantar, porque su validación no es incremental y relee la tarea entera (ADR-0071). La leen el revisor, el Developer y el integrador, en la sección del documento, que lleva las abiertas; el registro crudo de todas las pasadas vive en el frontmatter. La escribe el sistema en el fan-in, que es el único lugar que ve todas las ramas de una ola; cada revisión solo agrega. Muere con la tarea.
_Avoid_: backlog, lista de issues, deuda
_Campo_: sin término de arte; lo más cerca es la lista de alerts de GitHub code scanning, que vive en el repositorio y no muere con el cambio que la abrió

**Revisión sombra**:
Bajo `review_mode: single`, la revisión que cada rama recibía hasta ahora, corrida en paralelo a la revisión única de la integración, sobre la cabeza ya aprobada de cada rama, para medir qué ve de más. Nunca decide nada: no devuelve, no escala, no toca `findings`, estados ni `changes_requested`; solo deja un `ShadowRecord` en `shadow_reviews` (`ran`, `late`, `unavailable` o `skipped`, con su causa), su propia sección que ningún rol lee y su costo, que los topes no cuentan. No toma el cupo de roles de la corrida: sus plazas son `shadow_slots`, siempre una menos. En el código, `shadow_review` y `ShadowRecord` (ADR-0088).
_Avoid_: revisión paralela (las ramas del fan-out también corren en paralelo y deciden), segunda revisión, revisión de respaldo
_Campo_: shadow mode / shadow deployment — se corre el sistema candidato sobre el tráfico real y se compara su salida con la del vigente sin que ninguna llegue al usuario

### Cómo se rechaza trabajo

**Devolución**:
Rechazo con entrega hacia atrás. Cuenta para el límite del par. En el código se llama `ChangesRequested`, y su categoría `ChangeCategory`; el veredicto sigue siendo el valor `returned`, que es dato ya escrito, igual que la métrica `agentic.task.returns` y las claves del documento de tarea (ADR-0008, adenda).
_Avoid_: rechazo (salvo para el acto puntual de QA), rebote
_Campo_: request changes — GitHub, uno de los tres valores de `event` de una review (APPROVE, REQUEST_CHANGES, COMMENT); el par critique + revision en Constitutional AI (Bai 2022)

**Motivo de devolución**:
Por qué se devuelve: de comportamiento o técnico. Decide quién recibe una devolución de QA: PM si es de comportamiento, el Developer de la subtarea si es técnico, Tech Lead cuando el camino no tiene PM.
_Campo_: sin término de arte
Son tres términos y no uno porque cada uno tiene un lector distinto: el motivo es texto para quien recibe la devolución, la categoría es dato cerrado que la medición cuenta, y la devolución es el hecho que cuenta para el límite del par.

**Categoría de devolución**:
El motivo de una devolución como dato, de una lista cerrada: violación de un estándar (arquitectura, tipado silenciado, costuras, otro), brecha contra la spec (comportamiento, test faltante, alcance), entrega que no es entrega (sin commitear, suite en rojo), calibración del plan o problema que cruza subtareas. Las devoluciones de PM a Product Analyst llevan la categoría de definición. Es lo que la medición cuenta y lo que hace computable "el mismo motivo entre los mismos roles". Distinta del motivo en texto, que sigue siendo para quien recibe la devolución.
`process-check-timeout` (GH-1075) es una categoría solo del sistema y nunca una devolución (`task.returns` da falso): un chequeo agotó su tiempo sin ningún test rojo. La escribe únicamente `task.timeout_rows`, con dedupe por `(subtask, location)`, y nada la salda sola. Un rol que la escribe en su salida es rechazado con `RefusalRule` `system_category`, y el veredicto de la revisión ignora esas filas.
_Avoid_: tipo de devolución, motivo (para la categoría)
_Campo_: lo más cerca son las nueve etiquetas de Conventional Comments (praise, nitpick, suggestion, issue, todo, question, thought, chore, note), pero clasifican el comentario y no la devolución

**Devolución interna**:
Devolución que se resuelve dentro del par sin pasar por PjM. Se reporta a PjM igual.
_Campo_: sin término de arte

**Límite de devoluciones**:
Máximo de devoluciones por par antes de que la decisión única (`rules.on_return_limit`) elija: seguir contando, reiniciar o escalar. Hoy 2. El par Tech Lead→Developer de una subtarea elegible reinicia (Reinicio limpio) en el primer límite y escala en el segundo; los demás pares escalan en el primero.
_Campo_: sin término de arte; `max_iter` en CrewAI y `max_turns` en el OpenAI Agents SDK topean el loop de un agente solo, no el ida y vuelta entre dos

**Reparación de salida**:
Arreglo mecánico de la salida cruda de un rol, aplicado dentro del mismo intento cuando el rechazo solo pide eso. El registro cerrado es `REPAIRS` (`domain/output_repair.py`) y tiene exactamente dos entradas: `reason_truncated` para `depends_on_reason_too_long` (corta cada razón larga en el último límite de palabra, con `…` al final, dentro de `TEXT_MAX`) y `parts_dropped_when_fits` para `parts_when_fits` (saca `parts`, solo si `subtasks` no está vacío; si lo está, el rechazo queda en pie). Cada regla se repara a lo sumo una vez por intento; la salida reparada se juzga de nuevo desde `schemas.validate` sobre el dict crudo, nunca desde el dato ya validado. La reparación se anota en el registro de su propio intento (`RoleRun.repairs` si entregó, `Failure.repairs` si el intento falló después) y la línea `System repair: <regla> on <campo>` (`repair_note`) entra en la sección solo si la reparación fue del intento que entregó. Ninguna reparación recalcula un ajuste, un tamaño ni un presupuesto: la regla que levantó el chequeo es su única evidencia. Las dos llamadas del plan que pasan `estimate_check` reciben `plan_repair`; el chequeo del resto del carve-out nunca repara, porque ese resto lo arma el sistema. Límite D-4ec9e036: ninguna reparación toca lo visible, las rutas del dibujo ni un dibujo aprobado.
_Avoid_: corrección, reintento (la reparación no vuelve a llamar al modelo)
_Campo_: sin término de arte; lo más cerca es el reparador de salida estructurada de las librerías de parsing (OutputFixingParser en LangChain), que vuelve a llamar al modelo, y esta no

**Marcador de rechazo**:
La línea `<!-- agentic-refusal: <regla> -->` con la que termina el cuerpo del issue de una regla de rechazo de formato. `marker` la escribe y `matches` es su único lector: solo vale como última línea no vacía del cuerpo y compara la regla exacta, así que una cita en medio del cuerpo o una regla que prefija a otra no coinciden. Es una convención, no una autenticación: cualquier autor puede escribirla (`domain/format_issue.py`).
_Campo_: sin término de arte

**Issue de rechazo de formato**:
El issue que se abre por una regla de rechazo de la salida estructurada de un rol (`RefusalRule`). Su registro es `FormatIssueRecord` (`rule`, `url`, `at`) en `TaskState.format_issue`: un registro por regla, gana la primera escritura (`add_format_issues`, que une dos escritores simultáneos) y la única lectura es `format_issue_for` (`domain/task.py`).
_Campo_: sin término de arte

### Cómo termina una corrida

**Listo para revisión**:
La tarea tiene su pieza integrada en un pull request del producto y espera al humano. Mientras el camino no tenga QA, el merge del humano sin tocar el diff es el cierre, y es lo único que puntúa en el set de evaluación.
_Avoid_: terminada, cerrada (todavía no lo está)
_Campo_: ready for review — GitHub, el estado de un pull request que sale de draft

**Cierre**:
PjM da por terminada la tarea: aprobada, con las aprobaciones del tipo, o descartada, cuando PM dictamina que el comportamiento es el esperado, o partida, cuando el plan no cabe y se reparte en issues, uno por parte, o solo tracker, cuando lo único que queda es trabajo del tracker y se le deja una lista al humano.
_Campo_: sin término de arte

**Descartado**:
El cierre de un bug cuyo dictamen PM validó como comportamiento esperado: el producto ya hace lo que debe y no hay nada que construir. El sistema comenta el motivo en el issue y termina la corrida sin pull request; cerrar el issue es del humano, como mergear el pull request. Es un final, no una pausa: no se reanuda.
_Avoid_: rechazado, cerrado (el que cierra es el humano), wontfix (la etiqueta de triage de este repo, no el estado)
_Campo_: won't fix, works as intended — resoluciones de los trackers (Bugzilla `WONTFIX` y `WORKSFORME`, Chromium `WontFix` y `WorkingAsIntended`). Acá es un estado de la tarea, no una resolución del issue

**Partida**:
El final de una tarea cuyo plan no cabe (por encima del presupuesto de tamaño, de la línea de 150 USD o del p90 de su balde; ADR-0054, ADR-0093): no construye nada. Abre un issue por parte, con la etiqueta `agentic`: las partes son independientes por defecto, y una línea `Blocked by:` aparece solo donde una parte necesita el código de otra, con su razón de una línea en `depends_on_reasons`; los archivos que dos partes independientes tocan se declaran como `overlap_risk`, nunca como arista, cada uno con su propio pull request chico, su tamaño, su `kind` y su `guard`; comenta la lista en el issue original y termina la corrida sin pull request, y no se relanza. Es un final, no una pausa: no se reanuda. Una parte que sigue por encima del presupuesto se parte de nuevo, hasta profundidad 2 (el marcador lleva `depth D`; uno sin profundidad se lee como 1); una parte de profundidad 2 que sigue por encima del presupuesto prueba primero un **Carve-out**, y escala con la clase `estimate`, con su plan, solo si el carve-out no aplica o no cabe; construirla entera ya no es una opción. Con una sola hija terminal, el pull request de esa hija cierra también el issue de la parte padre, que libera a las que dependían de ella; con varias, ninguna lleva `Closes` y el barrido de partidas cierra la parte padre una ronda del poller después de que se fusiona la última hija; el sistema mismo reapunta a la última parte (o partes) las líneas `Blocked by:` de los issues abiertos que esperaban a la tarea partida, con una edición y un comentario por issue, y no deja a cargo del humano ni cerrarla ni reapuntarlos (regla del dueño de 2026-11-12, ADR-0062, addendum de GH-619). El issue de la tarea partida se cierra solo: lo hace el barrido de partidas cuando todas las partes se fusionaron (una parte que se parte de nuevo, con una sola hija terminal, la sigue cerrando el `Closes` de esa hija, GH-592; con varias, el barrido).
_Avoid_: descartado (acá sí hay algo que construir, en las partes), dividida (la unidad es la parte, no la tarea), subtarea (esas se construyen dentro de una tarea; las partes son tareas)
_Campo_: sin término de arte

**Carve-out**:
La llamada propia del Tech Lead (`TECH_LEAD_CARVE_OUT`), no uno de los 19 roles de la lista, con que una partida de profundidad 2 que sigue por encima del presupuesto saca de su plan subtareas enteras a un issue de seguimiento que compone el sistema, en lugar de escalar. El seguimiento lleva el marcador `agentic-carve-out` con el número de issue de la partida y la línea `Blocked by: #<partida>`; no es una partida y no tiene profundidad. Hay un solo intento por tarea, y deja en el documento el registro `carve_out` con su `outcome`: `applied`, `failed` o `refused` (este con su `cause`). Si no aplica o el resto no cabe, la parte escala con `estimate` (ADR-0093, ADR-0101).
_Avoid_: parte, partida
_Campo_: sin término de arte

**Solo tracker**:
El final de una tarea cuyo plan es solo trabajo del tracker (sin subtareas, sin partes y cero archivos; ADR-0062): el nodo hace primero los ítems `comment` con `run_system_items`, publica el informe `DONE` (`Tracker work done by the system: `) con `done_marker` después de buscar ese marcador en los comentarios del issue, y termina la corrida sin llamar a un rol, sin pull request y sin resultado de entrega (`tracker_only`). Con solo ítems `comment` termina sin escalar; con ítems `human` los plantea como `questions` después del informe; si un comentario falla escala con `failure`, con los registros ya escritos en el parche, y la reanudación vuelve a este nodo, nunca al plan. Un documento antiguo con `tracker_checklist` comenta la lista una vez, con un marcador de contenido, como antes. Es un final, no una pausa: no se reanuda, salvo que un comentario haya fallado.
_Avoid_: descartado (acá sí hay algo que hacer, pero lo hace el humano), partida (no se abren issues)
_Campo_: sin término de arte

**Trabajo de tracker**:
Lo que el humano debe hacer en el tracker del producto (cerrar, retitular o comentar issues) porque ningún rol tiene `gh`. En un documento guardado antes de GH-663 es una lista de casillas (`tracker_checklist`) en un comentario del issue; nunca es una subtarea. Desde GH-663 el plan del Tech Lead lo escribe como ítems tipados (`tracker_items`), de un solo tipo, `human`: una pregunta y una recomendación de una línea cada una, que el sistema plantea al terminar el plan como un escalado de clase `questions` con `needs-human` y cuya respuesta registra al reanudar, sin ejecutar nada; si un ítem nunca se planteó, `deliver` lo hace antes de empujar o abrir el pull request y termina ahí (ADR-0062, addendum de GH-784). Un plan con partes no lleva ítems. Junto a subtareas viaja con la entrega, y esa tarea cierra su issue al fusionarse como cualquier otra: la lista queda de comentario en el issue cerrado y no retiene a lo que depende de él (ADR-0062, addendum de GH-344). Si el comentario falla en la entrega, el pull request se abre igual con la lista acotada en el cuerpo y en el comentario de listo, sin registro (en solo tracker, en cambio, escala y se reanuda en el nodo; ADR-0062). Junto a partes, el split publica en el issue original solo la lista del plan, sin ítems derivados: reapuntar las líneas `Blocked by:` de los issues que esperaban a la tarea lo hace el sistema, no el humano (ADR-0062, addendum de GH-619, que reemplaza el de GH-350). Desde GH-689 existe también el tipo `comment`: un ítem que el sistema hace por sí mismo. La entrega publica el comentario en el propio issue de la tarea, antes del pull request y una sola vez (registro primero, luego marcador), con el prefijo `Plan note: `, y lo informa en el comentario de listo; si falla, queda en el cuerpo del pull request y en el documento. La lista de casillas queda solo para documentos antiguos. En un plan solo de tracker (GH-705) los ítems `comment` los hace el nodo `tracker_only` antes de plantear los `human`, y el informe `DONE` los resume una sola vez. Desde GH-690 existe el tipo `open_issue`: el sistema abre un issue de texto plano con la etiqueta `needs-triage` (la pone siempre el sistema, nunca el modelo, y el issue no lleva `agentic`, así que no arranca ninguna corrida), le agrega el pie `From task: #N` y su marcador tras validar, y registra `{at, kind, url}` solo tras el éxito; la URL aparece en el comentario de listo o en el informe `DONE`. Si la lectura acotada de issues abiertos puede estar cortada, no actúa ni registra (ADR-0062, addendum de GH-690).
_Avoid_: subtarea (esas las construye un Developer), tarea de tracker
_Campo_: sin término de arte

**Reinicio limpio**:
Lo que hace el sistema, una vez por subtarea, cuando su par Tech Lead→Developer llega al límite de devoluciones y `restart.eligible` es verdadero (subtarea nunca aprobada, devuelta solo por la revisión, sin pull request): archiva el intento en una rama `archive/restart<k>-…`, salda sus hallazgos abiertos como descartados y arranca un Developer nuevo, sin sesión ni secciones del intento archivado, a partir de la sección `Restart <subtarea>` (el brief original, los hallazgos de las dos pasadas y una nota de qué no funcionó). El intento reiniciado tiene su contador propio y `restarts` registra el reinicio en el mismo parche (`restart.restart_patch`); la respuesta del humano no lo borra. Distinto de reiniciar una tarea entera (D-03258899), que este mecanismo no enmienda.
_Avoid_: reintento (eso es tras un fallo de rol), relanzar
_Campo_: clean restart / fresh context — Claude Code ("tras dos correcciones, limpiá el contexto"), Cursor

**Causa mecánica**:
La causa de un escalado que no pide juicio (`MechanicalCause`, lista cerrada): `ci_gh_unavailable`, `ci_gh_unreadable`, `ci_run_unfinished` (el CI no dio veredicto) y `delivery_transient` (la entrega a GitHub falló por un error transitorio). Se decide donde se levanta el escalado, por la clase del error y su tipo registrado, nunca por el texto del mensaje. `rules.auto_resumable` la devuelve y el poller la retoma con `RETAKE_SCHEDULE`, con tope `MECHANICAL_RETAKE_MAX` (3 retomas por tarea, sumadas entre causas); `rules.pause_kind` es el único que dice si una pausa es mecánica. Gastado el tope, escala con la evidencia. Todo lo demás es de juicio.
`check_timeout` (GH-1075) es una causa más: el `full_checks` local escala con clase `ci` cuando un chequeo agotó su tiempo sin ningún test rojo (`presubmit.check_timeout`). La entrada de la pausa lleva `timeouts` (los hechos de esta vez) y `previous_timeouts` (los del escalado `check_timeout` anterior del `pause_log` entero). `rules.check_timeout_retake` permite una retoma por evidencia cambiada: compara los hechos por `(head, check)` y por workers, y retoma solo si ninguno repite cabeza, chequeo y workers; con workers desconocidos de un lado la evidencia cuenta como cambiada. Su `pause_kind` es `external`, y `landing_plan.release` no la levanta: solo la retoma el poller o el humano.
_Avoid_: transitoria, flaky (esas describen el síntoma, no la decisión)
_Campo_: transient error / retryable — de los sistemas distribuidos; Codex escala "solo por juicio"

**Escalado**:
Lo que un rol, un par o el tope dejan dicho cuando la tarea no puede seguir sin el humano, con las preguntas si las hay. El sistema lo entrega al humano en el issue y pausa la tarea: queda esperando con su estado guardado, sin gastar, y se retoma desde el mismo punto. Son diez las situaciones que lo provocan (su clase de escalado: `classification`, `returns`, `failure`, `cap`, `questions`, `unmergeable`, `setup`, `estimate`, `system_delivery` y `ci`): PjM no puede clasificarla, un par llegó a su límite, un rol falló dos veces, se alcanzó el tope de tarea, quedaron preguntas para el humano, una subtarea no pudo mergear su dependencia, el setup del producto falló en un checkout, la estimación del plan no cabe o una parte no cabe (ADR-0054), la entrega del propio sistema a GitHub falló, o el CI de GitHub no dio veredicto sobre la cabeza integrada de un producto que declara `ci:` (GH-462). El motivo viaja como texto libre para el humano; cuál de las diez situaciones fue, además, como dato cerrado (Clase de escalado). Debajo del motivo, el comentario trae un bloque de una palabra: una pregunta, la respuesta recomendada y las opciones, cada una un comando del CLI, sacado de una tabla cerrada por clase y causa (solo presentación). Un presupuesto de retomas gastado (`Retakes spent: `) no es un escalado: es la Corrida interrumpida o huérfana que el poller deja al humano, con la misma etiqueta. Una pausa causada solo por un disco lleno (`disk_full`) también es externa: el poller la retoma por su calendario, solo cuando el piso de espacio libre lo deja arrancar, y conserva `needs-human` (ADR-0069). Una pausa causada solo por el límite de GitHub (`github_rate_limit`) no lleva `needs-human` ni comentario (`rate_limit.tracker_silent`: `escalate` guarda solo el documento). El poller la retoma a la hora de reinicio declarada más el desfase por producto (`rate_limit.reset_offset`, de 0 a 30 s, sumado una sola vez en `rate_limit.governing_reset` y usado por `rate_limit.retake_due_at`); si no se declaró ninguna, por `rules.GITHUB_RATE_LIMIT_SCHEDULE` (12 retomas de 60 minutos), con el tope propio `rules.auto_resume_limit` (12, no ilimitado), y no gasta `rules.MECHANICAL_RETAKE_MAX` (3). El reloj de 12 h (`rate_limit.RATE_LIMIT_WAIT_MAX`, que lee `rate_limit.rate_limit_exhausted`) corre desde `rate_limit_paused_at`; a las 12 h escala con `needs-human` (`rules.RATE_LIMIT_PERSISTED`), y el aviso lo escribe el poller como Nota al tracker, que reintenta hasta que ambas escrituras llegaron (GH-989). Una pausa causada solo por el límite de la cuenta (y no persistida) no lleva `needs-human`: el poller la retoma a la hora de reinicio que dijo el mensaje, o por su calendario si no la dijo (ADR-0039, adenda de GH-381). Un escalado de aterrizaje que solo causó el CI (cabeza y base rojas, `ci_escalation`) lo libera `landing_plan.release` cuando el CI de la base vuelve a verde o con un comentario del dueño, una vez por par (head, sha del upstream), sin `### Decision` ni texto en `Human` (`released_by_ci`); nunca pide `--fresh` (GH-442). Cada entrada de pausa que lo registra (el fallo de rol, el escalado mismo y el retomado) lleva el instante `at`, en ISO-8601 UTC, que estampa la capa de aplicación; falta en las entradas escritas antes y entonces se lee como desconocido. El escalado de clase `ci` que no escribió registro de chequeos (un `no_verdict`) lleva además la medición de CI (`ci`) con la que se deriva la espera. Un Escalado de `escalate_adr` (una colisión de ADR que la regla no resuelve) se libera con la decisión del dueño en el issue: el aterrizaje la lee como la liberación de esa pregunta (`released_at` en su entrada) y corre `apply_adr_decision`.
_Avoid_: causa, pausa, bloqueo, espera
_Campo_: escalation — de soporte y operaciones, no del campo agéntico; ahí el mecanismo es interrupt (LangGraph): frena el grafo, expone un valor al cliente y se reanuda con `Command(resume=...)`

**Clase de escalado**:
El motivo de un escalado como dato, de una lista cerrada: PjM no pudo clasificar la tarea, un par llegó a su límite de devoluciones, un rol falló dos veces (`failure`), la entrega del propio sistema a GitHub falló (`system_delivery`, issue #203), se alcanzó el tope de tarea, quedaron preguntas para el humano, una subtarea no pudo mergear su dependencia, el setup del producto falló en un checkout (issue #24), la estimación del plan no cabe (`estimate`, ADR-0054), o el CI no dio veredicto sobre la cabeza integrada (`ci`, GH-462; no devuelve la tarea y no escribe registro; el poller la retoma solo si su Causa mecánica lo permite, y si no, es del humano). La escribe un solo constructor de dominio junto con el escalado mismo (`rules.escalation`), así que una patch nunca pone uno sin el otro, y se limpia con él al reanudar. Distinta del motivo en texto, que sigue siendo lo que lee el humano; un documento de antes de esta tarea no la tiene. El tope por intento (issue #66) no es una de las diez: para la tarea es un fallo de rol, no un escalado.
_Avoid_: motivo de escalado, tipo de escalado (para la clase)
_Campo_: sin término de arte

**Reanudación**:
La tarea sigue desde donde se pausó. Hace falta una decisión del humano cuando hay preguntas abiertas, un par llegó a su límite o la estimación no cabe (`estimate`: ni el sondeo ni el sondeo periódico la reanudan; solo una decisión, que además deja la revisión de la estimación), y con ella el contador de ese par vuelve a cero; la pregunta de una parte que ya no puede partirse (pasada la profundidad 2, y solo después de que el carve-out no aplicó o no cupo) se hace una sola vez, con el plan guardado, y no ofrece construirla entera (detenerla es no reanudar: cerrar el issue como no planificado libera a las partes que dependen de ella); un tope alcanzado o un fallo de rol se reanudan sin decisión, y una corrida interrumpida también. Un escalado de Causa mecánica lo retoma el poller solo, hasta 3 retomas por tarea (`MECHANICAL_RETAKE_MAX`, contadas desde el último comentario del humano); el reinicio limpio ya gastado no se borra al reanudar. Una pausa solo por el límite de GitHub (`github_rate_limit`) también es externa y la retoma el poller sin comentario `Auto-resumed`: sus retomas (`rules.resumed` con `by_poller`) conservan `rate_limit_paused_at` y `rate_limit_noticed_at`, para que el reloj de 12 h (`rate_limit.RATE_LIMIT_WAIT_MAX`) siga corriendo entre retomas; una reanudación del humano los borra, y también `rate_limit.cleared_on_close` al cerrar una invocación que no terminó en una pausa así (GH-989). Nada se reanuda bajo un tope ya gastado. Si el estado guardado se perdió, se reconstruye desde el documento de tarea, cruzado con git.
_Avoid_: reintento (eso es tras un fallo de rol), relanzar (eso es empezar de cero)
_Campo_: resume — estándar (LangGraph, Temporal, el Claude Agent SDK)

**Re-plan debido**:
El hecho que deja la reanudación de una pregunta de ajuste o de una estimación con partes: la tarea se planifica de nuevo con la decisión del dueño, y ningún final `tracker_only` ni ningún otro camino la saltan. Lo escribe solo `rules.resumed` y lo limpia solo el parche exitoso del nodo plan (un plan que escala lo deja); un documento sin la clave lo lee falso, y el documento la omite cuando es falsa.
En el código se llama `plan_due`, el campo del estado; `rules.resume_target` lo lee primero y `rules.tracker_only_plan` da falso mientras esté. La rama que restaura el plan retenido (GH-1004: el dueño aceptó todas las desviaciones del plan) escribe `plan_due` en falso y borra `plan_held`, sin planificar de nuevo; `rules.resumed` sigue siendo el único que lo escribe en verdadero.
_Avoid_: re-plan pendiente
_Campo_: sin término de arte

**Publicación debida**:
La cabeza aprobada de una tarea que su rama remota todavía no tiene, o que tiene sin que la tarea esté en `ready_for_review`: la integración la aprobó (con niveles, además el chequeo completo pasó sobre ella) y la corrida murió antes de empujarla, de actualizar el pull request o de fijar el estado. La comprueba la reanudación desde el documento, que sólo la declara si la rama de tarea sigue en esa cabeza o difiere de ella únicamente en el documento; la saldan la entrega y nada más: se retoma en `deliver`, sin correr ningún rol. Una lectura de origen que falla no la declara: la reanudación lo dice y no sugiere empezar de cero.
En el código se llama `publish_owed`, el campo del estado, y `approved_head`, la regla pura que dice cuál es esa cabeza.
_Avoid_: reentrega, re-push (la entrega ya aprobó; sólo falta publicar)
_Campo_: sin término de arte

**Corrida interrumpida**:
Una corrida que terminó sin cierre ni escalado porque su proceso murió. No espera a nadie: se reanuda sin decisión del humano, desde el último estado guardado. El poller la retoma cuando su lock está muerto y la tarea está en la bandeja, sea cual sea la causa: otro arranque (una Parada por apagado incluida), una excepción del grafo, una señal que no es un apagado (SIGTERM, SIGHUP, SIGINT: conserva el lock sin marca, GH-616), o una muerte en el mismo arranque (SIGKILL, el OOM killer, un scope cortado). Todas gastan un solo presupuesto de 3 retomas por tarea (`domain/retakes.py`), con un solo calendario (`RETAKE_SCHEDULE`; la primera retoma es inmediata, salvo la de una corrida sin lock, que espera una hora de quietud), que se reinicia cuando el humano comenta o corre `agentic resume`; la retoma del poller, que comenta `Resumed by the poller: `, no lo reinicia. Gastado el presupuesto, o con un lock muerto del mismo arranque (o de arranque desconocido) sin marca de caída cuyo documento lleva 24 h sin tocar, el poller no retoma: pone `needs-human` y deja un solo comentario `Retakes spent: ` con lo que murió, cuántas retomas se hicieron y el comando para seguir. Una Parada deliberada (solo `agentic stop`) no es una Corrida interrumpida y nunca se retoma; el poller la nombra con una línea por vuelta. Lo que el rol en curso hizo y no entregó puede estar en su checkout sin commitear, y su costo en dólares no se conoce: el sistema registra los tokens que vio y lo dice, en vez de callarlo. Una pasada de aterrizaje cortada con la rama ya publicada se lee de la última entrada de `landing` (`rules.landing_pass`): `reopened` (alguna unidad reabierta) y `unfinished` (todas aprobadas, la entrada con `cost_base`, faltó el fan-in, los checks completos o `deliver`) se reanudan en `integrate`, o en `deliver` si la publicación se debe; `unstarted` (entrada sin `cost_base`) no se reanuda sino que la corre `agentic land --issue N`, sobre la misma entrada.
_Avoid_: cortada, abortada, crash (el estado de telemetría, no el concepto)
_Campo_: sin término de arte

**Corrida huérfana**:
Una tarea de la bandeja (issue abierto con la etiqueta `agentic`), en un estado anterior a la entrega, sin registro de lock, sin corrida viva y sin que su documento se haya escrito en una hora. El poller la retoma contra el mismo presupuesto de 3 retomas por tarea que una Corrida interrumpida, contadas desde el último reinicio del presupuesto, y siempre desde el documento (`--from-document`); gastado el presupuesto, avisa con `Retakes spent: ` y `needs-human`. Se la frena sacando la etiqueta `agentic` o cerrando el issue. No es una Corrida interrumpida: esa conserva su lock. Una corrida parada por una señal que no es un apagado tampoco es huérfana: conserva su lock, sin marca, y es una Corrida interrumpida.
_Avoid_: varada (la del aterrizaje, GH-257), stranded
_Campo_: sin término de arte

**Directorio temporal**:
El directorio en el disco, bajo `<raíz de scratch>/<clave del producto>/<tarea raíz>/` y fuera de todo repositorio, que cada chequeo, cada setup y cada intento de rol recibe como `TMPDIR` y que se borra cuando termina, salga bien o mal. La raíz es `AGENTIC_SCRATCH_DIR`, por defecto `$XDG_CACHE_HOME/agentic/scratch`; una raíz dentro del repositorio del producto o del de stage0 se rechaza antes de gastar (`ScratchInARepository`). Lo compone una sola función y lo respalda un registro de dueño escrito antes de crearlo y borrado después de borrarlo; lo que cae en `/tmp` queda fuera de este control. Las capturas que una tarea cita no viven acá sino en la carpeta de evidencia de la tarea (`.agentic/kept/<tarea>/`, que sigue en el producto), que se conserva 14 días tras el cierre (ADR-0069, ADR-0072).
_Avoid_: temporales, `/tmp`, caché
_Campo_: scratch directory; `Scratch` y `path_for` en el código

**Piso de espacio libre**:
El espacio libre, en megabytes, bajo el cual el poller no arranca nada: se mide en tres volúmenes, el de la raíz de scratch, el del producto y `/tmp`, y la ronda solo cierra tareas hasta que los tres lo superan. Por defecto 2048 (`AGENTIC_SCRATCH_FLOOR_MB`). Se mira al arrancar, no durante una corrida. El mismo piso, junto con un mínimo de inodos libres, es lo que convierte un intento fallido en `disk_full`, que lee solo el directorio del intento, su checkout y `/tmp` (ADR-0069, ADR-0072).
_Avoid_: cuota, límite de disco
_Campo_: free-space floor (disk watermark en almacenamiento); `space_holds` y `AGENTIC_SCRATCH_FLOOR_MB` en el código

**Arranque**:
Un encendido de la máquina, identificado por el id de arranque del kernel. Un registro de lock o de corridas vivas escrito en otro arranque está muerto, diga lo que diga su pid: el sistema operativo pudo haber reutilizado ese número para un proceso ajeno. Un registro sin id de arranque (anterior a este cambio, o una máquina sin `/proc`) no afirma nada: lo decide el sistema operativo, como siempre.
_Avoid_: reinicio (es el acto, no el período), sesión
_Campo_: boot id, del kernel de Linux (`/proc/sys/kernel/random/boot_id`)

**Parada por apagado**:
Una corrida que el apagado del sistema detuvo con una señal. Conserva su registro de lock, con la marca de apagado, para que el arranque siguiente pueda retomarla como Corrida interrumpida. Cualquier otra señal (SIGTERM, SIGHUP, SIGINT) deja el lock sin marca y la corrida se retoma como Corrida interrumpida.
_Avoid_: caída, corte
_Campo_: sin término de arte

**Invocación**:
Una llamada a `agentic run` o `agentic resume`: entra, corre lo que el grafo tenga para correr y termina (entregada, escalada, o caída). Distinta de la Corrida, que es toda la ejecución del sistema sobre una tarea de punta a punta: una tarea que se pausó y se reanudó dos veces tuvo una Corrida y tres Invocaciones, y cada una gastó y tardó solo lo suyo, nunca el acumulado de la tarea que sí lleva la Corrida. `langgraph dev` corre el grafo directo, sin pasar por una invocación de la CLI, así que no deja ninguna de sus muestras.
_Avoid_: corrida, ejecución (eso es la Corrida completa), run (en inglés, para no perder la distinción con Corrida)
_Campo_: `InvocationKind` (`run` | `resume`) en el código; sin término de arte compartido — los frameworks hablan de resume/invoke sin nombrar la llamada suelta

**Fallo de rol**:
El rol se rompe: su ejecución falla, se le acaban los turnos sin resultado, la salida estructurada falta o es inválida, el `markdown` está vacío. Se reintenta una vez con el error como entrada, continuando la conversación del intento fallido cuando la hay; un rechazo de la salida estructurada (esquema o chequeo) se reintenta dos veces (tres intentos, `rules.attempts_for`) y el reintento lleva la regla, el campo, el valor, el motivo y una línea de corrección. El motivo que queda escrito nombra siempre una causa: cuando el harness no deja material, lleva lo que el proceso sí dejó (stderr, código de salida), nunca un texto vacío. Distinto de devolución; no cuenta para el límite. Un intento estancado es uno de sus motivos (`stall`), y un disco lleno otro (`disk_full`): externo, como el límite de la cuenta, porque falló la máquina y no el rol. Un prompt que no se puede renderizar (un placeholder sin valor, o un archivo que la instantánea de la corrida no pudo leer) también es un fallo de rol, con el motivo `render`: no se reintenta, no cuesta nada (el rol nunca corrió) y es propio, un error nuestro y no de la máquina. Que el límite de tasa de GitHub supere la espera es otro motivo, `github_rate_limit`: lo escribe `rate_limit.rate_limit_pause_patch`, nunca bajo `account_limit`, y ahora `deliver` y `run_role` lo producen cuando una llamada `gh` agota su espera por el límite de tasa: es externo y pausa la tarea sin `needs-human` ni comentario. Guarda los instantes de su propio intento (`started_at`, cuando empezó, y `ended_at`, cuando se atrapó el fallo; ISO-8601 UTC, ausentes en un fallo anterior) y las corridas de chequeo del Developer que alcanzó a lanzar. Un fallo `schema` o `check` conserva su regla (`RefusalRule`) en la entrada de pausa (`rule`).
_Avoid_: error (demasiado amplio), reintento (es parte del fallo, no otro término)
_Campo_: sin término de arte; el reintento sí lo tiene, `retry`, pero nombra la vuelta y no la rotura

**Retoma de formato**:
Cuenta por (tarea, regla) de las veces que el sondeo retomó un fallo de formato (`schema` o `check` con regla): 2 por regla y un respaldo de 6 en total (la suma). Agotada, la tarea queda retenida en `format_hold`, con su `HoldCause` (`rule_spent` o `task_spent`); una decisión humana pone la cuenta en cero. Ya no es inerte (GH-1019, parte 2): el sondeo retoma el fallo de formato y cuenta la retoma antes de lanzar el hijo, bajo el cierre exclusivo de la ronda; agotadas las retomas el sondeo retiene la tarea (ver **Retención de formato**) y una tarea retenida nunca es candidata a retoma.
_Avoid_: reintento (es la vuelta dentro del fallo)

**Retención de formato**:
El estado en que el sondeo deja una tarea cuyas retomas de formato se agotaron: `format_hold` (`rule`, `cause`, `at`, y `issue_url` solo si hay registro en `format_issue`, y `noted_at`). La escribe solo `format_retakes.hold_patch` desde `poll.hold_format_failures`, nunca en una ronda en seco ni para una tarea con corrida viva o lock vivo, y el sondeo imprime `agentic: poll: #N format hold (<regla>)`. No queda con `needs-human`: se anuncia con una Nota al tracker (`application/format_hold.py`) que empieza con `Format hold: `, nombra la regla, la causa («2 retakes for <regla>» o «6 format retakes on this task»), el issue de rechazo (o que no se abrió ninguno) y los comandos de la fila `(failure, format_hold)`, y termina con `<!-- agentic-format-hold: <regla> <at> -->`. Mientras la Nota no haya salido, la pausa conserva `needs-human` (`rules.needs_a_human` es verdadera desde el escalado que gasta la última retoma hasta `noted_at`), así nunca queda sin etiqueta ni anuncio. El paso de anotado se repite cada ronda mientras falte `noted_at`: busca el marcador en los comentarios (una lectura), publica la Nota si no está y solo entonces quita `needs-human` si las etiquetas leídas lo traen; `noted_at` se escribe solo cuando ambas cosas salieron, y con él el paso no hace ninguna llamada. Un fallo va a `tracker_failures`. La retención la libera la reanudación de una persona (`rules.resumed` pone en cero `format_retakes` y `format_hold`, y deja `format_released` como está) o el paso `release_fixed_holds` del sondeo (`application/format_release.py`, GH-1020), que visita solo una tarea con `format_hold` que tenga `noted_at` e `issue_url`, sin corrida viva ni lock vivo, y solo en una ronda que no es en seco ni de las que no arrancan nada. Lee el issue del sistema por el puerto `Ports.format_fixes` (`closing` una vez por URL y `contains` una vez por sha en la ronda, lecturas locales, sin fetch) y deja la decisión en `rules.format_hold_released`: libera un issue cerrado cuyo commit de cierre corre en el HEAD de stage0, o cerrado sin commit (también `NOT_PLANNED`), una sola vez por `(issue_url, closing_commit)`. Una lectura que falló (`None`) la mantiene. Al liberar, `format_retakes.fixed_release_patch` limpia `format_hold`, baja la cuenta de la regla para que quede una retoma y agrega la entrada `{issue_url, closing_commit, at}` a `format_released`; la retoma ocurre en la misma ronda. Las lecturas van antes de tomar el lock de la tarea; el lock `format_release` se toma solo para escribir (recarga, confirma que sigue la misma retención y guarda) y solo se pisa un lock muerto de ese mismo comando (se dice una vez por proceso); el de otro comando, vivo o muerto, espera a una persona. Líneas: `agentic: poll: #N format hold released (<regla>)`, `agentic: poll: #N format hold: fix #M merged, not in stage0 yet` o `... stage0 unreadable` (cada una una vez por proceso por `(regla, issue_url, sha)`) y `agentic: poll: #N format release took over its own dead lock (pid P)`. `rules.format_held` es la única pregunta que hacen los recolectores.
_Avoid_: pausa humana (la tarea no pide una decisión de inmediato), needs-human (solo hasta que sale la Nota)

**Intento estancado**:
Intento de un rol que lleva más que `stall_timeout_s` sin señal de vida: ni mensaje del stream, ni salida de un hook de entrega, ni su vuelo (que renueva solo hasta el plazo de su llamador: el `timeout` del hook de entrega o `check.timeout_s` de `run_check`; pasado ese tope corre el umbral entero desde el último tic renovado), ni, con una herramienta del hilo principal pendiente, CPU o estado R/D de un hijo marcado del intento. Un vigilante lo mata por la marca del intento y lo falla con el motivo `stall`, que se reintenta como cualquier fallo de rol (ADR-0057). Un dato ilegible cuenta como actividad. El umbral por defecto es 1800 s (piso 600 s) y la línea de stderr del estancamiento dice si había un hook en vuelo (`in_hook`), nunca el texto de un mensaje (ADR-0057, ADR-0108).
_Avoid_: colgado, timeout (el umbral es solo una parte)

**Tope por intento**:
Gasto máximo de un intento de cualquier rol. Excederlo es un fallo de rol. Red de seguridad contra un rol desbocado, no presupuesto de trabajo. Hoy 10 USD.
_Avoid_: presupuesto (eso sería lo que se espera gastar), guardrail (no significa tope de gasto en ningún framework: en el OpenAI Agents SDK es validación de input y output con tripwire, en CrewAI validación del output de una task)
_Campo_: per_instance_cost_limit — SWE-agent

**Tope de tarea**:
Gasto acumulado de una tarea a partir del cual el sistema escala y pausa en vez de seguir. Es un techo plano, el mismo para cualquier tamaño de plan. Se mira antes de cada intento de cualquier rol, contra lo que gastó la corrida entera y no sólo la rama que va a gastar. Subirlo al reanudar es decisión del humano, que puede pasar el techo y nunca lo baja. Alcanzado, lo que ya está corriendo termina: sólo frena lo que todavía no arrancó. No es fallo de rol ni devolución y no cuenta para ningún límite. Como el tope por intento, es red de seguridad, bien arriba de lo que cuesta una tarea sana. Hoy 250 USD.
_Avoid_: presupuesto de tarea
_Campo_: total_cost_limit — SWE-agent

**Tope por estimación**:
Red de seguridad al doble de la estimación vigente de la tarea (ADR-0054). Se mira antes de cada intento de cualquier rol, junto al tope de tarea y contra el mismo gasto de la corrida entera; alcanzado, sólo frena lo que todavía no arrancó y la tarea escala con la clase `estimate`, con lo gastado, el tope, las subtareas que faltan y una estimación nueva propuesta. Una tarea sin estimación (documento anterior) no tiene este tope. No lo reanuda el sondeo: solo una decisión del humano, que deja vigente la propuesta o el valor de `--estimate`, y se rechaza si la estimación nueva ya está gastada al doble. No sustituye ni cambia el tope de tarea, que sigue plano.
_Avoid_: tope de tarea, presupuesto

### Artefactos

**Documento de tarea**:
Un archivo por tarea con frontmatter YAML de PjM y una sección Markdown por rol. El registro
crudo del trabajo de la tarea, materia prima del conocimiento de producto: guarda también las
entregas que una devolución pisó y las corridas de cada rol. Nadie lee tareas viejas para
saber qué está vigente; para eso está el conocimiento de producto. Vive en el disco del producto
y nunca se versiona en una rama de entrega (ADR-0078): ninguna ruta bajo `.agentic/tasks/` se
commitea salvo en el archivado.
_Campo_: sin término de arte. `blackboard`, la palabra que uno esperaría, es de la IA clásica (Hearsay-II; Nii 1986) y no aparece en el código de LangGraph, AutoGen, CrewAI, Google ADK ni el OpenAI Agents SDK

**Sección**:
La parte del documento que escribe un rol. Cada rol declara qué secciones lee.
_Campo_: sin término de arte

**Parada deliberada**:
Una corrida que `agentic stop --issue N` marcó y detuvo, y solo esa (GH-616, regla del dueño de 2026-11-12). El registro de lock se conserva con la marca `stopped_deliberately`, escrita por `agentic stop` antes de cualquier señal (o, sin registro, en uno propio), y con el pid, el id de arranque y el starttime de la corrida original. Una señal que no es un apagado (SIGTERM, SIGHUP, SIGINT) no la marca: `settle_lock` deja el lock como está y el poller retoma la corrida como Corrida interrumpida. El poller nunca la retoma, y no gasta el presupuesto de retomas; se continúa con `agentic resume --issue N`. Una pausa por el límite de la cuenta y una tarea que espera al dueño tampoco se retoman, pero no por esta marca: son escalados. Un `kill -9` no es una Parada deliberada: no deja marca y se retoma.
_Avoid_: pausa (una pausa es un escalado que espera al humano), cancelación
_Campo_: sin término de arte; `stopped_deliberately` en el registro de lock

**Bandeja**:
Los issues de GitHub del repo del producto con la etiqueta `agentic`. La entrada, no el documento.
_Campo_: inbox — de los sistemas de tickets; el contenedor concreto es el issue tracker

**Cola de escalados**:
Los issues con la etiqueta `needs-human`. Entran también las tareas a las que el poller se la puso al gastar su presupuesto de retomas (con un comentario `Retakes spent: `), aunque no sean un Escalado: las saca `agentic resume`.
_Campo_: sin término de arte

**Pull request de tarea**:
El pull request del producto que abre el sistema desde la rama de tarea, con el PRD y el plan de Tech Lead en el cuerpo. Es la entrega al humano; el issue recibe el link al pull request y al documento de tarea. Nada más se escribe en el issue: los roles se hablan por el documento.
_Campo_: pull request — GitHub; merge request en GitLab

**Override de prompt**:
Un prompt de rol que vive en el repo del producto y pisa el default del sistema.
_Campo_: sin término de arte

### Repos

**Sistema**:
Este repo: roles, prompts, caminos y las reglas del proceso. Es también uno de los dos productos sobre los que trabaja (ADR-0017).
_Campo_: sin término de arte. `self-hosting`, la palabra de compiladores para el programa que se construye a sí mismo, está tomada: en Temporal y Kubernetes significa "operás vos la infra"

**Producto**:
El repo sobre el que trabaja el sistema, que recibe como parámetro. Hay dos: el SaaS de gimnasios y el propio sistema, que desde ADR-0017 se desarrolla a sí mismo. El sistema nunca escribe en el checkout desde el que corre, que es stage0; que el repo del producto sea también el suyo no cambia esa regla.
_Campo_: sin término de arte

**Contexto de producto**:
La raíz del repo del producto, que el sistema recibe como parámetro. Ahí está todo lo que varía por producto: el código, los ADRs y `.agentic/`.
_Campo_: workspace root — de las herramientas de desarrollo; `cwd` en el Claude Agent SDK

**Checkout**:
Una copia de trabajo de un repo en el disco, con su rama y su árbol: un clon o un `git worktree`. Dos checkouts de un mismo repositorio son directorios distintos que comparten `.git`, o sea las mismas ramas, los mismos objetos y el mismo índice de worktrees. Por eso la regla de que el sistema nunca escribe donde corre se cobra por **repositorio** y no por directorio: escribir en un worktree del repo de stage0 es escribir en el repo que está ejecutando la corrida, aunque el directorio sea otro.
_Avoid_: copia, working directory, repo (el repo es uno; los checkouts, varios)
_Campo_: working tree — git, que llama "checkout" tanto al acto como al resultado

**Stage0**:
La copia del sistema, fijada a un sha, que ejecuta una corrida. No es la que se está editando: el sistema que corre y el que se modifica son dos, aunque el repo sea el mismo. Por analogía con el bootstrapping de un compilador, **stage1** es el sistema nuevo corrido por el viejo y **stage2** el sistema nuevo corrido por sí mismo; la prueba de que salió bien no es un número sino que stage3 dé idéntico a stage2. Una actualización explícita puede mover stage0 bajo una corrida viva: la corrida fija los textos de sus prompts y de los estándares por defecto en el primer nodo que construye sus puertos y los reutiliza en los demás nodos de esa corrida, así que no renderiza uno más nuevo que su código; el código que se importa de forma perezosa y las skills del plugin no se fijan.
Ver **Rotación de stage0** y **Fijación de stage0**.
_Avoid_: runtime (es el harness de cada rol), sistema fijado
_Campo_: stage0 — del bootstrapping de rustc (rustc-dev-guide), que llama "the same-result test" a la comparación de stage3 con stage2

**Rotación de stage0**:
Las reglas que deciden cuándo y a dónde se mueve stage0 sin que una persona lo haga a mano, todas en `domain/stage0_rotation.py` y todas puras (reciben los hechos como parámetros, no leen disco, reloj ni entorno). `target` elige el sha: un pin manda aunque sea más viejo y un pin igual al actual no mueve nada; sin pin, el commit más nuevo con CI verde que desciende estrictamente del actual y no fue rechazado. Si no adopta ninguno, devuelve `Keep` con su causa: `pinned`, `up_to_date`, `no_green_in_window`, `unreadable` o `rejected`; las otras tres del tipo, `busy`, `smoke_failed` y `unavailable`, las produce el servicio de rotación, no `target`; `unavailable` es que el candidato no pudo prepararse ni probarse (clone, uv, tiempo, disco o control rojo), un hecho sobre la máquina y no sobre el código. `prunable` dice qué stages se pueden borrar, `reexec_due` cuándo un poller debe reiniciarse en el checkout vigente y `rollback_due` cuándo hay que volver atrás. `agentic stage0 rotate` aplica estas reglas a mano: su smoke corre `--help` y `agentic stage0 smoke --product-dir P` por cada producto instalado (el `preflight` real del producto sobre puertos de tracker, bandeja y tablero que lanzan: no hace ninguna llamada a GitHub, así que su tiempo no crece con la cola); un stage anterior a ese subcomando sale 2 y se juzga con el paso viejo `poll --dry-run --once` (`smoke: legacy step`), nunca rechazado por ese 2 solo. La línea `keep: unavailable (<causa>)` nombra la causa, siempre un valor de `CandidateCause`. Los productos se leen una vez por rotación de las unidades `agentic-poll*.service` del usuario; una unidad ilegible da `keep: unreadable` y no rechaza nada. El temporizador de usuario `agentic-stage0-rotate` ejecuta ese mismo `agentic stage0 rotate` cada 5 minutos (ADR-0100).
_Avoid_: actualización de stage0 (eso es mover stage0 a mano, sin reglas), auto-update
_Campo_: sin término de arte

**Fijación de stage0**:
`AGENTIC_STAGE0_PIN` en `current/.env` fija stage0 en un sha: la rotación lo lleva allí aunque sea más viejo que el actual y, una vez alcanzado, `target` da `Keep` con `pinned`. Un valor que no es hexadecimal de 7 a 40 caracteres da `unreadable` y uno rechazado da `rejected`; el valor vacío es sin pin, porque el CLI lo lee con or None. `scripts/stage0.sh` sigue fijando a mano un directorio con nombre; la fijación de la rotación solo cuenta en el `.env` de `current`, que `FilesystemStage0Store` copia a cada stage nuevo.
_Avoid_: congelar stage0 (el pin no detiene la rotación hasta que `current` ya es el pin), bloquear la versión
_Campo_: pin de dependencias — de los gestores de paquetes, que fijan una versión exacta

**Re-exec del poller**:
El poller se reemplaza a sí mismo por el del stage al que apunta `current`, al empezar una ronda y sin que una persona lo reinicie. `reexec_due` decide el destino (resuelto, nunca por `current`), `reexec_argv` y `reexec_env` arman argv y entorno con rutas absolutas, y `reexec_blocked` corta el ciclo cuando el proceso ya viene de ese destino (`AGENTIC_REEXEC_FROM`). El lock se suelta antes del `execve` porque el pid se conserva; si el exec falla se vuelve al cwd y al lock y la ronda sigue en el código viejo. Un poller con `heartbeat_key` escribe un latido por ronda mientras tiene el lock; solo una parada señalada escribe `stop`.
_Avoid_: reinicio del poller (eso es el servicio de systemd), hot reload
_Campo_: `exec` de POSIX (reemplazo del proceso conservando el pid)

**Latido**:
El archivo `<raíz>/heartbeats/<clave>.json` con `checkout`, `at`, `phase` e `interval_s`: lo que un poller dice de sí mismo. Las fases son `start`, `end` y `stop`. La clave es `<producto>-<LOCK_KEY>`: un poller de un producto. Solo quien tiene `poll.LOCK_KEY` lo escribe, y ese escritor es el poller (GH-736), que lo hace en cada ronda; `<raíz>` es la misma raíz resuelta que usa el store de la rotación, y el escritor la toma de `stage0_paths` en vez de calcularla. `FilesystemHeartbeats` es su único lector y escritor y guarda `checkout` resuelto; un `stop`, un valor corrupto o fuera de rango se lee como `Unreadable`. Nombres en el código: `Heartbeats`, `FilesystemHeartbeats`, `expected_pollers`.
_Avoid_: pulso, heartbeat (el nombre en el código, no el concepto), estado del poller
_Campo_: sin término de arte

**Reversa de stage0**:
Volver al stage anterior cuando un poller esperado no volvió al sha nuevo pasada la gracia (`rollback_due`). `expected` se guarda en `switch.json` (`SwitchRecord`) y sale de la misma lectura del reloj que `switched_at`. El orden es rechazar, intercambiar, escalar. El registro queda inerte cuando `current` ya no es `new`. Sin `previous`, o con uno ausente, la corrida lo dice y sigue a adoptar. Un reinicio de la máquina o una parada deliberada pasada la gracia se ven igual que un commit malo. Se deshace sacando el sha de `rejected`. Está inerte mientras nadie escriba latidos.
_Avoid_: rollback (el nombre en el código, no el concepto), deshacer a mano (eso es sacar el sha de `rejected`)
_Campo_: sin término de arte

**Tope de turnos**:
Máximo de turnos que un rol tiene para entregar en un intento. Se dimensiona por el trabajo que la entrega de ese rol exige, no por lo que le alcanza a otro rol que comparte el prompt base. Agotarlo sin resultado es un fallo de rol, y continuar la sesión en el reintento no lo repone. Un rol listado en `RETRY_TURNS` tiene su propio tope absoluto en el reintento posterior a un corte por turnos, y cada intento registra el tope con el que corrió.
_Avoid_: presupuesto (eso es lo que se espera gastar), max_turns (el nombre en el código, no el concepto)

**Negación**:
El rechazo del sistema a una herramienta o un comando que el rol no tiene: le llega al rol con el motivo que nombra la regla de su rol, y queda escrita en la sección de esa corrida como una sola línea con cuántas fueron. No es fallo de rol ni devolución y no cuenta para ningún límite.
_Avoid_: deny (el mecanismo, no el concepto), bloqueo, error de permisos

**Corrida de chequeo del Developer**:
Cada llamada de Bash de un Developer que ejecuta uno de los chequeos que el producto declara (`tests`, `lint`, `types`...), reconocida sólo por `domain/check_runs.py`, que nunca da por chequeo un `git`, `python`, `uv` o `bash` a secas. Queda en el documento con el segmento que coincidió (sin asignaciones de entorno al frente, limpiado y de hasta 200 caracteres), el nombre declarado cuando coincide exacto, el instante de inicio, la duración y el código de salida. Una duración nula es una llamada sin terminar o desprendida; una duración con código nulo es un código desconocido (lo decidió una tubería o un segmento posterior), nunca un éxito. Se guardan las últimas 50 por intento y las demás se cuentan. Registrarla no decide nada: ni el veredicto ni la entrega. Lo que sí puede hacer el sistema, antes de que corra, es negarla (GH-1070): una sola función pura, `suite_refusal`, decide cuándo una corrida a mano de un chequeo que la puerta de entrega va a repetir se rechaza, y responde con la forma afectada o un único archivo o id de test. La llama `run_check` (con el estado del árbol: si el pase se guardaría) y el hook de Bash (sólo para la forma exacta declarada de un chequeo con forma afectada, sin leer el árbol); nunca rechaza una verificación declarada ni un chequeo que la puerta no corre, y deja correr el chequeo que la puerta o el chequeo completo dejaron en rojo. Una llamada negada no es una corrida de chequeo y no se registra. Distinta de la Puerta de entrega: ésta corre los chequeos por cuenta del sistema; una corrida de chequeo es el Developer corriéndolos por su cuenta.
_Avoid_: ejecución de tests (sólo una parte de los chequeos), llamada de Bash (demasiado amplio)
_Campo_: sin término de arte

**Emisión de entrega**:
Cada llamada del rol a la herramienta de entrega estructurada dentro de un intento, la valide o no lo que la recibe después. El sistema cuenta cuántas hubo por intento y, si el intento entregó, por corrida entera; queda escrita en la sección de esa corrida como una sola línea, sólo cuando fueron más de una. Distinta de Negación: una negación es el sistema rechazando una herramienta que el rol no tiene, y una emisión de entrega es el rol llamando a la que sí tiene, una o más veces.
_Avoid_: reintento (eso es después de un fallo de rol completo), llamada (demasiado amplio)
_Campo_: sin término de arte

**Clasificación**:
La decisión de PjM sobre de qué tipo es una tarea —bug, feature o platform enhancement— y, con eso, qué camino recorre. Es una decisión de tipo y de ruteo: qué cede ante una discrepancia entre la definición y el comportamiento lo decide PM dentro del camino de bug, y no entra en la confianza con que PjM clasifica.
_Avoid_: triage, dictamen (el dictamen es de Product Analyst sobre un bug ya clasificado)

**Asignación de brazo**:
La decisión del poller, al lanzar una tarea, de bajo qué brazo del experimento declarado por el producto (`.agentic/experiment.yaml`) corre: `alternate` reparte por déficit sobre las cuentas y `seeded` por el hash del issue. Queda en el documento como `assignment` (`experiment`, `arm`, `switches`) y en el registro del lanzamiento mientras no hay documento; el relanzamiento conserva el brazo. Con la declaración inválida o un conflicto con el `.env`, la tarea corre sin asignar. Se lee solo a través de `metrics.arm_of`, nunca por el nombre del brazo (ADR-0081, que enmienda el ADR-0030).
_Avoid_: tratamiento, cohorte, grupo
_Campo_: random assignment / allocation — de los ensayos controlados; `alternate` es *deficit round-robin* y `seeded` un *hash bucketing*

**Aterrizaje**:
Lo que el sistema hace con un pull request aprobado cuyo merge `auto_merge_decision` rechazó, en vez de dejarlo al humano (ADR-0048): esperar, traer el upstream a la rama, volver a revisar, corregir, repetir el CI o los chequeos, hacer el pase final de importantes, archivar el seguimiento de fuera de alcance y mergear, renumerar el ADR cuyo número el master ya tomó (`renumber`, ADR-0049), o aterrizar por tramos lo ya aprobado y, solo cuando eso no se puede, diagnosticar y reiniciar (el reinicio es el último recurso: avisa en el issue con el motivo y el costo hasta el momento, sin esperar a nadie). Cada paso lo elige una sola tabla (`landing_step`), está acotado por presupuestos por tarea y queda en la lista `landing` del documento antes de ejecutarse. Los pases del modelo (`re_review`, `fix`) comparten un tope por tarea; las sincronizaciones con conflicto tienen el suyo por sha de upstream (el movimiento de master que la tarea no controla no gasta el presupuesto de sus revisiones), y todas las sincronizaciones juntas un techo por tarea. El diagnóstico tiene un veredicto cerrado (`sync` o `unlandable`): un veredicto `sync` lleva a una `sync_master` más para ese sha, una sola, antes de cualquier reinicio; el segundo diagnóstico para el mismo sha se lee como `unlandable`. Solo `after_diagnosis` convierte un veredicto en sincronizar, reiniciar o escalar. Un veredicto `unlandable` rige sobre la cabeza que diagnosticó hasta que un humano libera su escalado (`released_at` del aterrizaje, o un `resumed` de `pause_log` posterior a la escalada); un cambio de cabeza también lo suelta, pero solo con la tarea no escalada, y ninguna liberación repone presupuestos (`landing.verdict_in_force`, adenda GH-612 de ADR-0048). Distinta de Reanudación: una reanudación retoma una corrida cortada; un aterrizaje trabaja sobre un pull request ya entregado. Una excepción: el pase final de importantes puede correr antes del pull request y escribe su entrada con `before_pr: true`; ningún lector que suponga un pull request la trata como un paso suyo. Tras liberar un escalado de CI, el paso lo da la tabla (`released_step`): `sync_master` si el head no contiene el upstream, un `rerun` si lo contiene, una espera si la ascendencia no se lee; `resume` nombra `agentic land` solo si esa misma decisión dice que `land` mueve la tarea (GH-442). Tras la decisión del dueño sobre una colisión `Ambiguous`, el paso `apply_adr_decision` (GH-544, adenda de ADR-0049) renumera con la regla, un pase del Developer edita sólo las líneas que la regla no puede decidir (los `spots`), puede mover dentro de su archivo, sin cambiarles el texto, las líneas que la regla ya reescribió (`bound`: etiquetas y nombres de archivos movidos, y el título del ADR; GH-576), y se empuja con lease; los límites se comparan por contenido (`adr_numbers.outside_bounds`) y, si el pase los rebasa, el resultado es `out_of_bounds` con las rutas y líneas fuera de límites (`out_of_bounds_lines`, saneadas, nunca el texto de una línea; `out_of_bounds_more` cuenta las que no se muestran); cada entrada de apply registra `bounds` (`ADR_EDIT_BOUNDS`) y el tope de decisiones solo cuenta las entradas de la versión vigente, de modo que subir esa versión es la única forma de devolver cupos; no gasta pases (`LANDING_PASSES_MAX`) y su revisión pendiente se exime una vez del presupuesto. Su tope de decisiones (`LANDING_ADR_DECISIONS_MAX`) es por colisión, la clave (cabeza, `moves`), no por tarea (GH-570, `adr_decisions_spent`); gastado el tope, la pregunta deja de ofrecer una decisión. Si el `apply_adr_decision` termina `checks_red`, la entrada guarda qué chequeos estaban en rojo y sus últimas líneas saneadas (`red_checks`, `red_more`, `presubmit.red_checks`) y la misma pregunta de `escalate_adr` los muestra, para que el dueño decida con datos. Una línea que ninguna confirmación no-merge de la rama agregó (la trajo un merge) y que ni el master ni la base del merge tienen es también un `spot` si lleva una forma ADR (`ADR-NNNN`, `docs/adr/NNNN`) de un número movido, en la ruta automática y en la decidida (GH-579); un número suelto en esa línea nunca lo es. Los límites del pase se informan por línea, nunca como archivo entero (`outside_bounds` no devuelve la línea 0; un cambio solo de fin de línea o de salto final está dentro de límites), las líneas que la regla (b)/(c) reescribió (`ADR-NNNN`, listas `ADRs`) son `bound`, y toda línea listada que la decisión deja igual se nombra en un mensaje de commit con `keep <ruta>:<línea>` (`adr_numbers.kept_spots`; un commit vacío vale): el resultado es `applied` solo si cada `spot` cambió de texto o está en un `keep`, si no es `role_failed`. La entrada `escalate_adr` registra `upstream` y, si al aplicar el sha es otro, el resultado es `stale_moves`; la pregunta lista cada `spot` como `ruta:línea` (`ADR_EDIT_BOUNDS` = 3). La puerta del apply corre los chequeos de entrega (el nivel de entrega, `fast_tier` sobre `delivery_checks`, como la entrega de un Developer) y el nivel completo lo juzga el merge de la cabeza empujada (GH-585); si un chequeo agotó su tiempo y ninguno está en rojo, el resultado es `checks_timeout` (`presubmit.gate_verdict`, por el campo `timed_out` de la fila): no empuja, no gasta cupo y la pregunta dice qué chequeo y cuántos segundos; la entrada registra `gate_tier` (`delivery` o `all`) y un `checks_red` sin esa clave no gasta cupo. Cuando la decisión del dueño no deja ningún `spot` (la regla (d), un enlace Markdown `[NNNN](…/NNNN-slug.md)`, reescribió toda referencia, por ejemplo una fila de índice), no hay pase de modelo: el sistema hace el commit mecánico, corre una vez los chequeos de entrega sobre él, comprueba con `adr_collision` que no quede colisión y recién entonces empuja con lease; un chequeo en rojo, un rechazo del testigo o de rutas termina `checks_red`, nunca `applied`, y las líneas reescritas no se reordenan (un índice cuyos chequeos exigen orden termina `checks_red`). `stale_moves` es solo que el master se movió desde la pregunta o que los `moves` de la regla cambiaron; el resto de las causas tiene su resultado propio (`git_failed`, `no_collision`, `ambiguous`), ninguno gasta cupo de decisión (GH-582). La pregunta dice que la regla reescribe las líneas y que una `Decision:` las aplica sin pase de modelo solo cuando el cálculo decidido no deja `spots` y sí líneas reescritas; si no se pudo calcular, conserva «Fix by hand».
_Avoid_: rescate, merge manual
_Campo_: sin término de arte

Desde GH-588 el aterrizaje actúa solo sobre la Cabeza del orden de aterrizaje: un pull request que espera su turno solo recibe `wait` o `none` (ADR-0090).

Desde GH-611, si el producto nombra sus ADR por fecha (`adr_naming: dated`), el paso `renumber` renombra el ADR numerado que choca a `<aaaammdd>-<slug>.md` y regenera los documentos, sin preguntar ni nunca `apply_adr_decision` (ADR-0094, que enmienda el ADR-0049).

**Tramo aterrizado**:
Un prefijo estricto, en orden topológico y cerrado bajo `depends_on`, de las subtareas aprobadas de una tarea cuyo aterrizaje se agotó, que el sistema arma desde master y mergea en un pull request propio (`closes_issue=False`, fuera de `pull_request`) antes de reiniciar (ADR-0048, addenda GH-297). Cada unidad del tramo cumple `review_carries` contra lo que master cambió y ninguna toca las rutas del trabajo del integrador; lo que queda sigue en el pull request principal. Si ningún tramo es posible, el reinicio dice por qué con un motivo cerrado (`single_unit`, `no_clean_slice`, `slice_refused`, `unreadable`).
_Avoid_: parte, partida
_Campo_: sin término de arte

**Pase final de importantes**:
El paso que, antes del merge, reabre las unidades dueñas de los hallazgos `important` abiertos de la tarea (y la unidad revisada para los de alcance de plan) para una sola pasada de Developer y revisión. No es devolución: no cuenta para el límite del par, y su entrada en el historial de devoluciones lleva la marca del aterrizaje. Cuenta cuando la re-entrega lo resuelve; lo que sigue abierto después aterriza y se lista en el comentario del merge. Puede correr antes de abrir el pull request (ADR-0053, enmienda GH-354): cuando la revisión final aprueba con importantes `owned`/`plan` abiertos, el nodo `fix_important` reabre las unidades antes de `full_checks`; su entrada en `landing` lleva `before_pr: true` y gasta el mismo presupuesto de un pase, antes o después del pull request.
_Avoid_: devolución, segundo fix
_Campo_: sin término de arte

**Sincronización no lograda**:
Un paso `sync_master` del aterrizaje cuya entrega volvió con un head que no contiene el sha del upstream para el que se despachó. Se cierra (`closed_at`, con su costo) y dice qué le faltó (`lacks`), pero no queda resuelta: `resolved_at` lo lleva solo una sincronización cuyo head contiene ese sha. Cuenta, por sha de upstream, contra su propio tope; agotado, el paso es el diagnóstico. Una sincronización con conflicto cuenta además, por sha de upstream, contra su propio tope (nunca contra los pases del modelo); la que sigue a un veredicto `sync` está exenta de ese tope, pero no del de sincronizaciones no logradas.
_Avoid_: sincronización resuelta, reintento
_Campo_: sin término de arte

**Falla que no es código**:
La causa de un rechazo de aterrizaje que ningún cambio de código arregla: `pr_body` (el check declarado por el stack falló en su paso `api_breaks` y el cuerpo del pull request no tiene la línea del producto) o `ci_not_run` (el CI no corrió y la cabeza no toca su definición). Se decide por el nombre del check y del paso, nunca por el texto de un log; con una causa así el aterrizaje no diagnostica, no parte en tramos ni reinicia la tarea.
_Avoid_: fallo de CI, flaky
_Campo_: sin término de arte

**fix_pr_body**:
El paso del aterrizaje, sin modelo, que escribe en el cuerpo del pull request la línea que el producto exige, lo cierra y lo reabre para que CI corra con el cuerpo nuevo. Una vez por cabeza y solo con las corridas completas; `resolved_at` es la reapertura.
_Avoid_: arreglo del PR, re-run
_Campo_: sin término de arte

**Barrido de partidas**:
El pase del poller, una vez por vuelta, sobre los padres `split` abiertos con todas sus partes registradas. Primera mitad, el reapunte: reapunta las líneas `Blocked by:` de los dependientes abiertos de cada padre que aún no tiene `split_repointed_at`; lee una sola vez la lista de issues abiertos (`open_issue_refs`) y escribe esa clave con `record_closure` solo tras un pase completo; un límite de tasa, un tracker inalcanzable o un tiempo agotado terminan la vuelta sin registro. Segunda mitad, el cierre: juzga solo al padre cuyas partes ya no están en la cola (con una parte en la cola no hace ninguna llamada por ese padre), lee el estado de cada parte (una lectura por parte y vuelta) y el veredicto de bloqueo solo de las cerradas como completadas, y `rules.split_parent_state` lo resume leyendo el motivo de cierre antes que el veredicto, de modo que una parte cerrada como no planeada nunca cuenta como hecha. Tres estados: `done` (todas las partes completadas y resueltas: reapunta una vez más, registra `split_closed_at` con `record_closure` y solo entonces cierra el issue del padre con un comentario que lista cada parte con el pull request de su propio documento, `split again (see #N)` o `no PR recorded`; un registro que no se pudo escribir significa que no se cierra, y con el registro ya escrito la vuelta siguiente solo reapunta y cierra), `waiting` (cualquier otra cosa, una duda incluida: no hace nada) y `abandoned` (alguna parte cerrada como no planeada: publica un solo comentario en el padre, terminado en `<!-- agentic-split-abandoned: <id> part <k> -->`, y registra `split_abandoned_at`; una escalación por padre, sin etiqueta, y el comentario ya existente se reconoce por el marcador si el corte llegó antes del registro). Un padre escalado se sigue juzgando con todas sus partes cada vuelta, así que una parte reabierta y fusionada todavía lo lleva a `done`. Antes de reapuntar, registrar o cerrar, ambas mitades piden `pull_request.carriers` sobre la misma lectura de `open_issue_refs` (GH-1104): un portador es un issue abierto que lleva el marcador `agentic-closes` del padre como línea entera, fuera de un bloque de código, y que no es el padre ni una de sus partes registradas. Mientras exista un portador el barrido ni reapunta, ni registra, ni cierra (tampoco a un padre que ya tiene `split_closed_at`): el merge del portador lo cierra, y un portador cerrado, también como no planeado, deja de serlo. Una lectura fallida retiene al padre; la línea `agentic: split: GH-N: close held by #M` es salida del poller, no una métrica. Las dos claves son cadenas escalares ISO UTC. Con todos los padres cerrados o registrados no hace ninguna llamada. Sus líneas `agentic: split: GH-N: K dependents re-pointed`, `parent closed` y `part K abandoned, escalated` son salida del poller, no una métrica.
_Avoid_: barrido de splits, reapuntador
_Campo_: sin término de arte

**Barrido de worktrees**:
El pase del poller, una vez por ronda, que quita los checkouts bajo `.agentic/worktrees` de las tareas cuyo issue está CLOSED. Corre al final de la ronda, después de `execute` y antes del espejo del tablero, fuera de `registry.exclusive()`, si la ronda no está retenida o la retiene el volumen del producto (`rules.sweeps_when_held`), no es `dry_run` y el bucle pasó su `SweepCarry`; nunca termina la ronda. Quita `GH-N`, `GH-N.<subtarea>`, `merge-GH-N` y `slice-GH-N`: `task_of` los reconoce con `^(?:(?:merge|slice)-)?(GH-\d+)(?:\..+)?$`, y cualquier otro nombre (`integration-<hex>`, `perf-*`, `playbook`, EVAL) no tiene tarea y nunca se quita, como tampoco una rama: las ramas nunca se borran. Solo `verdict` con el estado exacto CLOSED quita; cualquier otro estado, o ninguno legible, deja la tarea. Los topes son `SWEEP_READS_MAX` = 10 lecturas del tracker por ronda y `SWEEP_WALL_S` = 30 s; el cursor es un número de issue y avanza por ronda. Cada resultado se recuerda y la tarea no se vuelve a mirar hasta que vence su TTL (`MEMO_TTL_ROUNDS`, en rondas): `open` 30 (`OPEN_TTL_ROUNDS`), `held` 30 (`HELD_TTL_ROUNDS`), `dirty` 30, `removal_failed` 30, `read_failed` 5, `removed` 0, `dead_lock_taken` 0 y `no_space` 1. Un `OSError` con `ENOSPC` o `EDQUOT` es `no_space`: detiene la ronda y rebobina el cursor a esa tarea (`rewind`); cualquier otro es `removal_failed`. Se hace bajo el lock de la tarea (`lock.acquire(task, "sweep")`): uno vivo es `held` y la tarea se deja; el de un proceso muerto se toma y se dice, con lo que se pisa la evidencia que dejaba. Una tarea en `busy` (el `registry.live()` fresco del producto, más los issues de todas las acciones de la ronda, como `GH-N`, armado después de `execute`) se salta sin memo, así que la ronda siguiente la vuelve a mirar. Un checkout con cambios en archivos seguidos, o cuyo estado no se pudo leer, deja la tarea entera (`dirty`); los archivos sin seguimiento no cuentan y se pierden al quitar el checkout, como los commits solo en cabeza separada. Dice cada causa una sola vez por proceso (`removal failed`, `kept`, `took over the lock`) a través del par `said` de la memoria, y la línea `agentic: poll: worktrees: not swept while held` a través de `SweepCarry.held_said`, que nada borra; la memoria vive solo en el `SweepCarry` del bucle y un reinicio del poller la pierde. El otro camino es el del merge: `release_after_merge` quita los worktrees de la tarea que el sistema acaba de fusionar y, si falla, deja un `worktree_release_lapse` (`git_failed` o `os_error`) en el documento, un registro que ninguna decisión lee (ADR-0052, adenda GH-824). Sus líneas `agentic: sweep: …` y `agentic: poll: worktrees: …` son salida del poller, no una métrica.
En el código se llama `sweep` y `SweepCarry` (`application/worktree_sweep.py`), `SweepMemory`, `due`, `task_of`, `verdict`, `checkout_fate`, `space_outcome`, `rewind` y `MEMO_TTL_ROUNDS` (`domain/worktree_sweep.py`), y `sweeps_when_held` (`domain/rules.py`).
_Avoid_: limpieza de worktrees, recolector de worktrees, barrido de ramas (las ramas no se borran)
_Campo_: sin término de arte

**Bloque de spec**:
El texto constante, por grupo de roles, que la tabla `SPEC_BLOCKS` nombra y que se agrega al prompt de sistema después del playbook y de los tiers, cubierto por su hash. Solo entra cuando la tarea tiene spec, la tabla nombra al rol y el llamador no pasa su propio `prompt`; con la tabla vacía no se lee ningún archivo. No es la porción aprobada, que entra solo por `context_for` (ADR-0096, adenda GH-718). Se lee de una instantánea tomada al construir el adaptador, y el preflight rechaza el que tenga nombre inválido, falte, contenga `{{` o una línea de valla.
En el código se llama `spec_block` y `spec_block_names` (puerto `Prompts`), `block_name_ok` y `block_refusal` (`domain/spec_brief.py`).
_Avoid_: porción de spec (es otro término: el dato de la tarea, nunca el prompt de sistema), plantilla
_Campo_: sin término de arte

**Entrega desde Spec**:
La ruta de una tarea cuyo issue trae en columna 0 una línea `Spec: <ruta>[#<rebanada>]`: una feature se entrega desde una Spec aprobada que el dueño ya escribió, sin pasar por la definición. Spec, Rebanada y Lectura de la spec son términos del glosario de Conocimiento y acá solo se citan. Está encendida en producción: `agentic/composition.py:_ports` cablea `GitSpecReader` y `DomainSpecValidator`, y `spec_delivery.honoured` da `True` solo con los dos puertos. La tarea es una entrega desde Spec cuando `state["spec"]` no está vacío (`rules.spec_delivery`, el único predicado; no hay otra bandera). `classify` corre `spec_intake` antes de PjM: sin línea no lee nada; con ella lee la Spec en el commit de `upstream()` y la valida con `owner_login`. Un rechazo cuesta cero corridas de PjM, salvo `spec_type`, y pausa la tarea con clase `classification` y `spec_refusal {cause, detail}`, con `cause` en `SpecRouteCause` (`spec_line_malformed`, `spec_unreadable`, `spec_invalid`, `spec_unapproved`, `slice_unknown`, `slice_missing`, `spec_type`) y una frase fija por causa. Sin `owner_login` la causa es `spec_unapproved` con detalle `owner_login`. La Spec se conserva solo para `feature`: PjM corre una vez, y si tipifica otra cosa la tarea escala con `spec_type` antes de escribir `type` y la ruta. Las banderas `touches_ui` y `touches_copy` salen de `spec_state_patch` (`derive_flags` sobre las pantallas de la rebanada) y reemplazan lo que proponga cualquier rol. `rules.definition_entry` manda la tarea con spec directo a `plan`. En una reanudación la línea se relee del issue por `Inbox` (`spec_delivery.body_source`, GH-809), así que arreglar la línea del issue basta. `spec_delivery.protected` marca la ruta de la Spec de la tarea como el archivo que ninguna unidad cambia sin que se vea; es aparte de `forbidden_paths`, que no la conoce a propósito. `spec_guard.check_at` compara la Spec en la cabeza con la registrada: si cambió (`spec_changed`) o no se lee, la revisión (`review.py`) no llega a un revisor y deja la fila bloqueante `spec-scope` y la pausa. `spec_delivery.spec_carry_ok` (`landing_plan.py`) deja arrastrar una unidad sobre una cabeza movida solo si su revisión sigue valiendo y la Spec está intacta en la cabeza nueva.
En el código se llama `rules.spec_delivery`, `spec_intake` (`application/classify.py`), `SpecRouteCause`, `spec_refusal`, `spec_state_patch`, `rules.definition_entry`, `protected`, `spec_changed` (`application/spec_guard.py`), la categoría `spec-scope` (`application/review.py`) y `spec_carry_ok`.
_Avoid_: ruta de spec, modo spec
_Campo_: sin término de arte

**Extracto de logs de CI del chequeo completo**:
Lo que lee el Developer que reabrió un `full_checks` rojo juzgado por el CI (`ran_on == "ci"`) sobre la cabeza que tiene delante: los nombres de los tests que fallaron y el primer error de cada uno, de los jobs fallidos, dentro de los topes `CI_LOG_*` y detrás del aviso de dato no confiable. Lo decide `full_checks_excerpt_due` (`read`, `dispatch` o `none`) y lo arma `developer_excerpt`, con una sola lectura por invocación del nodo, en un hilo, antes de `run_role`; llega solo por `extra_input` y el nodo no escribe estado. Una corrida `ci_dispatch` (la del workflow de la base sobre una cabeza no confiable) no se lee: el Developer recibe una línea fija. Una lectura fallida dice `log no leído: <causa>` y nunca cambia el veredicto, la devolución ni el escalado. `full_checks_reads` guarda por lectura `{version, head, jobs{job, link, bytes, cause}, tests?}`, con hashes cortos de los ids de tests fallidos y nunca texto de un log. `repeated_ci_failure` compara la lectura nueva con la anterior de otra versión por solapamiento (al menos la mitad del conjunto menor), y un conjunto ilegible, truncado o no reconocido es `unknown`. La frase de repetición (`repetition_for`) lleva solo números de versión, está atada al registro `full_checks` vigente y llega al Developer una vez: en la sección `full_checks` o, cuando esa sección no le llega, en `extra_input`.
_Avoid_: log de CI, lectura de CI
_Campo_: sin término de arte

**Hijo apilado**:
La tarea cuyo pull request se construye sobre la rama de su padre y por eso nunca se mergea antes que él. El registro `stack_parent` del documento (`issue`, `task_id`, `head`, `started_at`) lo lee solo `stacking.parse_stack_parent`; `stacking.facts_of` arma los `StackFacts` sin leer (`None` si el documento nunca fue apilado, lo que no hace ninguna lectura) y `stack_facts` los lee de git y del tracker. `stacking.refusal` es la única tabla: `stack_parent_unmerged` (el padre no llegó al upstream o no se sabe), `stack_restack_due` (llegó y el hijo debe tomar el upstream una vez) y `stack_base_orphaned` (registro ilegible, o padre cerrado cuyo head registrado quedó fuera de su merge de cierre). Supone que el repositorio mergea con commit de merge: un squash o rebase del padre deja al hijo huérfano. Las decisiones del arranque apilado están en la ADR-0104. Espera acotada de una cabeza que no se puede traer (GH-885): el registro `stack_unfetchable` (`{head, since}`) lo escribe solo `stacking.unfetchable_patch` y lo lee solo `parse_unfetchable`; desde la primera ronda que ve una cabeza (la del padre o la del hijo) que `fetch_commit` no trae, el hijo espera al menos 12 h (`STACK_UNFETCHABLE_WAIT`), sea cual sea el estado del issue padre. El reloj no corre mientras la tarea está escalada y cada liberación empieza una espera nueva; al vencer, el hijo escala con clase `questions` (`escalate_stacked`) cuando llega a la Cabeza del orden. `fetch_commit` no distingue una cabeza ausente de una descarga fallida. La escribe el poller (`_record_unfetchable`), nunca en una ronda retenida ni para una tarea ocupada o con lock. `stacking.stacked` (¿hay registro?, ilegible incluido) y `stacking.stacked_on` (el issue del padre, solo con registro legible) son vistas de `parse_stack_parent`. Un hijo apilado deja `stack_restacks` (`StackRestack`: una fila por `sync_master` cerrado, que `landing.restack_close` arma con `landing.restack_row`, único llamador fuera de tests) y `stack_pauses` (`StackPause`: lo que esperó a su padre, con `resumed_at` sellado por reemplazo); nunca son métricas, etiquetas ni atributos de span. En la fila, `conflict` es que el rechazo de la entrada está en `CONFLICTING_SYNC_REFUSALS` (la misma lectura que el presupuesto de syncs en conflicto, no si git chocó), `cost_usd` es todo el gasto de la tarea en la ventana (intentos fallidos y muestras residuales incluidos) y `tokens` suma solo los `RoleRun` de `runs[runs_base:n]`, por lo que ambos números no concilian; sin `tokens` significa «no medido», nunca cero. `stacking.pause_cause` recorre la cadena de padres (`ParentLink`, que arma `stack_facts.parent_link`) y dice si el hijo espera: `parent_escalated`, `parent_stopped`, `parent_abandoned`, `unreadable` o `none`; `pause_note` da el texto, y el poller lo retiene (`application/stack_hold.py`, ADR-0103): mientras `pause_cause` de su cadena no es `none` no se lanza, retoma, mergea ni aterriza, y su issue recibe una sola Nota al tracker por episodio, `pause_note` más el marcador `<!-- agentic-stack-pause: <padre> <causa> <k> -->`, con una fila abierta en `stack_pauses`. La nota, la fila y el sellado de `resumed_at` se escriben solo con escritor libre (sin corrida viva ni lock vivo); al volver la causa a `none` el sellado va antes de los gatherers, y el tiempo retenido nunca cuenta como quietud.
Juicio del padre apilado (GH-858): la clave `stacking` del stack (booleana, falsa por defecto, ausente en apostrophe, `true` en `.agentic/stack.yaml` de agentic-system y fuera de toda huella) la expone `Stack.stacking(revision)`, y se lee en un solo lugar: el juicio del lanzamiento en `gather_launches`, sobre la punta del upstream traída. Apagarla detiene el apilado nuevo y no reubica a los hijos vivos. `poll._blocked`, solo si recibe el memo `ParentMemo` (solo `gather_launches` lo pasa), mueve el único bloqueante abierto a `BlockerReport.stacked_on` (un número de issue, nunca un sha, fuera de `__bool__`) cuando su documento está `ready_for_review` con cabeza aprobada, sin `stack_parent` propio (profundidad 1), con el mismo marcador `agentic-split` en ambos cuerpos y la cabeza aprobada contenida en su rama remota; toda duda lo deja en `open`. `ParentMemo` guarda por `(padre, cabeza aprobada)` uno de tres resultados (`stacked`, `not_stacked`, `doubt`) y la bandera de un solo sentido `origin_failed`: tras la primera falla remota de la ronda no se hace otra lectura remota. La lectura usa `remote_tip(..., bounded=True)` y escribe solo en `refs/agentic/stacking-tips/<rama>`, desde el poller que tiene `LOCK_KEY`; nada la borra todavía. El pase de huérfanos no juzga bloqueantes de un documento con `stack_parent` legible.
Arranque apilado (GH-858, interruptor encendido en agentic-system): `stacking.start_ref` (puro) decide `Upstream`, `Parent(head)` o `Wait(causa)`, con la causa del conjunto cerrado `StackWaitCause` (`parent_not_ready`, `head_not_carried`, `parent_paused`, `unreadable`). `application/stacked_start.py` es el único que lee los hechos del padre, llama a `start_ref` y arma el parche del documento: la única escritura (y borrado) de `stack_parent`, con `Parent` que lo escribe, `Upstream` que lo borra y `Wait` que no escribe nada, siempre en el orden `start_ref` -> parche -> creación de la rama. `decide` es la puerta de `agentic run`, antes de archivar y de cualquier escritura del documento, en el primer lanzamiento y en `--fresh` (el reinicio de aterrizaje incluido); `branch_start` es la creación de la rama (`checkouts.task_checkout` solo lee el registro y le pasa a `Workspace.task_checkout` el sha ya traído, fuera del lock de git). La pista del lanzamiento (`StackHint`: padre y cabeza que vio el juicio) viaja en el registro de intentos del poller y solo nombra al padre: la puerta lee los hechos de nuevo. Sin pista, el arranque es el de siempre; un `--fresh` sin pista sigue el `stack_parent` legible del documento anterior sin leer el interruptor. La base que se anota para la rama es la cabeza del padre, así que revisión y `actual_size` miden solo la parte. Un `Wait` (en la puerta o al crear la rama) no escribe documento, rama ni worktree, no escala ni agrega `pause_log`: sale con `STACK_WAIT_EXIT` (3) y la línea `agentic: stack: GH-N waits on #P (<causa>)`; el calendario de intentos espacia el reintento.
Retención del hijo sin rama (GH-858): `stacking.pause_cause` gana `parent_not_ready`, y `stacking.unstarted_cause` (pura, sobre la respuesta de `start_ref`) la deduce para un hijo con `stack_parent` y sin rama: `Wait(parent_not_ready)` y `Wait(head_not_carried)` dan `parent_not_ready` (el padre dejó de estar listo o su rama remota no lleva la cabeza registrada); `Wait(parent_paused)` y `Wait(unreadable)` dan `unreadable`; `Parent` y `Upstream` dan `none`. `stack_facts.parent_facts` es el único que calcula «padre listo» y lo usan `stacked_start` y `stack_hold`. `stack_hold.compute` mira primero `pause_cause(cadena)` y solo si da `none` y el padre no llegó al upstream lee la rama del hijo; toda lectura fallida es `unreadable`, nunca `none`. La retención nunca lee el interruptor: cubre todo documento con `stack_parent` legible aunque el interruptor esté apagado. Es el criterio de quién gasta retomas: un hijo sin documento espera en el calendario del lanzamiento; uno con documento queda retenido con una nota por episodio y no gasta retomas. Profundidad 1: un bloqueante con `stack_parent` propio, legible o no, nunca es padre apilado.
_Avoid_: pila de PR, rama dependiente
_Campo_: sin término de arte

**Memo de pila** (`StackMemo`):
Los mapas de lecturas de una ventana de decisión que `stack_facts` recibe sin valor por defecto y que nunca es global de módulo: existencia por sha (`fetch_commit`), estado y merge de cierre por issue, y tres de ascendencia con clave `(cabeza del padre, referencia)` (tip, cabeza del PR, merge de cierre). Dura una ronda en el poller y una decisión por llamada a `assess_merge` en `land` y `resume`; nunca se arrastra entre rondas. En el verbo `merge` dura una llamada a `merge_task`, compartido por sus nuevas decisiones (GH-876).
_Avoid_: caché de pila
_Campo_: sin término de arte

**Borrador de Spec**:
El archivo `docs/specs/<yyyy-mm-dd>-<slug>.md` con `status: draft` que la definición escribe al final cuando una feature de la ruta `full` no trae spec y no corre dentro de una evaluación (`rules.spec_fallback_due`, el único predicado). PM devuelve solo el cuerpo (`spec_draft`, sin front matter, sin `status`); el sistema, nunca un rol, arma el archivo (`spec_delivery.draft_path` y `draft_text`), lo valida por el puerto `SpecValidator` (`draft_reading`: el borrador debe leerse `spec_unapproved`), lo commitea en la rama de la tarea y lo registra en `state["spec_draft"]`, aparte de `state["spec"]`. El registro tiene cinco resultados: `written` (con `path`, `sha256` del cuerpo y `commit`, el sha completo en que el archivo tiene exactamente ese texto), `invalid` (el cuerpo trae su propio front matter, no se puede hashear o el validador lo rechaza; no se escribe nada), `unvalidated` (sin puerto validador; no se escribe nada), `absent` (PM no devolvió cuerpo) y `split_proposed` (con `sha256`: la vista previa aprobada tenía más de una rebanada; no escribe ni borra un archivo; un borrador escrito antes sigue en la rama). `split_proposed` no es una Partida: quien decide si la tarea se parte sigue siendo la puerta de tamaño del plan. Sin un login válido o sin un instante legible la vista previa se omite y el borrador es `written`. El primer borrador con más de una rebanada se devuelve a PM una vez, con la instrucción de plegarlo a una rebanada o devolverlo otra vez con varias; desde la segunda llamada del chequeo se registra `split_proposed` (`draft_retry`). Hueco conocido: un intento que falla antes de llegar al chequeo (esquema, turno cortado, atasco) no cuenta como llamada. Un borrador inválido no se devuelve a PM ni escala: la tarea sigue a `definition_ready`. Si la tarea vuelve a la definición escribe en la ruta registrada o en su propio borrador ya presente, y nunca crea un segundo archivo. Nada lo lee hasta la parte de aprobación.
En el código se llama `spec_fallback_due`, `draft_reading`, `draft_body_refusal`, `draft_retry`, `draft_outcome`, `draft_cause`, `draft_path`, `draft_text`, `SpecDraftRecord`, `spec_draft` y `application/spec_draft.py`.
_Avoid_: spec generada, spec aprobada (un borrador nunca lo está: solo el sistema escribe `status: approved`, y solo con la aprobación del dueño)

### Avisos por mail

**Notificador**:
El caso de uso del poller que manda los Avisos y el Resumen diario por mail (`notify.poll_round`). El bucle del poller lo llama una vez por ronda, solo si el Notificador existe y la ronda no es en seco. Lo enciende únicamente `AGENTIC_NOTIFY_EMAIL_TO`: si falta o está en blanco no hay Notificador y no se arma ninguno de sus puertos. `AGENTIC_NOTIFY_EVENTS` es una lista separada por comas con los nombres exactos, que distinguen mayúsculas, `waiting`, `release` y `digest`; vacía o ausente enciende las tres clases, un nombre desconocido se ignora y se dice una vez por proceso, y una lista sin ningún nombre conocido no enciende nada. `AGENTIC_NOTIFY_DIGEST_HOUR` es la hora del Resumen diario (`DEFAULT_DIGEST_HOUR`, 20). Las variables `AGENTIC_NOTIFY_SMTP_*` configuran el servidor, y las credenciales salen solo del entorno. Un SMTP incompleto o inválido no lo apaga: el envío falla, la ronda termina en la primera falla de un puerto, guarda `failed_at` una sola vez y la ronda siguiente se abre pasados `NOTIFY_RETRY_AFTER` (15 minutos). No actúa en una ronda en seco, en `agentic eval` ni en el smoke de stage0, si le falta cualquiera de sus miembros, si el origen del repositorio no se puede leer (se reintenta pasados `NOTIFY_RETRY_AFTER`) ni si ninguna clase conocida está encendida; una ronda retenida no lo frena. Una ronda manda como mucho `SENDS_PER_ROUND` (5) mails, en este orden: primero los avisos de espera, después los de aterrizaje, cada uno guardado antes del siguiente; los que no entran esperan a las rondas siguientes. El Resumen diario entra solo si los envíos de esa ronda eran menos de 5. Cuánto atrás se le debe un aviso lo dice el Horizonte de avisos (`NOTIFY_HORIZON`, siete días).
Lo que sale de la máquina va todo al único destinatario de `AGENTIC_NOTIFY_EMAIL_TO`. El aviso de espera lleva el número, el título y el enlace del issue; la pregunta, la respuesta recomendada y las opciones de la tabla cerrada de escalados, con el costo en USD solo donde una de esas plantillas lo pide y se conoce; el motivo del escalado (texto libre del rol) y, para una desviación del dibujo, las filas abiertas. El aviso de aterrizaje y el resumen llevan números, títulos y enlaces de issues y pull requests, y el resumen suma el motivo de las tareas pausadas. Todo campo pasa por `clean` y `html.escape`, y los enlaces se arman solo desde una URL de repositorio validada y números enteros.
Costo por ronda abierta: una lectura de la bandeja propia (`tracker.queue`) con `waiting` o `digest`, más la carga de esos documentos, y hasta dos búsquedas de actividad (`closed_issues` con `release` o `digest`, `merged_prs` con `digest`), cada una con tope de `RAW_LIMIT` filas; en total hasta tres llamadas `gh`, que cuentan en la Línea del presupuesto GraphQL. Ninguna corre en una ronda cerrada por `retry_due`. El costo crece con el tamaño de la bandeja, no con el historial.
No agrega ninguna señal de medición. Sus líneas del poller llevan el prefijo `notify:` y solo traen contadores o nombres de excepción, nunca valores del entorno ni texto de `gh` o del remoto. Lo que recuerda vive en el Registro de avisos, un archivo por producto junto al registro de corridas.
_Avoid_: mailer, alertas
_Campo_: sin término de arte

**Aviso**:
Lo que el notificador le debe a una persona por un hecho de una tarea, y nunca cómo se manda. Su identidad es una `EventKey`: la clase (`waiting`, una pausa que espera a un humano, o `release`, un aterrizaje), el producto, el issue y el instante UTC que lo originó; la clave rechaza al construirse un instante sin zona o con otro offset, un issue que no es entero positivo, una clase desconocida y un producto que no es slug, y nunca normaliza. `waiting_event` lee la época actual de la tarea y, como mucho, una anterior, siempre a través de `rules` (`current_epoch`, `previous_epoch`, `escalation_at`, `pause_kind`) y nunca el `pause_log` directo: da `WaitingEvent` con acción `send` si la última escalación de la época actual es de un humano, `superseded` si el documento está cerrado o si esa pausa ya se reanudó, y nada para una época externa (la retención de formato agotada incluida). `release_event` lee un `SplitFacts` (padres, `split_closed_at` y partes `PartFact`, validados al construirse, que el llamador carga) y da `ReleaseEvent`: una tarea con un padre conocido queda `covered`, siempre, aun una parte intermedia ya cerrada; solo una raíz con `split_closed_at` emite `send`, con sus hojas fusionadas aplanadas; una tarea sin padre ni partes emite `send` si se fusionó sola y `rules.touches_person` dice que toca UI o copy; un `split=None` (hechos que no se pudieron leer) no da nada y nunca se lee como «sin padre» (ADR-0106). La única composición de «vence» y «su clave no está registrada» es `_unrecorded_due`, que comparten `pending` y `digest_event`. Lo usa el Notificador.
_Avoid_: notificación (a secas: aquí es la deuda, no el mensaje enviado), alerta, Clave de notificación (la identidad es `EventKey`; la del resumen, `DigestKey`; `NotifyKey` es solo su unión en el código)
_Campo_: sin término de arte

**Resumen diario**:
El aviso que junta el día de un producto, con clave `DigestKey` (producto y fecha local, nunca un `datetime`) y a la hora local `DEFAULT_DIGEST_HOUR` (20). `digest_hour` lee la hora configurada: un entero (no booleano) de 0 a 23 o un texto de uno o dos dígitos ASCII con ese valor; todo lo demás es `DEFAULT_DIGEST_HOUR`, sin normalizar y sin lanzar. `digest_event(now, tz, hour, record, product)` da un `DigestEvent` (la clave y el instante UTC) o nada: calcula `datetime.combine(fecha_local, time(hour), tzinfo=tz)` con `fold=0`, lo pasa a UTC antes de cualquier comparación y lo da solo si ese instante es menor o igual a `now` y `_unrecorded_due` se cumple; cualquier `Outcome` registrado para la clave cuenta como ya resuelto. Lanza `ValueError` si `now` no es UTC (el ingenuo incluido) o si `hour` no está en 0..23. Solo cuenta la fecha local de hoy: si el poller estuvo caído desde la hora del resumen hasta pasada la medianoche local, ese resumen se pierde. Por contrato `DigestEvent.key.local_date` es la fecha local de `now` usada en el cálculo, nunca la del instante resultante. Ningún resumen vence con un instante UTC menor o igual a `started_at`, y eso lo garantiza `due` sin regla de fecha propia: activar a las 21:00 con hora 20 no da resumen, activar a las 19:00 da uno a las 20:00 del mismo día. Un resumen nunca es `unbuildable`, `covered` ni `superseded`.
_Campo_: digest — de los correos de resumen (GitHub, Slack)

**Horizonte de avisos**:
Cuánto atrás se le debe un aviso: `NOTIFY_HORIZON`, siete días. Un solo borde, `_cutoff(now)`, lo comparten `due` (un instante vence solo si es posterior al corte y a la activación) y `prune` (descarta la `EventKey` anterior al corte y la `DigestKey` cuya fecha local en `tz` es anterior a la fecha local del corte). Sin activación (`started_at`) no vence nada, de modo que el historial viejo nunca manda mails.
_Campo_: sin término de arte

**Registro de avisos**:
`NotifiedRecord`: lo que el notificador recuerda, sin ningún campo de texto libre. `started_at` es la activación (`start` la sella una sola vez), `failed_at` la última ronda fallida y `activity_read_at` hasta dónde llegó la lectura de actividad; `keys` guarda cada clave ya resuelta con su `Outcome`: `sent` lo escribe la entrega tras un envío logrado, `superseded` lo escribe `waiting_event`, `covered` lo escribe `release_event` y `unbuildable` el armado del mensaje de un evento, nunca de un resumen (`digest_event` nunca lo escribe). `superseded` es definitivo para su clave dentro del horizonte. `retry_due` abre la ronda sin una falla o pasados `NOTIFY_RETRY_AFTER` (15 minutos) de la última: compuerta de la ronda, no de los eventos, y por eso no es parte de `pending`.
_Avoid_: Memoria de lo notificado
_Campo_: sin término de arte

**Memo de cierres** (`TerminalMemo`):
Lo que el poller recuerda entre rondas de los bloqueadores cerrados cuya lectura ya decide el veredicto, por número de issue y solo en la memoria del proceso (nunca un archivo ni una clave del documento). `record(memo, número, estado)` guarda un `Closure` (`state_reason` y `closing_merge_commit`) solo si el issue está `CLOSED` con `NOT_PLANNED`, o `CLOSED` con `COMPLETED` y un commit de merge no vacío; todo lo demás (`COMPLETED` sin commit, una razón desconocida, `OPEN`) no se guarda y se lee cada ronda. `served(memo, número, vista)` devuelve el cierre solo si el listado de abiertos de esa misma ronda se leyó completo y no nombra el número; si lo nombra (el issue se reabrió) borra la entrada y devuelve nada, y el bloqueador se lee en vivo. `OpenView` es esa prueba de la ronda (el memo y los números abiertos): `run_once` la arma solo si `read_open_refs` no falló ni quedó cortado (`refs_note` vacío) y la ronda no es `starts_nothing`; sin ella nada se guarda ni se sirve. Solo `_blocked` de `gather_launches` y `gather_orphans` la reciben: el barrido de padres divididos (`_part_verdict`) lee siempre en vivo. `_blocker_verdict` juzga igual en vivo, con o sin memo, el `merge_commit` del documento, sus estados registrados y el ancestro del upstream. No se guardan los padres divididos cerrados ni los bloqueadores `tracker_only`, porque su cierre no trae commit. Diferencia conocida: un bloqueador `NOT_PLANNED` borrado o transferido mientras el poller corre sigue dándose por resuelto hasta reiniciarlo; los cerrados por merge se siguen juzgando por ancestro.
_Campo_: sin término de arte
