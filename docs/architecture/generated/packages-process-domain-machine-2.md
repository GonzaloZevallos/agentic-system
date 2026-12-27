Esta página muestra los módulos del grupo `machine` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 2 de 3, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks (parte 1)](packages-process-domain-checks-1.md)
  - [domain: checks (parte 2)](packages-process-domain-checks-2.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: machine (parte 3)](packages-process-domain-machine-3.md)
  - [domain: playbook](packages-process-domain-playbook.md)
  - [domain: roles (parte 1)](packages-process-domain-roles-1.md)
  - [domain: roles (parte 2)](packages-process-domain-roles-2.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__landing["landing (grupo)"]
    g_domain__machine__3["machine parte 3 (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__instant["domain.instant"]
    m_domain__issue_cache["domain.issue_cache"]
    m_domain__launch_order["domain.launch_order"]
    m_domain__merge_probe["domain.merge_probe"]
    m_domain__notify["domain.notify"]
    m_domain__notify_message["domain.notify_message"]
    m_domain__output_repair["domain.output_repair"]
    m_domain__poller_units["domain.poller_units"]
    m_domain__rate_limit["domain.rate_limit"]
    m_domain__rate_limit_wait["domain.rate_limit_wait"]
    m_domain__reaping["domain.reaping"]
    m_domain__refusal["domain.refusal"]
    m_domain__notify --> g_domain__state
    m_domain__notify_message --> g_domain__roles
    m_domain__notify_message --> g_domain__state
    m_domain__notify_message --> m_domain__notify
    m_domain__output_repair --> g_domain__landing
    m_domain__output_repair --> g_domain__state
    m_domain__output_repair --> m_domain__refusal
    m_domain__poller_units --> g_domain__machine__3
    m_domain__rate_limit --> g_domain__state
    m_domain__rate_limit --> m_domain__instant
    m_domain__rate_limit_wait --> m_domain__rate_limit
```
