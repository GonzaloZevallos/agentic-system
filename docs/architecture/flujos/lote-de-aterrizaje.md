# Lote de aterrizaje

Una ronda de un lote (ADR-0121, [lotes de aterrizaje](../../adr/0121-lotes-de-aterrizaje.md)):
`read`, `decide` y `launch` de `agentic/core/process/application/landing_batch_round.py`.
La llama el poller; la CLI no. Las reglas (quién entra, en qué orden y
cuándo se disuelve) son de `agentic/core/process/domain/landing_batch.py`.

```mermaid
sequenceDiagram
    participant Caller as Caller
    participant Round as landing_batch_round
    participant Rules as landing_batch
    participant Git as BatchGit
    participant Docs as TaskDocuments
    participant GitHub
    Note over Caller,GitHub: antes del lock del registro
    Caller->>Round: read
    Round->>GitHub: Workspace.upstream
    Round->>Git: tree_of (fetch_commit si falta)
    Round->>GitHub: dispatched_ci, sin green_at
    Note over Caller,Docs: dentro de registry.exclusive, sin red
    Caller->>Round: decide
    alt hay un registro
        Round->>Rules: next_record
        Round->>Docs: record_closure, el dueño al final
    else no hay registro
        Round->>Rules: candidates, next_probe, compose
        Round->>Git: merge_step, hasta 8
        Round->>Docs: registro inicial con runs 1
    end
    Note over Caller,GitHub: después del lock
    Caller->>Round: launch
    Round->>Git: publish_batch
    Round->>GitHub: dispatch_ci
    Round->>Git: fetch_commit de los heads que faltan, hasta 8
```

- Master se lee en el propio `read`; sin sha, con `fetch_failed` o con `ref` `HEAD` no está
  leído y no se compone ni se disuelve nada
  (`agentic/core/process/application/landing_batch_verdict.py:_master`).
- Si master no está verde no se puede componer: no se calcula ningún merge ni se pide ningún
  head que falte (`agentic/core/process/application/landing_batch_round.py:_walk_row`).
- El veredicto sale de `ci.dispatch_verdict` en una tabla cerrada
  (`agentic/core/process/application/landing_batch_verdict.py:_verdict`).
- El registro se guarda antes de publicar: un corte en el medio pierde el lote y no despacha
  dos veces (`agentic/core/process/application/landing_batch_round.py:decide`).
- Si publicar o despachar falla, `launch` lo disuelve como `cancelled`
  (`agentic/core/process/application/landing_batch_round.py:_cancel`).

## Quién la llama

El poller (`_round` en `agentic/core/process/application/poll.py`), con `BatchStep` de `agentic/core/process/application/poll_batch.py`:

1. `read`, antes del lock del registry.
2. `decide`, dentro del lock, después de juzgar los merges. No compone con un hijo `merge` vivo del producto ni si el master cambió desde `read`.
3. `launch`, al soltar el lock, también ante un pedido de stop o una excepción. En esos casos no trae los heads que faltan y sus líneas van a stderr.
