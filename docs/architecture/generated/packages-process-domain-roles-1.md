Esta página muestra los módulos del grupo `roles` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 1 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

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
  - [domain: roles (parte 2)](packages-process-domain-roles-2.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__machine["machine (grupo)"]
    g_domain__roles__2["roles parte 2 (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__copy["domain.copy"]
    m_domain__denials["domain.denials"]
    m_domain__design["domain.design"]
    m_domain__design_answer["domain.design_answer"]
    m_domain__design_reference["domain.design_reference"]
    m_domain__docs["domain.docs"]
    m_domain__drawing["domain.drawing"]
    m_domain__format_retakes["domain.format_retakes"]
    m_domain__forward_base["domain.forward_base"]
    m_domain__copy --> g_domain__roles__2
    m_domain__copy --> g_domain__state
    m_domain__denials --> g_domain__roles__2
    m_domain__design_answer --> g_domain__machine
    m_domain__design_answer --> g_domain__roles__2
    m_domain__design_answer --> g_domain__state
    m_domain__design_reference --> g_domain__machine
    m_domain__design_reference --> g_domain__roles__2
    m_domain__drawing --> g_domain__machine
    m_domain__drawing --> m_domain__design
    m_domain__format_retakes --> g_domain__state
    m_domain__forward_base --> g_domain__checks
```
