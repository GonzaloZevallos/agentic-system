---
status: accepted
date: 2026-12-03
---

# La dirección de diseño del dueño

GH-1354. Cada producto puede llevar una dirección de diseño escrita por su dueño: un archivo y un
moodboard que el diseño lee antes de proponer. Este ADR registra la decisión completa; las partes 2
a 5 se nombran por su número y en prosa.

## Decisión

Cada línea lleva su origen: `ya en el código` es lo que existe en `design_direction.py` o
`knowledge_index.py`; `fijada por GH-1354 parte N` es lo que fija ese issue.

- **Contrato de archivos.** La dirección es `docs/product/design-direction.md` y las referencias
  viven bajo `docs/product/design-system/moodboard/`. (`ya en el código`)
- **Encabezados fijos.** Concepto, Referencias, Tokens y Prohibidos son obligatorios; Componentes,
  Gráficos y Decisiones son opcionales. (`ya en el código`)
- **Tres estados.** Ausente (no hay archivo), incompleta (falta contenido en un encabezado
  obligatorio) y lista. Un comentario de plantilla no cuenta como contenido. (`ya en el código`)
- **Clave de referencia.** Referencias necesita al menos una entrada cuya clave resuelva a una URL
  http(s) o a un archivo del moodboard; una sola función normaliza la clave. (`ya en el código`)
- **Citas.** Una línea es del dueño si su texto está en el archivo o es una de sus respuestas
  `Design <n>`; se compara por texto, nunca por número de línea. (`ya en el código`)
- **Fuera del índice de capacidades.** La dirección y el moodboard son del dueño y nunca entran al
  índice. (`ya en el código`)
- **Lectura en un commit registrado.** La dirección se lee solo en un commit registrado, nunca del
  árbol de trabajo. (`fijada por GH-1354 parte 1`)
- **Familia de diseño.** Entra después de `DESIGN_STANDARDS.md` y con su propio tope de 300 líneas.
  (`fijada por GH-1354 parte 1`)
- **Fuera del destilado de PM.** (`fijada por GH-1354 parte 1`)
- **Moodboard de más de 500 archivos.** Falla con una causa cerrada; qué hacer con esa causa lo
  decide la parte 2. (`fijada por GH-1354 parte 1`)
- **La puerta.** Decide si una tarea de UI puede seguir según el estado de la dirección.
  (`fijada por GH-1354 parte 2`)
- **Gramática del dueño.** Sus respuestas en comentarios son `Design <n>: <A|B|C>`, leídas por un
  único lector. (`fijada por GH-1354 parte 3`)
- **Escritura al cierre.** Al cerrar la tarea, un único escritor agrega las elecciones a
  `## Decisiones` y salta las entradas que ya existen; hay un tope de rondas.
  (`fijada por GH-1354 parte 4`)
- **Chequeo de citas.** Verifica que lo que la tarea cita como del dueño esté en la dirección.
  (`fijada por GH-1354 parte 5`)

## Precedencia

De mayor a menor:

regla D- vigente > dibujo aprobado (D-4ec9e036) > elecciones de esta tarea, junto con la dirección
y su registro > DESIGN_STANDARDS.md

- Una regla D- fechada después de este ADR lo supera y deja un hallazgo `outside` para enmendarlo
  (`docs/decisiones-del-dueño.md`).
- D-4ec9e036 sigue siendo el criterio de todo desvío visible.

## Riesgos

- Las elecciones de una tarea que termina como Partida no se registran: se pierden; aceptado.
- Las tareas en paralelo no se deduplican: dos tareas pueden fijar la misma decisión dos veces;
  aceptado.
- Las tareas de UI en vuelo se saltan la puerta: avanzan sin dirección; aceptado.
- Las tareas de UI por el camino liviano esquivan la puerta: avanzan sin dirección; lo resuelve la
  parte 2.
- Las compilaciones sin capturas no se verifican: la dirección no se contrasta con lo construido;
  aceptado.
- La primera tarea de UI de cada producto sin dirección se detiene: el dueño debe escribirla antes;
  lo resuelve la parte 2.
- Una corrida de evaluación con HEAD desacoplado lee `unread` y escala: el upstream no es una rama
  remota traída; aceptado.
- Un fallo transitorio del fetch pausa la tarea y cuenta para el tope: fallos de red repetidos pueden
  llegar a `design_direction_cap` con el archivo en buen estado; aceptado.
- Un moodboard de más de 500 archivos falla con una causa cerrada: lo resuelve la parte 2.

## Adenda: el registro de decisiones al cierre

- Las elecciones del dueño se escriben en `## Decisiones` de la dirección al cierre de la tarea,
  una línea por elección, para que obliguen a las tareas siguientes.
- Hay un solo escritor, `design_direction.with_decisions`, puro; lee la sección con el mismo
  recorrido que `state` y no reconoce fences.
- Sus resultados son `written`, `heading` y `over_cap`; los dos últimos no escriben y quedan como
  fila para el dueño, nunca escalan.
- Aceptamos el choque entre tareas en paralelo: no hay orden estable ni `merge=union`; la segunda
  tarea lo resuelve con un `sync_master`.
- Una fila `design_lines_cap` es la señal para podar el archivo.

Ningún código, test ni prompt cita este ADR por número.
