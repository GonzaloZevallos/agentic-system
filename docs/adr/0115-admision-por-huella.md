---
status: accepted
date: 2026-12-01
---

# La admisión por huella en el poller

GH-1291 (parte 2 de GH-1256, sobre GH-1230). `rules.poll_plan(footprints=...)` ya decide la
superposición; este ADR registra cómo la enciende el poller y qué riesgos acepta.

1. **La regla.** El poller no lanza una tarea cuya huella (las rutas que se espera que toque) se
   superpone con la de una tarea en vuelo; la difiere como `footprint_overlap #M`. Una huella
   desconocida se admite siempre: sin claves del stack, el comportamiento no cambia.
2. **Las tres claves del stack** y sus valores por defecto: `hotspots` `[]`, `footprint_ignore` `[]`
   y `footprint_admission` `true`.
3. **Fuentes de la huella.** El diff de la cabeza de la tarea y el de cada `reviewed_head` de sus
   subtareas contra la punta traída del upstream, las `required_paths` del plan como cota inferior y
   el cuerpo del issue. `docs.paths` y `generated` quedan fuera.
4. **Ventana sin lectura.** Las ramas de subtareas sin revisar y el trabajo sin confirmar no se leen
   nunca: en esa ventana sólo protege la huella prevista.
5. **Los `hotspots` se leen como grupos**: dos rutas del mismo grupo se superponen.
6. **Los cuatro portadores** son `live`, `landing`, `human` y `external`. Un documento ilegible y
   cualquier clase no establecida se sostienen como `live`.
7. **El respaldo** (todos los bloqueadores son humanos) sólo dispara cuando todos lo son, sin cota de
   tiempo.
8. **Exclusión del padre apilado.** Un hijo apilado se admite junto a su padre.
9. **Tope de 40 documentos** (`FOOTPRINT_DOCS_MAX`) como salvaguarda; sólo cuentan los candidatos que
   pueden lanzarse en la ronda. `docs_capped` puede imprimirse en cada ronda y es lo previsto.
10. **Los documentos no se escriben de forma atómica**; lo cubre el portador `live` conservador.
11. **Obsolescencia.** Las lecturas previas al candado tienen a lo sumo una ronda; las tareas que
    corren se sostienen como `live`, así que la ventana sólo puede sumar retenciones.
12. **Costo.** Lecturas de git lineales en las cabezas en vuelo que cambiaron, más una relectura por
    cabeza en vuelo en cada avance del master; lecturas locales de documentos; ningún llamado a gh;
    nada dentro de `registry.exclusive()`.
13. **Interruptor.** `footprint_admission: false` devuelve el plan de siempre, sin lecturas ni líneas.
14. **Recuperación por producto.** Qué tan bien se recupera cada producto, apostrophe sobre todo,
    depende de lo que declare en `footprint_ignore` y `hotspots`.

Las líneas nuevas del poller son cerradas, nunca el texto de una excepción:
`launch #N waiting (footprint_overlap #M)`, `footprints unknown (<causas>)` y
`footprints off (stack_unreadable|admission_refused)`. Un fallo nunca termina la ronda.
