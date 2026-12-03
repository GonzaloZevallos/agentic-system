Esta página muestra los módulos del grupo `spec` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks](packages-process-domain-checks.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: machine (parte 2)](packages-process-domain-machine-2.md)
  - [domain: playbook](packages-process-domain-playbook.md)
  - [domain: roles](packages-process-domain-roles.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__machine["machine (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__spec_approval["domain.spec_approval"]
    m_domain__spec_assumptions["domain.spec_assumptions"]
    m_domain__spec_brief["domain.spec_brief"]
    m_domain__spec_delivery["domain.spec_delivery"]
    m_domain__spec_route["domain.spec_route"]
    m_domain__spec_approval --> m_domain__spec_delivery
    m_domain__spec_assumptions --> g_domain__roles
    m_domain__spec_assumptions --> g_domain__state
    m_domain__spec_brief --> m_domain__spec_delivery
    m_domain__spec_delivery --> g_domain__machine
    m_domain__spec_route --> g_domain__state
    m_domain__spec_route --> m_domain__spec_delivery
```
