# Cómo funciona

Punto de entrada a la documentación de agentic-system como producto: un equipo de roles
agénticos que recibe issues de GitHub y deja pull requests. Esta página solo ordena los
enlaces; cada una dice de dónde sale lo que afirma. Parte de ella se escribe a mano y parte
se genera con `scripts/docs/generate.py` (ADR-0074, ADR-0076): lo generado no se edita y
`uv run python scripts/docs/check.py` falla si quedó viejo.

## El diseño

El diseño completo está en [README.md](../README.md), por secciones:

- sección 1, los roles, y sección 2, los tipos de tarea y sus caminos;
- sección 3, las reglas transversales: devoluciones, loops, tope de tarea, cola de
  escalados, cierre;
- sección 4, el detalle de cada rol;
- sección 14, la arquitectura del código: paquete, configuración, pausa y reanudación, el
  poller como servicio, fallo de rol, fan-out y observabilidad.

El vocabulario de cada contexto está en [CONTEXT-MAP.md](../CONTEXT-MAP.md) y en los
`CONTEXT.md` que ese mapa enlaza, por ejemplo `agentic/core/process/CONTEXT.md`.

## Arquitectura

Páginas escritas, de lo general a lo particular:

1. [Contexto](architecture/contexto.md): el dueño, GitHub, Claude, los productos y Langfuse.
2. [Contenedores](architecture/contenedores.md): la CLI, las unidades del poller, el clon
   stage0 y los repos de producto con sus worktrees.
3. [Componentes](architecture/componentes.md): los tres módulos, `shared` y los puertos.

Flujos clave, como diagramas de secuencia:

- [De un issue a su merge](architecture/flujos/de-issue-a-merge.md)
- [Aterrizaje](architecture/flujos/aterrizaje.md)
- [Lote de aterrizaje](architecture/flujos/lote-de-aterrizaje.md) (todavía sin llamador)
- [Reanudación tras un escalado](architecture/flujos/reanudacion.md)
- [Reflexión sobre las tareas cerradas](architecture/flujos/reflexion.md)

## Diagramas generados

- [Grafo de roles](architecture/generated/role-graph.md), de `agentic.composition:graph`, con
  una página por fase:
  [classify](architecture/generated/role-graph-classify.md),
  [define](architecture/generated/role-graph-define.md),
  [design](architecture/generated/role-graph-design.md),
  [plan](architecture/generated/role-graph-plan.md),
  [build](architecture/generated/role-graph-build.md) (con review),
  [deliver](architecture/generated/role-graph-deliver.md),
  [escalado y reanudación](architecture/generated/role-graph-escalation.md) y
  [land](architecture/generated/role-graph-land.md).
- Paquetes de `process`: el
  [índice](architecture/generated/packages-process.md) primero y, debajo, sus páginas:
  [domain](architecture/generated/packages-process-domain.md),
  [application](architecture/generated/packages-process-application.md) y
  [adapters](architecture/generated/packages-process-adapters.md), cada una con las de sus
  grupos o sus tipos de adaptador.
- Clases de `process`: los índices
  [domain](architecture/generated/classes-process-domain.md),
  [application](architecture/generated/classes-process-application.md) y
  [adapters](architecture/generated/classes-process-adapters.md) primero y, debajo de cada uno,
  una página por grupo de `CLUSTERS` (o por tipo de adaptador), partida por cantidad si el
  grupo es grande.
- Clases de `knowledge`: los índices
  [domain](architecture/generated/classes-knowledge-domain.md) y
  [adapters](architecture/generated/classes-knowledge-adapters.md), con sus páginas debajo.
- Clases de `measurement`: los índices
  [domain](architecture/generated/classes-measurement-domain.md),
  [application](architecture/generated/classes-measurement-application.md) y
  [adapters](architecture/generated/classes-measurement-adapters.md), con sus páginas debajo.
- Paquetes de `knowledge` y `measurement`: los índices
  [knowledge](architecture/generated/packages-knowledge.md) y
  [measurement](architecture/generated/packages-measurement.md), con una página por capa.
- El resto de la documentación de componentes está en
  [componentes](architecture/componentes.md).

## Referencias

- [Referencia de la CLI](reference/cli.md): la ayuda de cada comando de `agentic`.
- [Referencia de `.agentic/stack.yaml`](reference/stack-yaml.md): el contrato que un producto
  declara y que el sistema lee.

No hay API HTTP: las interfaces del sistema son la CLI y ese contrato.

### `design.visual`: cómo se miran las pantallas

Clave opcional del bloque `design` del stack (GH-1527), que valida `design()` en
`agentic/core/knowledge/domain/stack.py`. Por ahora ningún producto la declara y nada consume
`Design.visual` (`agentic/core/process/domain/design.py`).

- `VISUAL_KEYS` y `VISUAL_OPTIONAL_KEYS`: son obligatorias `paths`, `sizes`, `themes`,
  `capture`, `criteria`, `examples`, `screens` y `harness`; `calibration` es opcional.
- `VISUAL_SIZE_KEYS` y `VISUAL_SCREEN_KEYS`: cada tamaño lleva `name`, `width` y `height`;
  cada pantalla, `screen`, `paths` y `states`.
- Los globs de `paths`, `harness` y `screens[].paths` se comparan segmento por segmento
  (`master_gain.matches`): `*` no cruza `/`, a diferencia de `captures[].paths`.
- Una carpeta sola como `ui/src` carga, pero coincide solo con esa ruta exacta y con ningún
  archivo de adentro: escribí `ui/src/**`. Una barra al final (`ui/src/`) se rechaza al cargar
  (`_visual_globs`).
- `design_veto` (`agentic/core/process/domain/internal_paths.py`) recibe los globs de `paths`
  y `harness` para que un diff que los toque no vaya por el camino interno. Todavía no lo llama
  nadie.

## Conocimiento de producto

Lo que el sistema hace, desde el punto de vista de quien lo usa, vive en `docs/product/`:

- [Devoluciones de cambios](product/changes-requested.md)
- [Clasificación](product/classification.md)
- [Retrabajo](product/rework.md)
- [Fallo de rol](product/role-failures.md)

## Decisiones del dueño y orquestación

- [Decisiones del dueño](decisiones-del-dueño.md): las reglas generales que el dueño dio y que
  todo rol lee enteras; el archivo de cada producto está en su propio `docs/product/`.
- [Orquestación](orquestacion.md): qué hace y qué nunca hace quien orquesta el sistema, cómo
  mergea, traba tareas y usa el entorno local.

## Decisiones

Cada decisión con costo está en [docs/adr/](adr/), numerada. Las que más se citan arriba: la
documentación técnica se divide en generada y escrita
([ADR-0074](adr/0074-la-documentacion-tecnica-se-divide-en-generada-y-escrita-y-una-puerta-falla-si-la-generada-esta-vieja.md))
y el generador pasa por `check.py`
([ADR-0076](adr/0076-la-documentacion-generada-de-agentic-system-sale-de-un-script-que-pasa-por-check-py.md)).
La revisión técnica suma un eje de seguridad solo cuando el cambio toca una superficie de seguridad
([ADR-0126](adr/0126-el-eje-de-seguridad-va-en-la-misma-llamada-del-revisor.md)).
Las corridas (`run`, `resume`, `merge`, `land`) se ponen a sí mismas en prioridad baja de CPU
([ADR-0128](adr/0128-las-corridas-tienen-prioridad-baja-de-cpu.md)).
