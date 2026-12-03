Esta página muestra los módulos del grupo `machine` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks](packages-process-domain-checks.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: playbook](packages-process-domain-playbook.md)
  - [domain: roles](packages-process-domain-roles.md)
  - [domain: spec](packages-process-domain-spec.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__landing["landing (grupo)"]
    g_domain__machine__1["machine parte 1 (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__output_repair["domain.output_repair"]
    m_domain__poller_units["domain.poller_units"]
    m_domain__rate_limit["domain.rate_limit"]
    m_domain__rate_limit_wait["domain.rate_limit_wait"]
    m_domain__reaping["domain.reaping"]
    m_domain__refusal["domain.refusal"]
    m_domain__refusal_retry["domain.refusal_retry"]
    m_domain__regenerate["domain.regenerate"]
    m_domain__retakes["domain.retakes"]
    m_domain__scratch["domain.scratch"]
    m_domain__stage0_rotation["domain.stage0_rotation"]
    m_domain__stage0_window["domain.stage0_window"]
    m_domain__stall["domain.stall"]
    m_domain__terminal_states["domain.terminal_states"]
    m_domain__thread_memo["domain.thread_memo"]
    m_domain__output_repair --> g_domain__landing
    m_domain__output_repair --> g_domain__state
    m_domain__output_repair --> m_domain__refusal
    m_domain__poller_units --> m_domain__stage0_rotation
    m_domain__rate_limit --> g_domain__machine__1
    m_domain__rate_limit --> g_domain__state
    m_domain__refusal_retry --> g_domain__state
    m_domain__regenerate --> g_domain__machine__1
    m_domain__regenerate --> g_domain__roles
    m_domain__stage0_rotation --> g_domain__state
    m_domain__stage0_window --> g_domain__checks
    m_domain__stage0_window --> m_domain__stage0_rotation
    m_domain__thread_memo --> g_domain__machine__1
```
