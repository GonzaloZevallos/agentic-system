Esta página muestra los módulos del grupo `landing` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks (parte 1)](packages-process-domain-checks-1.md)
  - [domain: checks (parte 2)](packages-process-domain-checks-2.md)
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
  - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
  - [domain: machine (parte 2)](packages-process-domain-machine-2.md)
  - [domain: machine (parte 3)](packages-process-domain-machine-3.md)
  - [domain: playbook](packages-process-domain-playbook.md)
  - [domain: roles (parte 1)](packages-process-domain-roles-1.md)
  - [domain: roles (parte 2)](packages-process-domain-roles-2.md)
  - [domain: state (parte 1)](packages-process-domain-state-1.md)
  - [domain: state (parte 2)](packages-process-domain-state-2.md)

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__landing__1["landing parte 1 (grupo)"]
    g_domain__machine["machine (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__merge_trust["domain.merge_trust"]
    m_domain__owner_decision["domain.owner_decision"]
    m_domain__plan_revision["domain.plan_revision"]
    m_domain__plan_route["domain.plan_route"]
    m_domain__plan_settlement["domain.plan_settlement"]
    m_domain__plan_view["domain.plan_view"]
    m_domain__pull_memo["domain.pull_memo"]
    m_domain__pull_request["domain.pull_request"]
    m_domain__reroot["domain.reroot"]
    m_domain__split_tree["domain.split_tree"]
    m_domain__stacking["domain.stacking"]
    m_domain__merge_trust --> g_domain__checks
    m_domain__merge_trust --> g_domain__machine
    m_domain__merge_trust --> g_domain__roles
    m_domain__merge_trust --> g_domain__state
    m_domain__owner_decision --> g_domain__state
    m_domain__plan_revision --> g_domain__state
    m_domain__plan_settlement --> g_domain__roles
    m_domain__plan_settlement --> g_domain__state
    m_domain__plan_view --> g_domain__roles
    m_domain__plan_view --> g_domain__state
    m_domain__pull_memo --> g_domain__state
    m_domain__pull_request --> g_domain__landing__1
    m_domain__pull_request --> g_domain__state
    m_domain__split_tree --> g_domain__state
    m_domain__split_tree --> m_domain__plan_view
    m_domain__split_tree --> m_domain__pull_request
    m_domain__stacking --> g_domain__state
```
