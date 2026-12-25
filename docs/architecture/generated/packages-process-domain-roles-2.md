Esta página muestra los módulos del grupo `roles` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks (parte 1)](packages-process-domain-checks-1.md)
  - [domain: checks (parte 2)](packages-process-domain-checks-2.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: machine (parte 2)](packages-process-domain-machine-2.md)
  - [domain: machine (parte 3)](packages-process-domain-machine-3.md)
  - [domain: playbook](packages-process-domain-playbook.md)
  - [domain: roles (parte 1)](packages-process-domain-roles-1.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__landing["landing (grupo)"]
    g_domain__machine["machine (grupo)"]
    g_domain__roles__1["roles parte 1 (grupo)"]
    g_domain__state["state (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    m_domain__roles["domain.roles"]
    m_domain__schema_guard["domain.schema_guard"]
    m_domain__schemas["domain.schemas"]
    m_domain__security_findings["domain.security_findings"]
    m_domain__security_surface["domain.security_surface"]
    m_domain__stack_review["domain.stack_review"]
    m_domain__stack_signals["domain.stack_signals"]
    m_domain__tracker_items["domain.tracker_items"]
    m_domain__turn_notice["domain.turn_notice"]
    m_domain__roles --> g_domain__checks
    m_domain__roles --> g_domain__state
    m_domain__roles --> g_pkg__agentic__shared
    m_domain__roles --> m_domain__schemas
    m_domain__schema_guard --> g_domain__state
    m_domain__schemas --> g_domain__checks
    m_domain__schemas --> g_domain__landing
    m_domain__schemas --> g_domain__machine
    m_domain__schemas --> g_domain__roles__1
    m_domain__schemas --> g_domain__state
    m_domain__schemas --> g_pkg__agentic__shared
    m_domain__schemas --> m_domain__security_surface
    m_domain__schemas --> m_domain__tracker_items
    m_domain__security_findings --> g_domain__state
    m_domain__security_findings --> m_domain__security_surface
    m_domain__tracker_items --> g_domain__state
    m_domain__turn_notice --> g_domain__state
    m_domain__turn_notice --> m_domain__roles
```
