# Reflexión sobre las tareas cerradas

Qué pasa en una invocación de `agentic reflect`: lee lo que dejaron las corridas anteriores,
refleja un lote de tareas cerradas y entrega lo aprendido en un solo pull request candidato
(ADR-0043, [playbooks por rol](../../adr/0043-los-roles-aprenden-de-sus-devoluciones-con-un-playbook-por-rol.md)).
Los archivos del playbook se leen tolerantes: una entrada inválida (`Entrada inválida` en
`agentic/core/process/CONTEXT.md`) se saltea, se nombra y se conserva.

```mermaid
sequenceDiagram
    participant Run as reflect_run.reflect
    participant Gather as reflect_run.gather
    participant Git
    participant Reflect as reflect_task
    participant GitHub
    Run->>Gather: what earlier runs left behind
    Gather->>GitHub: candidate pull requests and their blocks
    Gather->>Git: ledger and rejected.yaml, strict
    Gather->>Git: playbook and candidates.yaml at old merge commits, tolerant
    Gather-->>Run: Known, with the skipped entries
    alt nothing due
        Run-->>Run: print what gather skipped, stop
    else a run is due
        Run->>Git: reflect_branch.decide, bring agentic/playbook up to date
        Run->>Git: reflect_branch.remote_of, merge remote edits
        Run->>Git: synced ledger and rejected.yaml, keys_still_due
        Run->>Git: load_playbooks on agentic/playbook, tolerant
        Run->>Git: stamp prompt dates from merge commits
        Run-->>Run: one stderr line per skipped entry
        loop each task of the batch
            Run->>Reflect: playbooks, candidates, archived, reserved
            Reflect-->>Run: deltas applied by playbook.apply
        end
        Run->>Git: write with the skipped entries, commit
        Run->>Git: reflect_branch.delivery_of, second remote read, push
        Run->>GitHub: open or update the pull request
    end
```

## Paso por paso

1. `application/reflect_run.py:gather` junta los pull requests candidatos, el ledger y lo
   rechazado. `reflected.yaml` y `rejected.yaml` se leen estrictos. Para saber qué rechazó
   una persona, `playbook_candidates.py:rejected_from` mira el playbook y `candidates.yaml`
   en el commit de fusión: una lección que está pero es inválida no cuenta como rechazada.
2. `reflect_run.py:reflect` corta si no hay nada que hacer. Si hay, primero pone al día la rama
   ([cómo](#poner-al-día-la-rama)).
3. `reflect_run.py:load_playbooks` lee los playbooks, `candidates.yaml` y `archived.yaml` de
   la rama `agentic/playbook`. Una falla del archivo entero levanta; en un commit de fusión
   el mensaje nombra el commit.
4. `reflect_run.py:_say_skipped` imprime una línea por entrada salteada: archivo (y commit si
   solo está en la historia), id o posición y código de `playbook.Reason`.
5. `application/reflect.py:reflect_task` corre por cada tarea. `playbook.py:reserved_for`
   impide que un `add` tome el id de una entrada inválida o archivada, o repita la lección
   legible de una inválida.
6. Las escrituras pasan las entradas inválidas a `playbook.py:render_file` y a
   `playbook_candidates.py:render_candidates` y `render_archived`, que las conservan iguales
   como datos. Una entrada inválida sola no provoca una reescritura.

## El aviso cuando falla seguido

`agentic/cli.py:_reflect` envuelve la corrida, ya con el lock `playbook` tomado, en
`application/reflect_notice.py:with_failure_notice`. El resultado o la excepción de la corrida
salen como entraron.

```mermaid
sequenceDiagram
    participant Notice as with_failure_notice
    participant Run as reflect_run.reflect
    participant Record as ReflectionRecord
    participant GitHub
    Notice->>Run: await the run
    Run-->>Notice: Outcome or exception
    Notice->>Record: load, transition, save with the debt
    opt pending and streak is 0 or at least 3
        Notice->>GitHub: open_issue_refs, by title and marker
        alt streak at least 3
            Notice->>GitHub: update the lowest match or open one
        else streak 0
            Notice->>GitHub: close every match
        end
        Notice->>Record: save with pending false
    end
```

1. **Veredicto.** `domain/reflection_health.py:classify_raised` y `classify_finished` dicen si la
   corrida falló, funcionó o no prueba nada; lo último usa `Outcome.read_playbooks`,
   `Outcome.failed` y `Outcome.stopped`. Una `BaseException` pasa sin leer ni escribir el
   registro.
2. **Registro.** `reflection_health.py:transition` calcula la racha y la deuda (`pending`), que
   `adapters/reflection_record.py:FilesystemReflectionRecord` guarda antes de tocar GitHub. La
   clave es `domain/reaping.py:product_key` del directorio resuelto.
3. **Issue.** Con deuda, desde `FAILURE_THRESHOLD` fallos se actualiza o se abre, sin etiqueta;
   con racha 0 se cierran todos los que coinciden. Con racha 1 o 2 no se llama a GitHub. La
   búsqueda usa `NOTICE_TITLE` y `NOTICE_MARKER`, no el número guardado.
4. **Deuda.** Solo se borra tras una llamada confirmada o una búsqueda sin nada que cerrar. Si
   algo del aviso falla, `reflect_notice.py` imprime una línea en stderr con la clase del error.
   La deuda ya guardada queda para la próxima corrida; si falla `load` o el primer `save`, no se
   guarda nada nuevo y esa corrida no se cuenta.

Los límites conocidos están en la
[adenda GH-1668 del ADR-0043](../../adr/0043-los-roles-aprenden-de-sus-devoluciones-con-un-playbook-por-rol.md#adenda-gh-1668-el-aviso-cuando-la-reflexión-falla-seguido).

## Poner al día la rama

Antes de leer los playbooks, `application/reflect_branch.py` junta los hechos,
`domain/playbook_branch.py` decide y `reflect_run.py` ejecuta. Las tablas de cada decisión
están en la
[adenda GH-1659 del ADR-0043](../../adr/0043-los-roles-aprenden-de-sus-devoluciones-con-un-playbook-por-rol.md#adenda-gh-1659-las-reglas-del-estado-de-la-rama-agenticplaybook).

```mermaid
flowchart TD
    W[worktree_to_release] -->|valid but dirty| S[BranchStop]
    W -->|clean, invalid or absent| D[decide: local_verdict]
    D -->|unknown| S
    D -->|replace| A[rename to archive/playbook-sha]
    D -->|keep, fast_forward or keep_and_deliver| C[task_checkout and require_clean]
    A --> C
    C -->|dirty| S
    C -->|fast_forward| F[Workspace.merge]
    F -->|refused| S
    C --> R[remote_of: remote_verdict]
    F --> R
    R -->|Stop| S
    R -->|fast_forward_then_push or merge_then_push| G[Workspace.merge remote]
    G -->|refused| S
    R -->|push or Lease| L[_synced and keys_still_due]
    G --> L
    L --> E{anything to write?}
    E -->|yes| M[reflect_task and commit]
    E -->|no| V[_deliver: delivery_of]
    M --> V
    V -->|remote moved or Stop| S
```

1. **Worktree.** `reflect_branch.py:worktree_to_release` libera con `release_task` solo un
   checkout válido y limpio. Uno con cambios sin commitear, o con commits que no están en
   ninguna rama, corta la corrida nombrando la ruta y no se toca. Una carpeta que no es un
   checkout válido no se libera: `task_checkout` la mueve a `.agentic/kept/`. Si la carpeta se
   borró a mano, se hace `Workspace.prune` para que git deje volver a agregar el worktree.
2. **Veredicto.** `reflect_branch.py:decide` lee `Workspace.upstream`. La rama default se
   conoce solo si hay upstream y el fetch no falló; si no, se avisa que la rama no quedó
   sincronizada. El pull request de la rama es el más nuevo que no venga de un fork; uno que
   solo encuentra `pull_requests_on` cuenta si su cuerpo trae el bloque del playbook. Si no
   se puede saber cuál es, o no se puede leer o traer su head cuando hace falta, la corrida
   corta antes de llamar al modelo.
3. **Rama.** `reflect_run.py:_bring_up_to_date` archiva la rama que se reemplaza como
   `archive/playbook-<sha>`, abre el checkout (una rama que hay que crear arranca en el sha de
   `upstream`) y hace el fast-forward con `Workspace.merge`; un `MergeRefusal` corta nombrando
   los dos sha.
4. **Remoto.** Antes de llamar al modelo, `reflect_branch.py:remote_of` lee `Workspace.remote_tip`
   y le pregunta a `remote_verdict` qué hacer con la punta local ya movida. Lo que se editó en
   el pull request abierto entra con `Workspace.merge` (fast-forward o merge); un
   `MergeRefusal` corta nombrando los dos sha, y un `Stop` corta con su motivo (si la rama local
   ya se había reemplazado, el mensaje nombra la archivada).
5. **Registros.** `reflect_run.py:_synced` une el ledger y `rejected.yaml` de la punta con
   los de `gather`. En un reemplazo usa `rebuild_ledger` e imprime la rama archivada y las
   tareas que quedaron afuera, que vuelven a reflejarse en otra corrida. `keys_still_due`
   saca del lote lo que el ledger sincronizado ya tiene. El bloque del pull request omite lo que
   ya registran otros bloques, el `HEAD` principal o la base común con default; un reintento
   pendiente no cuenta como registrado, así que se lista cuando sale bien.
6. **Sin nada que escribir.** Con `started_at`, lote vacío y ninguna lección de sistema sin
   registrar, no hay commit ni modelo, salvo que se haya reemplazado la rama.
7. **Entrega.** `reflect_branch.py:delivery_of` vuelve a leer el remoto. Si ahora haría falta
   un fast-forward o un merge, la corrida falla, los commits quedan locales y la próxima los
   toma. Si no, `delivery` decide con la punta remota real si se pushea y si el pull request se
   abre o se actualiza, con o sin commit nuevo. El lease es exactamente el sha clasificado en
   esa segunda lectura. `reflect_run.py:_deliver` solo ejecuta; el `release_task` final corre
   solo cuando la corrida llegó hasta acá.

Todo archivo que se lee en un commit de fusión pasa por `reflect_run.py:_read_at_merge`, que
primero hace `fetch_commit`: un commit que no se puede traer es un error, no un archivo vacío.
