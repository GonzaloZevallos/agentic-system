---
status: accepted
date: 2026-12-22
---

# Lotes de aterrizaje

GH-1478 (parte 3 de GH-1458). Un lote de aterrizaje probará juntos, con una sola corrida de CI, a la
Cabeza del orden y a los que la siguen. Este ADR registra las reglas que ese código deberá cumplir.

**Estado:** decidido en GH-1458; no actúa mientras el stack no declare `merge_batch`. Además, al
2026-12-22 no hay código; lo construyen las demás partes de GH-1458.

1. **Tamaño y clave.** Un lote tendrá de 2 a 4 miembros: la Cabeza y los que la siguen en el orden.
   La clave `merge_batch` es falsa por defecto y falla cerrada: ausente, ilegible o falsa, vale el
   camino de hoy.
2. **Cobertura por árbol de prefijo**, no por cadena de shas: cada merge crea un commit nuevo, pero
   el árbol que deja se puede comparar con el que probó el CI. El prefijo 0 es la base y el prefijo k
   es el árbol con los miembros 1..k. El resultado del lote cubrirá al miembro k sólo si su head es
   el registrado, el árbol de master es el del prefijo k-1 y el resultado del `merge-tree` es el del
   prefijo k; en cualquier otro caso valdrá el camino de hoy.
3. **Lote verde.** Mergeará en orden en un solo hijo de merge exento; cada miembro con su propio
   registro de merge y su `Closes`.
4. **Lote rojo, master movido o corrida cancelada.** El lote se disolverá en miembros sueltos, en
   orden. Es el «bisect» del pedido, resuelto como sondeo de prefijos en orden. La bisección binaria
   se descarta porque rompe la cota de N+1 corridas.
5. **Tabla de corridas**, con el master quieto. Incluye la corrida roja propia de cada culpable; la
   posición del culpable no importa.

   | N | verde | 1 culpable | 2 o más culpables | hoy |
   |---|---|---|---|---|
   | 2 | 1 | 3 | 3 | 2 |
   | 3 | 1 | 4 | 4 | 3 |
   | 4 | 1 | 5 | 5 | 4 |

6. **Qué cuenta.** La corrida del lote cuenta siempre, también si se pierde por un master movido o
   una cancelación. No habrá segunda corrida ni rearmado del lote, tampoco ante un rojo por test
   inestable: el head que ya gastó su lote quedará marcado con `batch_spent`. El peor caso es N+1.
7. **Qué no cuenta.** Los reintentos propios de un miembro suelto, el CI posterior al arreglo de un
   culpable y la corrida repetida de un miembro suelto porque otro merge movió el master después de
   la disolución.
8. **Cuándo conviene.** Mientras la tasa de lotes rojos quede por debajo de (N-1)/N: 1/2, 2/3 y 3/4
   para N = 2, 3 y 4. Esa tasa todavía no está medida.
9. **Masters intermedios.** No se probarán solos; los juzga el CI del push a master.
10. **Verde por árbol.** Es sólo la entrada de salud de `compose`, la función que compondrá el lote:
    si el árbol de master es el del último lote verde, contará como verde para componer el siguiente,
    y así los lotes se podrán encadenar. La Salud del master, `merge_trust` y `merge_disjoint` no
    cambian.
11. **Árbol del último lote verde.** Sobrevivirá al cierre por `merged`, lo escribirá sólo la ronda
    con los patches de `next_record` y se leerá sólo a través de `landing_batch`. Si falta o es
    ilegible vale la salud leída; sin verde para ese sha no hay lote. Dónde se guarda y cómo se llama
    el campo queda como punto abierto para el plan de la parte 1 de GH-1458.
12. **Master movido** es que el árbol de master no sea ninguno de los prefijos registrados. En el
    prefijo j los miembros 1..j ya entraron y el lote sigue en vuelo para j+1..N; con j = N termina
    como `merged`. Decide el árbol, no quién mergeó.
13. **Dueño fijo.** El registro vivirá en el documento de la tarea que era Cabeza al componer, para
    que el merge de la Cabeza no invalide su propio lote. Una Cabeza nueva no invalida el lote si la
    dueña salió del orden porque se mergeó; si salió por otra causa, el lote se disolverá. También se
    disolverá si cambia el head de un miembro pendiente. La limpieza conservará el registro mientras
    `in_flight` lo acepte, aunque la dueña ya esté mergeada.
14. **Plazos**, para que un lote colgado no retenga los merges del producto para siempre. Son dos
    fases, de la composición al veredicto y del veredicto al último merge, cada una de
    `ci.CI_WAIT_MAX_S` como máximo (`agentic/core/process/domain/ci.py`), sin constante nueva. Al
    vencer, la ronda disolverá el lote y un veredicto tardío se ignorará. Vale también con el hijo de
    merge vivo, que se detendrá en el chequeo de cobertura del miembro siguiente.
15. **Hijo terminado.** Si el hijo de merge termina sin mergear a todos, la ronda siguiente
    disolverá el lote, sin reintento. Esperar un cupo no es haber terminado.
16. **Quién escribe.** Sólo la ronda escribirá la disolución.
17. **Causas**, conjunto cerrado: `red`, `master_moved`, `cancelled`, `stale_record`, `key_off`,
    `merged`, `expired` y `merge_stopped`.
18. **Un lote por producto.** La ronda no compondrá mientras `in_flight` acepte un registro en algún
    documento: primero cerrará o disolverá, después considerará componer. Si un posible documento dueño
    es ilegible, no compondrá en esa ronda.
19. **Retenciones con un lote en vuelo.** El poller no lanzará aterrizaje, regeneración ni merge
    propios para los miembros, y no mergeará a ningún no miembro. El resto del trabajo de los no
    miembros seguirá las reglas de hoy. Un PR con una corrida propia viva no puede entrar a un lote.
    Los pushes, merges y órdenes manuales de personas se respetarán y pueden disolver el lote.
20. **Fin de las retenciones.** Todo lote se cierra por merge completo, disolución, plazo vencido o
    clave apagada. Cuando el lote se cierre o la clave se apague, todos volverán al camino de hoy, sin
    esperar a que el master se mueva.
21. **Carriles.** Se suspenderán mientras haya un lote en vuelo, y el tiempo del lote no se cobrará
    al presupuesto de la Cabeza.
22. **Fuera a propósito.** Los lotes disjuntos en paralelo sobre carriles.
23. **Riesgos aceptados.** Un lote colgado puede retener los merges del producto durante dos fases de
    plazo, y la cota N+1 supone un master quieto.

## Adenda (GH-1477): el árbol del último lote verde y `green_at`

- **Punto abierto del 11.** El árbol se guarda en la clave `batch_green` del documento de la tarea
  dueña, con exactamente `tree` (el árbol del último prefijo) y `at` (el instante). Va aparte de
  `merge_batch` porque lo sobrevive. `next_record` la escribe sólo al cerrar por `merged` un lote que
  pasó verde, y vale la de `at` más nuevo.
- **`green_at`.** Clave opcional dentro de `merge_batch`: el instante en que se vio verde la corrida
  del lote. Abre la segunda fase de plazo del punto 14; una vez escrita, el veredicto del CI ya no se
  lee. Un registro sin esa clave se sigue leyendo.

## Adenda 2026-12-29 (GH-1689): las lecturas del lote son locales

- **Leer no baja nada.** `merge_step` y `tree_of` de `BatchGit`
  (`agentic/core/process/application/ports.py`) leen sólo la base de objetos local. Un commit que
  falta da `MergeStepUnread` y `None`: un head que falta es no leído, nunca un conflicto
  (`GitBatch._has`, `agentic/core/process/adapters/git/batch_git.py`). Las llamadas de lectura llevan
  `GIT_NO_LAZY_FETCH=1`, para que un clon parcial tampoco baje nada por su cuenta
  (`GitBatch._local_env`).
- **Bajar es un paso aparte y acotado.** `GitBatch.fetch_commit` baja un commit de `origin` con el
  plazo `bounded.FETCH_TIMEOUT_S` (`agentic/core/process/adapters/git/bounded.py`), contesta si el
  commit quedó en la base de objetos y no levanta excepción por un fetch fallido o vencido.
- **Por qué.** La ronda del lote leerá dentro del lock del registro (`registry.exclusive()`), donde
  no puede haber red. Antes la lectura incluía el fetch (`GitBatch._has` usaba `bounded.has_commit`):
  eso estaba en el código, y ningún punto numerado de este ADR cambia. `Workspace.merge_conflicts`
  (`agentic/core/process/adapters/git/workspace.py`) sigue bajando al leer.
- **Las claves sobreviven a un guardado.** `merge_batch`, `batch_spent` y `batch_green` están en
  `TaskState` (`agentic/core/process/domain/task.py`) y `document.render` las escribe sin
  interpretarlas cuando son un mapping no vacío (`_batch_fields`,
  `agentic/core/process/domain/document.py`); las interpreta
  `agentic/core/process/domain/landing_batch.py`.
- **Límites.** Un git que no conozca `GIT_NO_LAZY_FETCH` la ignora (`GitBatch._local_env`). En un
  clon parcial, un miembro con blobs ausentes sigue no leído aun después de bajar su commit
  (`GitBatch.merge_step`, `GitBatch.fetch_commit`).

## Adenda (GH-1481, 2026-12-30): la cobertura dentro del verbo `merge`

- **Dónde se pregunta.** `agentic/core/process/application/merge.py:merge_task` consulta
  `batch_cover.py:BatchCover` una sola vez, cuando la decisión es `ci_run` y antes de pedir la
  corrida fresca; nunca después de una. Si cubre, `rules.auto_merge_decision` vuelve a decidir con
  `MergeFacts.batch_covered` y el `merge` reemplaza esa corrida. Ningún rechazo ni `wait` cambia.
  El merge sigue atado al head del miembro y el verbo no escribe `merge_batch`, `batch_spent` ni
  `batch_green`.
- **Nombres sólo del plan.** Un miembro con `ci_plan_only` no vacío no se cubre: la corrida del lote
  no responde por los nombres que pide su plan. Tampoco uno cuyo `ci_untrusted` no sea `False`.
- **Evidencia.** `auto_merge_ci` lleva una sola fila, `{"name": "landing batch <id>", "link": …}`,
  con el `run_id` o, si no lo hay, el `ci_ref`; el comentario `CI relied on:` la muestra. No hay
  clave nueva en el documento. Para el registro de confianza, la corrida del lote cuenta como una
  corrida: un merge cubierto nunca queda como `trust`.
- **Límite aceptado.** La cobertura no ve el lock de corrida ni el rechazo de merge de otro miembro.
  Es seguro porque igual se exige el árbol exacto del prefijo.

## Adenda 2026-12-30 (GH-1690): la ronda del lote

- **Dónde corre cada paso** (`agentic/core/process/application/landing_batch_round.py`). `read` antes del lock del registro, con red. `decide`
  dentro de `registry.exclusive()`, con git local y documentos. `launch` después, con red. No
  hay un hijo exento esperando el CI: ocuparía uno de los dos cupos exentos de la máquina y
  frenaría los aterrizajes de los que no son miembros, y el punto 16 le da la disolución a la
  ronda.
- **Veredicto.** La corrida se pide por `ci_dispatch`, así que se juzga con `ci.dispatch_verdict`
  y no con `ci.full_tier_verdict` (`agentic/core/process/application/landing_batch_verdict.py:_verdict`).
- **Ventana conocida.** Una rebanada puede pasar su chequeo de retención justo antes de que se
  guarde el registro: el lote termina como `master_moved` y se pierde una corrida de CI
  (`landing_batch.next_record`).
- **Rebanada ya abierta.** Cuando un lote aterriza, se rechaza porque master se movió, y ese
  rechazo cuenta (aceptado en el punto 23; `agentic/core/process/application/landing_slice.py`).
- **Regla del lector.** `merge_batch` se lee sólo con `parse_merge_batch` y se juzga sólo en
  `agentic/core/process/domain/landing_batch.py`.
- **`land_playbook`** (`agentic/core/process/application/playbook_land.py`) no tiene llamador de
  producción: quien lo cablee tiene que aplicar la retención del lote.
- **Hechos de los miembros** (`agentic/core/process/application/landing_batch_round.py:decide`). Uno mergeado o ilegible queda con `head=None`; se
  deja afuera sólo si no mergeó ni tiene un pull request abierto. Los hijos de merge terminados
  se observan antes de que `read` baje master.
- **Límites conocidos.** Con menos de dos miembros entre los 8 merges no se compone nada
  (`landing_batch.compose`, `landing_batch_round.py:MERGE_STEPS_PER_ROUND`); un lote puede
  componerse sobre un master que se acaba de mover, sin guarda (`landing_batch_round.py:decide`);
  las retenciones no vencen mientras el fetch de master siga fallando
  (`landing_batch_verdict.py:_master`, `landing_batch.next_record`).
- **Para las partes que siguen.** Quien lea el lote baja master antes de leer
  (`landing_batch_round.py:read`), y no hay candidato de merge antes de `green_at`
  (`landing_batch.next_record`, `landing_batch.batch_covers`).

## Adenda (GH-1482, 2026-12-30): el hijo de merge del lote

- **El verbo.** `agentic merge --issue <dueño> --batch 12,15,18` (`agentic/cli.py`) mergea los
  miembros en el orden dado. Un valor mal formado, vacío o con un issue repetido es un error de
  argumento antes de correr nada. El hijo se registra una sola vez, como `merge` bajo la tarea de
  `--issue`, y nunca deriva un dueño de `--batch`. Cada miembro se mergea y se cierra bajo el lock
  de corrida de su propia tarea; un cierre que falla se dice y no corta el lote. El orden lo camina
  `agentic/core/process/application/merge_batch.py:merge_batch`, que termina en el primer resultado
  que no sea `merged`. **Nada en producción lanza este hijo todavía**: el candidato del poller es
  un issue posterior.
- **Modo lote.** `merge_task(batch_only=True)` según la primera decisión:

  | Primera decisión | Modo lote |
  |---|---|
  | `refuse` | el rechazo de hoy y sus escrituras |
  | `wait` | el `stopped` de hoy |
  | `run_checks` | `batch_uncovered`: no corre nada ni se cuenta un intento |
  | `ci_run` | cubierto: mergea; si no, `batch_uncovered`, antes de pedir la corrida |
  | `merge` | también se pregunta a `BatchCover`: cubierto mergea, si no `batch_uncovered` |

  Un miembro que no pasa `rules.batch_may_cover` (la confianza no consta o su plan pide nombres
  propios) no está cubierto, aunque su primera decisión sea `merge`. Un miembro cubierto conserva
  sus propios links de CI cuando su corrida sostiene el merge y si no lleva la fila
  `landing batch <id>`; nunca queda como `trust`.
- **Motivos cerrados.** `batch_uncovered` y `member_busy` (el lock del miembro está tomado) son
  motivos de `stopped`, no rechazos: sólo dejan una línea de log y el miembro sigue por el camino
  de un solo miembro, que coexiste sin cambios (`batch_only=False`).
- **Límite aceptado: sin reloj.** El hijo no mira la hora. Si un lock tomado demora que se quite el
  registro vencido, puede aterrizar un miembro cubierto más; igual se exige el árbol exacto del
  prefijo.
- **Límite aceptado: sin reintento.** Un `wait`, un lock tomado o un fallo transitorio terminan el
  hijo, y el lote se disuelve como `merge_stopped` con su corrida gastada (punto 15).

## Adenda 2026-12-31 (GH-1691): el seguidor apilado

- **Qué hace.** Un miembro rechazado exactamente por `stack_parent_unmerged` se juzga de nuevo con
  `stack=None` sobre los hechos leídos antes del CI
  (`agentic/core/process/application/landing_batch_facts.py:_decision`).
- **Límite.** Con un gate de CI declarado, ese segundo juicio da `wait` y el miembro no entra al
  lote: su CI nunca se leyó, así que falla cerrado (`rules.auto_merge_decision`).
