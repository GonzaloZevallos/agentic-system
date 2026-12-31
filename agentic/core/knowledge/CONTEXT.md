# Conocimiento de producto

Lo destilado y vigente sobre el producto: dónde vive en el repo del producto, cómo se le
muestra a un rol y qué debe dejar una aprobación. Provee al proceso lo que el proceso le
pide; no lo dirige.

## Language

**Conocimiento de producto**:
Lo destilado y vigente sobre el producto, en el repo del producto y fuera de `.agentic/`: una
definición por capacidad (métricas incluidas), los ADRs y el glosario. Lo mantiene PM, salvo
los ADRs, que escribe Tech Lead.
_Avoid_: fuente de verdad, specs
_Campo_: knowledge base — estándar, pero en RAG es un corpus indexado para el agente; el nuestro es documentación que un humano lee y mantiene

**Capacidad**:
La unidad en que se organiza el conocimiento de producto: un archivo por concepto del
glosario del producto, con los jobs que sirve, su comportamiento vigente y sus métricas.
_Campo_: sin término de arte

**Job**:
El progreso que el usuario busca en una situación concreta, escrito como job story:
"Cuando [situación], quiero [motivación], para [resultado esperado]", con los criterios
con que el propio usuario juzga que le salió bien. Es lo primero que se decide en una
feature y lo que gobierna qué comportamiento entra y cuál se descarta; una capacidad
sirve a uno o más jobs, y se acumulan.
_Avoid_: persona, user story, necesidad
_Campo_: job to be done — de innovación y marketing (Christensen); la job story es de Intercom

**Destilado**:
El paso en que PM vuelca lo que una tarea dejó vigente al conocimiento de producto: la
definición de cada capacidad tocada y los términos del glosario. PM devuelve el texto, el
sistema escribe. Ocurre al aprobar el PRD y, en una feature con UI, otra vez en la validación
final de PM, cuando las capacidades se reconcilian con lo entregado (ADR-0075). Toda la prosa
va en español rioplatense. En el código y en los prompts se llama `consolidate`.
_Avoid_: distill (el castellano no confunde, el inglés sí)
_Campo_: sin término de arte. `distill` está tomado: en ML, knowledge distillation es entrenar un modelo chico contra las salidas de uno grande (Hinton, Vinyals y Dean 2015)

**Vocabulario de flags**:
El conjunto cerrado de flags que un rol puede marcar sobre una tarea, con una descripción por
flag. Lo define el producto; el sistema trae un mínimo por defecto que el producto reemplaza
entero.
_Campo_: sin término de arte; es lo que un issue tracker llama label set

**Estándares de ingeniería**:
Cómo debe estar escrito el código del producto: arquitectura hexagonal, DDD táctico con el
lenguaje del glosario, SOLID, patrones solo cuando nombran un problema, tests en costuras
acordadas, tipado estricto. El sistema trae un default que el producto reemplaza entero con
un archivo en su raíz. Los leen Tech Lead y Developer; aplican al código nuevo y al que la
tarea toca, no al que ya existía.
_Avoid_: buenas prácticas, guía de estilo (el estilo lo impone el linter, no este archivo)
_Campo_: coding standards — estándar

**Estándares de diseño**:
Los criterios de diseño del producto: reglas de iconos y texto, captura de diseño, lo que
UX y UI deben respetar. Viven en `DESIGN_STANDARDS.md`, en la raíz del producto. Los leen
entero los cuatro roles de diseño (UX Designer, UX Lead, UI Designer y UI Lead). El sistema
no trae un default: sin el archivo no se entrega nada. Pasar de 300 líneas se avisa en el
arranque; una entrega o un merge que lo hace crecer por encima del tope se rechaza. Ver
ADR-0055 y ADR-0061.
_Avoid_: guía de estilo, design system (el sistema de diseño es el código; esto son los criterios)
_Campo_: design standards

**Estándares de escritura**:
Los criterios con que el producto escribe sus textos de cara a una persona: voz, tono, registro, vocabulario (las palabras del glosario que van en pantalla), límites de largo y patrones por clase de texto, y el catálogo de mensajes si lo tiene. Viven en `WRITING_STANDARDS.md`, en la raíz del producto. Los leen enteros solo Tech Writer y su revisión; el sistema no trae un default y el archivo queda fuera del índice de conocimiento. Sin él, Tech Writer lo dice y propone uno inicial como seguimiento en vez de inventar reglas. Ver ADR-0058.
_Avoid_: guía de estilo, voz de marca (es un documento de criterios, no una identidad)
_Campo_: content style guide / writing standards

**Nombre del producto**:
Cómo se llama este producto, declarado por él en su stack. Es lo que etiqueta cada span y cada métrica de una corrida suya, así que dos productos nunca se suman en un panel. Se declara y no se deduce del checkout: el nombre del directorio cambia si alguien clona con otro nombre y el remoto cambia en un fork, mientras que un archivo versionado viaja con el repo. Es la única parte del stack que vale la del checkout y no la del commit base: dice quién es el repositorio, no qué regía en un commit.
_Avoid_: slug, id de producto, service name (el `service.name` es del sistema, y es uno solo)
_Campo_: sin término de arte; en observabilidad el vecino es una dimensión o un label

**Stack del producto**:
Con qué tecnología se construye y se verifica este producto, declarado por el producto en su repo. Son sus chequeos, los comandos con que declara que su código está sano (tests, linter, typechecker), que corre la puerta de entrega y que el revisor usa para reproducir una objeción; su preparación del entorno; su nombre; y, opcionales, sus escenarios de rendimiento (`performance`: comandos `seed` y `measure`, volumen y límites absolutos, que `agentic perf` mide y que nunca son chequeos), sus `delivery_checks` (el nivel de la puerta de entrega: los chequeos que corre cada entrega; el resto corre una vez por tarea sobre la cabeza integrada), sus `full_on_ci` (los chequeos cuya forma completa corre la CI, sobre la cabeza integrada: una lista no vacía de nombres distintos, cada uno declarado en `checks` y en `affected_checks`; sólo junto a `ci:`), sus `check_budgets` (los segundos que admite para cada chequeo, que el chequeo completo compara; glosario de Proceso: Presupuesto de chequeo), sus `ci_covers` (el job de CI que corre la misma suite que un chequeo local y el patrón de una línea fallida en su salida: si ese chequeo agota su tiempo tras un retroceso de la CI sin veredicto, se difiere a ese job en vez de fallar; ADR-0064, adenda GH-453), su `ci_dispatch` (el workflow de la rama base que se despacha, con la cabeza como entrada, para juzgar una cabeza que toca `.github/` o cuyos pushes no reciben corrida, ADR-0080 adenda GH-531; sólo junto a `ci:`; sin ella la primera corre en local y la segunda escala), sus `verifications` (corridas largas con su `wall_s`, que el Developer pide a `run_check`), sus `check_timeouts` (el tope de pared de un chequeo) y su `not_ready_exit` (el código de salida que dice «el entorno no estuvo listo»; glosario de Proceso: Verificación declarada), el testigo con que dice dónde vive el código que sus chequeos midieron (glosario de Proceso: Testigo del checkout), sus `risk_areas` (las áreas de riesgo propias del producto; ver Área de riesgo), sus `security_paths` (GH-1585: por cada área de la superficie de seguridad (`sign-in`, `permissions`, `tenant-data`, `route-or-input`, `external-content`, `secrets`, `dependencies`, `ci-permissions`), globs propios del producto que sólo se suman a los incorporados; distinguen mayúsculas, `*` cruza `/` y `*/x` no alcanza una `x` en la raíz; se leen del commit base de la tarea, así que un cambio rige desde la tarea siguiente; si al revisar no se pueden leer, cuentan todas las áreas) y `docs` (el comando que regenera la documentación generada y las rutas que posee; suma el chequeo reservado `docs`, ver Documentación técnica), y `generated` (GH-592: una lista de globs de rutas que el producto genera y que no cuentan para el presupuesto de tamaño; se suman a `docs.paths` y a los lockfiles que el sistema da por generados: `uv.lock`, `poetry.lock`, `Pipfile.lock`, `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lockb`, `Cargo.lock`, `go.sum`, `Gemfile.lock` y `composer.lock`; se leen del commit base de la tarea y un glob que encaje con toda ruta se rechaza; glosario de Proceso: Presupuesto de tamaño); `adr_naming` (`numbered` por defecto o `dated`: si el producto nombra sus ADR por fecha, el aterrizaje renombra con fecha el ADR numerado que choca en vez de renumerarlo; ADR-0094); tres claves de la superficie de la tarea (GH-1230; `footprint` en el código), las rutas que se espera que la tarea toque: `hotspots` (globs que agrupan rutas), `footprint_ignore` (globs de rutas que nunca entran en la superficie, como los glosarios y los ADR, que sólo se agregan al final) y `footprint_admission` (booleano, verdadero por defecto: el interruptor de la admisión que mira la superficie; `false` la apaga). Un glob que encaje con toda ruta, o que el comparador de segmentos no pueda leer, se rechaza en la Puerta de arranque, y `footprint_admission` debe ser un booleano de verdad. El poller las lee antes del candado de la ronda (ADR-0115); y `merge_disjoint` (el producto puede optar por que un merge cuya ganancia del master es disjunta del PR confíe en el CI ya visto, bajo la red de seguridad del master; glosario de Proceso: Confianza del aterrizaje; ADR-0045); e `internal_paths` (GH-1457: dos listas de globs, `tests` y `other`, con las rutas que una tarea puede tocar en el camino interno; glosario de Proceso: Ruta interna; ADR-0122). La declaración de `internal_paths` lleva al menos una de las dos listas. Se rechaza en la Puerta de arranque un glob que encaje con toda ruta o que lleve un comodín en su primer segmento, uno repetido, o cualquier otra forma; sin la clave, las dos listas quedan vacías. Todavía no decide nada. El sistema impone las prácticas, nunca la herramienta. Declararlo es obligatorio: un producto que no lo declara no corre, y el sistema no tiene default que una corrida pueda alcanzar. Una clave de primer nivel que un sistema más nuevo declara y este no conoce se ignora, con una advertencia, solo cuando el stack se lee por git; las siete lecturas de permiso (`merge_inert`, `adr_naming`, `merge_disjoint`, `merge_batch`, `stacking`, `footprint_admission` e `internal_paths`) fallan cerradas y leen su valor cerrado (el de `internal_paths` son las dos listas vacías); las claves anidadas y el dominio siguen estrictos (ADR-0112, ADR-0113).
_Avoid_: checks, stack (a secas, cuando se habla del sistema), CI, validaciones
_Campo_: stack — estándar; sus comandos son los presubmit checks del producto

**Área de riesgo**:
Una zona del producto que éste declara en su stack (`risk_areas`) para que PjM la considere al clasificar una tarea, además de las seis que el sistema trae (migración de datos, importes y redondeo, autenticación y sesiones, aislamiento entre inquilinos, borrado de datos de usuarios, ruptura de la API pública). Lleva un `id` (slug en minúsculas con guiones, único, que nunca repite uno de los seis del sistema), una descripción de una línea y, opcional, `paths`: globs fnmatch. Una declaración inválida falla en la Puerta de arranque, antes de gastar nada. Los globs los compara `task_path.risk_hits` con los caminos del diff de cada entrega de un Developer, antes de su revisión y sin gastar modelo: un acierto promueve la tarea de `light` a `full` (Ruta ligera, Promoción); un glob inválido o un diff ilegible nunca cuenta como «sin acierto».
_Avoid_: riesgo (a secas: es lo que PjM marca en una tarea; el área es lo que el producto declara), zona sensible, módulo crítico
_Campo_: risk area; sin término de arte, la clave se llama `risk_areas` en el archivo

**Documentación técnica**:
Los documentos que explican cómo funciona un producto, en Markdown y Mermaid dentro de su repo, en español, con cada afirmación citando el archivo o el símbolo en que se apoya. Hay dos clases: la generada (derivada del código por el comando `generate` que el producto declara en `docs:`, bajo `docs/architecture/generated/`, nunca editada a mano y verificada por el chequeo `docs`, que en el modo `commit` (el default) falla si regenerarla cambia algo y en el modo `validate` (`docs.mode`) sólo falla si el generador falla: la rama nunca compromete lo generado, la Puerta de entrega lo restaura al lado de master y master lo regenera tras cada merge) y la escrita (vistas C4 y secuencias de flujos clave bajo `docs/architecture/`, planificada por Tech Lead y escrita por un Developer en la subtarea que cambia el límite). `docs/README.md` («Cómo funciona») es el índice y Tech Lead mantiene al día sus secciones técnicas. Opcional: sin `docs:` nada cambia. Ver ADR-0074.
_Avoid_: wiki, manual, documentación de usuario (esa es de Tech Writer), diagramas (son una parte)
_Campo_: technical documentation / docs-as-code; la clave se llama `docs` en el archivo

**Presupuesto de diagrama**:
Lo máximo que puede tener un diagrama Mermaid, generado o escrito, bajo `docs/architecture/`: 20 nodos y 30 aristas en un `flowchart`/`graph`, 15 clases en un `classDiagram`. No se miden los `sequenceDiagram` ni los C4. Pasarse (estrictamente más que el número) se arregla partiendo el diagrama por significado en páginas `.md` que dicen qué muestran y listan a su padre y sus hermanas, nunca por cantidad sola. En el código es `DIAGRAM_BUDGET`.
_Avoid_: presupuesto de chequeo (eso son los segundos de un chequeo)
_Campo_: diagram size limit; sin término de arte

**Diseño del producto**:
Lo que el producto declara en su stack para que UX y UI Lead vean pantallas: dónde está su prototipo, cómo se levanta su app de muestra y cómo se sacan sus comparaciones. Es opcional, como la preparación del entorno: un producto sin diseño declarado corre igual, pero sin recorrido real ni comparaciones, y el documento de la tarea lo dice.
_Avoid_: design system (es una parte del diseño, la de tokens y componentes), mockups
_Campo_: sin término de arte; la clave se llama `design` en el archivo

**Dibujo aprobado**:
El prototipo declarado en `design` más sus capturas (`captures`), leídos del commit base de la tarea y no de la rama: una tarea que edita el bloque no cambia el dibujo contra el que se mide. En el código son `Design.prototype` y `Design.captures` (`Capture`: imagen, pantalla y, opcional, los globs de los archivos que la implementan). La comprobación de rutas es solo textual: no toca el sistema de archivos, no resuelve enlaces simbólicos y no verifica que la imagen exista. `Design.files` es el listado del prototipo en el commit base, leído solo por la entrevista de definición: un dibujo citado se resuelve contra él (ruta completa, ruta relativa o nombre de archivo único) y se guarda como su ruta completa. El plan y la validación final siguen comparando la ruta tal como está escrita.
_Avoid_: mockup, diseño del humano (es el dibujo, no el diseño del producto)
_Campo_: sin término de arte

**Prototipo**:
Las pantallas del diseño del humano, estáticas y enlazadas entre sí, que se pueden recorrer en un navegador sin la app. Es el diseño que manda: el sistema nunca lo cambia por su cuenta.
_Avoid_: mockup, maqueta, lienzo (el lienzo es donde el humano lo diseñó; el prototipo es lo que el producto guarda en su repo)
_Campo_: clickable prototype — estándar en diseño de interacción

**Declaración visual**:
Lo que el producto dice en `design.visual` sobre cómo se miran sus pantallas (GH-1527): qué archivos son de interfaz (`paths`), qué pantallas hay, en qué tamaños y temas, con qué comando se sacan las fotos (`capture`), dónde están los criterios y los ejemplos (`criteria`, `examples` y, opcional, `calibration`) y qué archivos sacan las fotos (`harness`). Es opcional y la lee `stack.design()` (`domain/stack.py`), que rechaza al cargar cualquier valor mal formado y no comprueba que ningún archivo exista. Sus globs se comparan segmento por segmento (`master_gain.matches`): `*` no cruza `/`, a diferencia de `captures[].paths`, y una carpeta sola coincide solo con esa ruta exacta. La lee `due` (`core/process/domain/visual.py`), y a `due` todavía no lo llama nadie. En el código es `Visual` (`core/process/domain/design.py`).
_Avoid_: dibujo aprobado (es el prototipo y sus capturas), configuración de capturas
_Campo_: visual regression configuration; sin término de arte

**Pantalla declarada**:
Una entrada de `design.visual.screens`: el nombre de la pantalla, los globs de los archivos que la dibujan y sus estados. El nombre y cada estado son slugs (`SLUG` en `domain/stack.py`), sin repetir entre pantallas el nombre ni dentro de una pantalla el estado. No es la `screen` de una captura (`captures[].screen`), que sigue siendo texto libre. En el código es `VisualScreen` (`core/process/domain/design.py`).
_Avoid_: captura, ruta de la app
_Campo_: sin término de arte

**Tamaño declarado**:
Una entrada de `design.visual.sizes`: un nombre (slug sin repetir) con su ancho y su alto, enteros mayores que 0. En el código es `VisualSize` (`core/process/domain/design.py`).
_Avoid_: resolución, breakpoint
_Campo_: viewport

**Arnés de fotos**:
Los archivos que sacan las fotos de las pantallas, declarados como globs en `design.visual.harness`. Se vetan del camino interno igual que los de interfaz, porque un cambio en lo que saca las fotos no puede saltarse a los roles de diseño (`design_veto` en `core/process/domain/internal_paths.py`).
_Avoid_: tests visuales, script de capturas
_Campo_: test harness

**App de muestra**:
La app construida corriendo con datos de muestra, aparte de la del humano y sin tocar sus datos, que el producto sabe levantar con un comando que dice la dirección y el usuario. Es lo que UX Lead recorre en la validación final.
_Avoid_: demo, staging (staging es un entorno desplegado; esta vive y muere con la tarea)
_Campo_: sin término de arte

**Brief**:
Lo que el humano escribe una vez por producto, antes de la primera tarea: el problema, los
jobs y las restricciones. No es un PRD: no describe comportamiento.
_Avoid_: visión, PRD
_Campo_: sin término de arte

**Preparación del entorno**:
Los comandos con que un producto deja listo un checkout recién creado para que se pueda trabajar y correr sus chequeos en él: crear su entorno virtual, instalar dependencias, compilar lo que haga falta. Los declara el producto en su stack y los corre el sistema una sola vez, cuando el checkout nace, antes de que entre ningún rol. Es opcional: un producto sin dependencias no prepara nada, y el sistema avisa al arrancar que entonces no puede prometer aislamiento entre subtareas.
_Avoid_: bootstrap, instalación, build (el build es del producto y puede ser un chequeo)
_Campo_: setup — estándar; la clave se llama igual en el archivo

**Decisiones del dueño**:
Las reglas generales que el dueño dio al contestar un escalado o por mensaje, guardadas como criterio en un archivo por alcance: `docs/product/decisiones-del-dueño.md` en cada producto y `docs/decisiones-del-dueño.md` en agentic-system. Todo rol las lee enteras, solo las vigentes, antes que el resto del conocimiento. Una regla vigente decide la pregunta que cubre sin escalar; contra un ADR que toca, gana la fechada después. Cada entrada tiene un id por contenido, solo se agrega al final y corregir es reemplazar.
_Avoid_: memoria del orquestador, preferencias
_Campo_: decision log — estándar en ingeniería (ADR); acá es del dueño y se lee entero, no se busca

**Línea de ruptura de API**:
La línea que el stack de un producto declara (`Stack.api_break_line`: prefijo, check y paso) y que el cuerpo del pull request debe llevar con el motivo de la ruptura cuando el check falla en ese paso. Solo `pull_request.with_required_lines` la escribe y solo `pull_request.declares` decide si está.
_Avoid_: etiqueta de breaking change
_Campo_: sin término de arte

**Spec**:
El archivo de definición aprobado bajo `docs/specs/` que una entrega lee en lugar de la cadena de definición. Lleva un front matter con el estado y la aprobación del dueño (un hash del cuerpo) y secciones fijas: objetivo, criterios de aceptación, fuera de alcance, decisiones con su motivo, pantallas con su texto, riesgos y rebanadas. `SpecContract` vive en Proceso (`process/domain/spec_delivery.py`); el validador vive en Conocimiento (`knowledge/domain/spec.py`), que es el único que decide si una spec es válida y está aprobada.
_Avoid_: PRD, especificación suelta, plan
_Campo_: specification document — estándar en ingeniería de requisitos

**Rebanada**:
Una parte de una Spec con sus propios criterios de aceptación y sus propios riesgos, que una entrega construye sola. Se nombra con el sufijo `#<id>` de la línea `Spec:`, obligatorio cuando la spec tiene más de una.
_Avoid_: parte, fase, subtarea (la subtarea es del plan del Tech Lead; la rebanada es de la spec)
_Campo_: vertical slice — estándar en gestión ágil

**Lectura de la spec**:
Cómo una entrega trae el texto de una Spec (GH-594): por un id de commit completo, solo con bytes commiteados (nunca del working tree), en la forma de ruta `docs/specs/<nombre>.md`, de a lo sumo 64 KiB. Toda falla tiene la causa cerrada `spec_unreadable` y un motivo cerrado, nunca texto de git. En el código son `SpecReader`, `SpecUnreadable` y `spec_path_ok` en Proceso, y `GitSpecReader` (el lector, en `knowledge/adapters/git/spec_reader.py`) en Conocimiento.
_Avoid_: leer del working tree, leer en HEAD
_Campo_: sin término de arte

**Dirección de diseño**:
Lo que el dueño escribió sobre cómo debe verse un producto: el archivo `DESIGN_DIRECTION` más el moodboard bajo `MOODBOARD_DIR`. Tiene tres estados: ausente (no hay archivo), incompleta y lista. Está lista cuando Concepto, Tokens y Prohibidos tienen contenido y Referencias tiene al menos una entrada que apunta a una URL http(s) o a un archivo del moodboard; Componentes, Gráficos y Decisiones son opcionales, y un comentario de plantilla no cuenta como contenido. `design_direction.state` es el único que decide el estado y `is_direction_path` el único que decide si una ruta es suya, por eso nunca entra al índice de capacidades. `DesignDirectionReader` la lee de bytes commiteados de un commit completo, nunca del árbol de trabajo; cuenta como documento de criterio, así que entra en el tope de 300 líneas; y el bloque de diseño la compone solo si se la pasan.
La sección `## Decisiones` es el registro de las elecciones del dueño al cierre de cada tarea, una línea por elección: `- <fecha> · Design <n> (GH-<issue>): <texto>`. `design_direction.with_decisions` es el único que la escribe y el único que da forma a esa línea; la lee con el mismo recorrido de líneas visibles que `state`, así que ningún módulo reconoce fences. Tiene tres resultados: `written` (las elecciones están en el texto; si ya estaban todas, vuelve el mismo `str`), `heading` (no hay un único `## Decisiones` visible, el punto de inserción lo tapa un comentario sin cerrar o la relectura no encuentra la línea dentro de la sección) y `over_cap` (el resultado pasaría las 300 líneas y sería más largo que antes); en los dos últimos no se escribe nada. Límites conocidos: una línea de encabezado fijo dentro de un fence se lee como encabezado y corta la sección, igual que en `state`; una entrada puede caer dentro de un bloque de código si el dueño dejó un fence abierto al final de la sección; una elección de una tarea que termina como Partida no se registra; dos tareas que aterrizan elecciones una tras otra chocan en la sección y la segunda lo resuelve con un `sync_master` del modelo; una fila `design_lines_cap` es la señal para que el dueño pode el archivo.
_Avoid_: design system (el sistema de diseño es el código; esto es lo que el dueño quiere), estándares de diseño (son criterios del sistema, no del dueño), moodboard (a secas: es solo una parte)
_Campo_: design direction / art direction; el moodboard es el término de arte para la parte de referencias
