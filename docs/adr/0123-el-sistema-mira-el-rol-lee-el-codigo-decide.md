---
status: accepted
date: 2026-12-23
---

# La revisión visual: el sistema mira, el rol lee, el código decide

GH-1526. Una tarea que toca la interfaz tiene que mirarse ya construida, no solo leerse en el diff.
El reparto es éste: el sistema saca las fotos, un rol las lee y el código decide qué pantallas hay
que mirar y con qué profundidad.

**Estado:** hoy existen la declaración `design.visual` y su lectura en `stack.design()`. El veto del
camino interno (`internal_paths.design_veto`) y la regla pura `due`
(`agentic/core/process/domain/visual.py`) están escritos, pero a ninguno de los dos lo llama nadie:
hoy ninguna tarea puede tomar `internal` (ADR-0122), así que la sección 7 está decidida y todavía no
actúa. Nada saca fotos y ningún rol las lee. La captura, la lectura, los rechazos, los topes y el
registro de calibración los construyen partes posteriores de GH-1526.

1. **La declaración** dice qué archivos son de interfaz (`paths`), qué pantallas hay (`screens`:
   nombre, globs y estados), en qué tamaños y temas, con qué comando se sacan las fotos y qué
   archivos las sacan (`harness`). Base y cabeza se **unen** por `screen`: una pantalla nueva solo la
   puede declarar la rama que la agrega, y una rama no puede bajar su propia vara. La cabeza suma
   pantallas, estados y reclamos sobre archivos agregados; no quita nada. La única salida es que se
   borren todos los archivos que la pantalla reclamaba en la base. Tamaños y temas, solo de la base.
2. **Completa o muestra.** Un archivo que una pantalla reclama la hace debida con todos sus estados.
   Uno que ya existía y nadie reclama (compartido) puede afectar a cualquiera: todas se miran en un
   solo estado. La matriz completa por cada archivo compartido costaría lo mismo en un cambio de un
   color que en rehacer la app, y ese costo se paga en cada pasada. Un agregado sin reclamar se
   informa y no debe nada.
3. **Qué reclamó una pantalla** son los archivos de la base que coinciden con sus `paths` y con los
   `paths` del bloque, sin los de `harness`. Una pantalla que solo reclamaba archivos de `harness` no
   reclamó nada y se conserva. Un archivo de `harness` se informa como tal y nada más.
4. **Partes posteriores:** las devoluciones usan el tope existente entre PM y Tech Lead (2), y cada
   pasada tiene un tope de 6 USD.
5. **Registro de calibración.** Un evaluador sin calibrar ve los problemas y aprueba igual, así que
   los criterios y los ejemplos viven en el producto (`criteria`, `examples`): cada ejemplo es una
   foto, sus puntajes y el porqué, y el dueño suma ejemplos mandando una foto. `calibration` es el
   archivo opcional donde queda el registro de esa calibración. Todavía nadie lee ni escribe ninguno,
   y el formato lo fija la parte que lo use.
6. **Convive con el dibujo aprobado.** `captures` y `drawing.screens_due` siguen como están.
   `captures[].paths` se compara con `fnmatchcase`, donde `*` cruza `/`; `design.visual` compara
   segmento por segmento (`master_gain.matches`).
7. **Veto del camino interno.** Cubre `paths` y también `harness`, lo que extiende la sección 4 de
   ADR-0122: un cambio en lo que saca las fotos no debe saltar los roles de diseño. El costo: un
   cambio solo de `harness` pierde el camino interno.
8. **Quién llamará a `due`** tiene que leer los archivos de la base (`base_files`) y decidir qué hace
   si el stack de la cabeza no se puede parsear; `due` no parsea. Su costo crece con archivos de la
   base por globs declarados, más archivos cambiados por globs declarados.

## Límites conocidos

- Las fotos se sacan desde la cabeza revisada.
- Una dispensa es la lectura de un modelo.
- Sin una base usable, se informa y no se devuelve la tarea.
- Un proceso matado pierde su pasada.
- Una pantalla renombrada en la cabeza es una baja más un alta: el nombre viejo sigue debido y el
  comando de captura todavía tiene que responder por él.
- Un glob de pantalla fuera de los `paths` de la base no reclama nada y nadie lo avisa.
- Una carpeta de interfaz agregada fuera de los `paths` de la base es invisible para esa tarea,
  aunque la cabeza amplíe `paths`.
- Una pantalla sacada en la cabeza con todos sus archivos de la base borrados, más un archivo nuevo
  bajo sus `paths` viejos que ninguna pantalla de la cabeza reclama, es interfaz nueva que nadie mira
  ni informa: los reclamos se calculan antes de las bajas.
