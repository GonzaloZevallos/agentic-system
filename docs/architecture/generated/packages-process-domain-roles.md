Esta página muestra los módulos del grupo `roles` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks](packages-process-domain-checks.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: machine (parte 2)](packages-process-domain-machine-2.md)
  - [domain: machine (parte 3)](packages-process-domain-machine-3.md)
  - [domain: playbook](packages-process-domain-playbook.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__landing["landing (grupo)"]
    g_domain__machine["machine (grupo)"]
    g_domain__state["state (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    m_domain__copy["domain.copy"]
    m_domain__denials["domain.denials"]
    m_domain__design["domain.design"]
    m_domain__design_reference["domain.design_reference"]
    m_domain__docs["domain.docs"]
    m_domain__drawing["domain.drawing"]
    m_domain__format_retakes["domain.format_retakes"]
    m_domain__forward_base["domain.forward_base"]
    m_domain__roles["domain.roles"]
    m_domain__schema_guard["domain.schema_guard"]
    m_domain__schemas["domain.schemas"]
    m_domain__stack_review["domain.stack_review"]
    m_domain__stack_signals["domain.stack_signals"]
    m_domain__tracker_items["domain.tracker_items"]
    m_domain__turn_notice["domain.turn_notice"]
    m_domain__copy --> g_domain__state
    m_domain__copy --> m_domain__schemas
    m_domain__denials --> m_domain__roles
    m_domain__design_reference --> g_domain__machine
    m_domain__design_reference --> m_domain__schemas
    m_domain__drawing --> g_domain__machine
    m_domain__drawing --> m_domain__design
    m_domain__format_retakes --> g_domain__state
    m_domain__forward_base --> g_domain__checks
    m_domain__roles --> g_domain__checks
    m_domain__roles --> g_domain__state
    m_domain__roles --> g_pkg__agentic__shared
    m_domain__roles --> m_domain__schemas
    m_domain__schema_guard --> g_domain__state
    m_domain__schemas --> g_domain__checks
    m_domain__schemas --> g_domain__landing
    m_domain__schemas --> g_domain__machine
    m_domain__schemas --> g_domain__state
    m_domain__schemas --> g_pkg__agentic__shared
    m_domain__schemas --> m_domain__drawing
    m_domain__schemas --> m_domain__tracker_items
    m_domain__tracker_items --> g_domain__state
    m_domain__turn_notice --> g_domain__state
    m_domain__turn_notice --> m_domain__roles
```
