---
status: accepted
date: 2026-12-24
---

# El bloqueante del dueño se marca y sus citas se verifican

GH-1459, parte 1. En la tarea 1755 de apostrophe la revisión del Tech Lead encontró bloqueantes que
solo el dueño podía resolver (el encargo chocaba con las invariantes 7 y 8 del plan), pero un
hallazgo no tenía cómo decirlo, y Developer y Tech Lead dieron cinco vueltas.

**Estado:** decidido en GH-1459. Esta parte marca y verifica; **no escala**: una fila marcada
devuelve la entrega como cualquier otro bloqueante.

1. **La marca.** Un `Finding` puede traer `needs_owner`: una pregunta de una línea, de 2 a 4
   opciones de una línea y las citas que prueban la contradicción. La tabla de hallazgos guarda solo
   `needs_owner: True`, y solo si la marca sobrevivió la verificación. No cambia la severidad, el
   alcance, la categoría ni el veredicto.
2. **La lista de citas es cerrada** (`restart.citable`): `invariant:<n>` por cada invariante del
   plan, numeradas como en el prompt; `forbidden:<prefijo>` por cada entrada de `UNSTAGEABLE`; y
   `spec:<ruta>` si la tarea tiene spec. El bloque `Owner-citable` del prompt y la verificación
   salen de la misma función, y la comparación es exacta: sin recortar espacios, sin ignorar
   mayúsculas y sin prefijos. Así la marca no depende de cómo el revisor parafrasee una regla, y un
   motivo que no esté en la lista no puede escalar.
3. **`forbidden:` cubre solo las rutas propias del sistema.** Un archivo del producto que el plan
   congela se cita por la invariante que lo congela.
4. **Una marca mal hecha se saca y el hallazgo queda.** Pregunta u opciones mal formadas, un
   hallazgo que no bloquea (después de las bajadas de severidad) o una cita fuera de la lista
   borran la marca, nunca la salida del revisor: una revisión pagada no se repite por esto
   (ADR-0016). Un tipo JSON equivocado sí falla el schema. La sección de la revisión dice cuántas
   se sacaron, y la revisión sombra verifica con la misma función.
5. **Planeado, todavía no construido** (las partes siguientes suman sus addenda):
   - **Escalado inmediato:** un bloqueante del dueño va al dueño sin esperar el límite de
     devoluciones.
   - **Repetición:** la pasada anterior del mismo par e intento, por encima de `repeat_floor`,
     devolvió, no se saldó nada y no apareció ninguna clave (archivo, categoría) nueva. Menos filas
     nunca es una repetición.

**Punto abierto para la parte que escale.** El fold conserva la severidad y el estado del primer
registro, así que una fila que primero se levantó como `important`, o como observación descartada, y
después como bloqueante marcado no queda como bloqueante abierto una vez plegada. Esa parte puede
leer los registros de la revisión en curso en lugar de la tabla plegada.
