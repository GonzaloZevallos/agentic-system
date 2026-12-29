---
status: accepted
date: 2026-12-24
---

# El eje de seguridad va en la misma llamada del revisor

GH-1586, parte 9 de GH-1575. Un cambio que toca inicio de sesión, permisos, datos de inquilinos,
entradas, contenido externo, secretos, dependencias o permisos de CI necesita que la revisión
técnica mire seguridad. El resto de los cambios no tiene por qué pagar nada de eso.

## La decisión

La superficie de una unidad es la unión de lo que declara el plan (`security_surfaces`) y lo que
tocan los paths de toda la rama (`application/review.py:_security_surface`,
`domain/surface_derivation.py:derive`). Un diff, un glob o una llave que no se pueden leer cuentan
como todas las áreas.

Con superficie vacía, la llamada al revisor es la de siempre: mismo system prompt, mismo hash y
mismo esquema de salida. Con superficie (`application/security_axis.py`):

- La misma llamada lleva el bloque `security_review`, una línea con las áreas tocadas y el esquema
  `SecurityReview` (`reviewer_with_axis`). La línea sale solo de los ids de `SECURITY_AREAS`.
- Una revisión `light` pasa a `full` (`review_mode`), y el registro `experiment` dice lo que corrió
  (`application/review.py:_experiment`). La integración conserva el modo configurado, porque
  siempre tiene el revisor completo.
- Bajo `single`, el sistema sigue aprobando las ramas (`rules.system_approves`) y la revisión de
  integración lleva el eje. La revisión sombra no cambia.
- La bajada de severidades es una sola cadena (`domain/security_findings.py:settled`): un hallazgo
  sin atacante, envío o ganancia queda como `observation`.
- El camino de ataque queda solo en la sección de la revisión, en el documento local de la tarea.
  Con cualquier fila `security` en la tarea, el motivo que leen la unidad, el historial y la
  escalada es el texto fijo que nombra las áreas (`domain/security_surface.py:security_reason`).
- La unidad guarda `security_axis: true` cuando el revisor recibió el bloque y devolvió un
  `SecurityReview` válido, sea cual sea el veredicto. Una revisión posterior sin superficie no lo
  borra. Un reinicio limpio sí, junto con las filas del intento (`domain/restart.py`).

La prueba registrada (`tests/llm/security_review/results.json`) corre por el mismo camino de
producción, con las ocho áreas en cada muestra, y su hash cubre el texto compuesto.

## Límites

- El código no puede impedir que un modelo describa una falla como un hallazgo común, una pregunta
  o un mensaje de commit.
- Los globs no ven una entrada nueva dentro de un archivo que ya existe.
- `check` no puede saber si la prueba registrada salió de una corrida real.
- El esquema de todo plan ganó un campo, `security_surfaces` (`domain/schemas.py:TechPlan`).
- Las ramas hermanas se pisan el `experiment` una a la otra: queda el último
  (`domain/task.py:TaskState`).
- Una unidad única que bajo `light` pasa a `full` se registra como `full`, mientras que un
  `assignment` sigue informando el brazo asignado.
- `promote` y `revision_reason` son texto libre del modelo sin guarda. No se encontró nada que los
  publique.
- La prueba corre siempre con las ocho áreas, así que una línea de áreas más corta nunca se probó
  con un modelo real.
- Después de una fila `security`, aunque haya quedado bajada, toda devolución posterior de la tarea
  muestra las áreas en lugar de su propio motivo. El motivo real queda en el documento local.
