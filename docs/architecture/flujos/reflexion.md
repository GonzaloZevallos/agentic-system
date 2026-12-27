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
        Run->>Git: load_playbooks on agentic/playbook, tolerant
        Run->>Git: stamp prompt dates from merge commits
        Run-->>Run: one stderr line per skipped entry
        loop each task of the batch
            Run->>Reflect: playbooks, candidates, archived, reserved
            Reflect-->>Run: deltas applied by playbook.apply
        end
        Run->>Git: write with the skipped entries, commit, push
        Run->>GitHub: open or update the pull request
    end
```

## Paso por paso

1. `application/reflect_run.py:gather` junta los pull requests candidatos, el ledger y lo
   rechazado. `reflected.yaml` y `rejected.yaml` se leen estrictos. Para saber qué rechazó
   una persona, `playbook_candidates.py:rejected_from` mira el playbook y `candidates.yaml`
   en el commit de fusión: una lección que está pero es inválida no cuenta como rechazada.
2. `reflect_run.py:reflect` corta si no hay nada que hacer.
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
