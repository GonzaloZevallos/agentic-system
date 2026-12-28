Esta página muestra los módulos del grupo `playbook` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks (parte 1)](packages-process-domain-checks-1.md)
  - [domain: checks (parte 2)](packages-process-domain-checks-2.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: machine (parte 2)](packages-process-domain-machine-2.md)
  - [domain: machine (parte 3)](packages-process-domain-machine-3.md)
  - [domain: roles (parte 1)](packages-process-domain-roles-1.md)
  - [domain: roles (parte 2)](packages-process-domain-roles-2.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__landing["landing (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__board_schema["domain.board_schema"]
    m_domain__playbook["domain.playbook"]
    m_domain__playbook_branch["domain.playbook_branch"]
    m_domain__playbook_candidates["domain.playbook_candidates"]
    m_domain__playbook_land["domain.playbook_land"]
    m_domain__playbook_similarity["domain.playbook_similarity"]
    m_domain__reflection_health["domain.reflection_health"]
    m_domain__system_lessons["domain.system_lessons"]
    m_domain__board_schema --> g_domain__landing
    m_domain__playbook --> g_domain__roles
    m_domain__playbook --> g_domain__state
    m_domain__playbook_branch --> g_domain__checks
    m_domain__playbook_branch --> m_domain__playbook_candidates
    m_domain__playbook_candidates --> g_domain__roles
    m_domain__playbook_candidates --> g_domain__state
    m_domain__playbook_candidates --> m_domain__playbook
    m_domain__playbook_land --> g_domain__checks
    m_domain__playbook_land --> m_domain__playbook
    m_domain__playbook_land --> m_domain__playbook_candidates
    m_domain__reflection_health --> g_domain__checks
    m_domain__system_lessons --> m_domain__playbook
```
