Esta página muestra los módulos del grupo `landing` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 1 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: checks (parte 1)](packages-process-domain-checks-1.md)
  - [domain: checks (parte 2)](packages-process-domain-checks-2.md)
  - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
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
    g_domain__landing__2["landing parte 2 (grupo)"]
    g_domain__machine["machine (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    m_domain__adr_dated["domain.adr_dated"]
    m_domain__adr_numbers["domain.adr_numbers"]
    m_domain__board["domain.board"]
    m_domain__conflict_lane["domain.conflict_lane"]
    m_domain__cost_history["domain.cost_history"]
    m_domain__gate_priority["domain.gate_priority"]
    m_domain__hold["domain.hold"]
    m_domain__landing["domain.landing"]
    m_domain__landing_batch["domain.landing_batch"]
    m_domain__landing_order["domain.landing_order"]
    m_domain__merge_hold["domain.merge_hold"]
    m_domain__adr_dated --> m_domain__adr_numbers
    m_domain__board --> g_domain__landing__2
    m_domain__board --> g_domain__roles
    m_domain__board --> g_domain__state
    m_domain__board --> m_domain__hold
    m_domain__cost_history --> g_domain__state
    m_domain__cost_history --> g_pkg__agentic__shared
    m_domain__gate_priority --> g_domain__checks
    m_domain__gate_priority --> g_domain__state
    m_domain__landing --> g_domain__checks
    m_domain__landing --> g_domain__landing__2
    m_domain__landing --> g_domain__roles
    m_domain__landing --> g_domain__state
    m_domain__landing --> m_domain__adr_numbers
    m_domain__landing --> m_domain__conflict_lane
    m_domain__landing --> m_domain__landing_order
    m_domain__landing_batch --> g_domain__checks
    m_domain__landing_batch --> g_domain__landing__2
    m_domain__landing_batch --> g_domain__machine
    m_domain__landing_batch --> g_domain__state
    m_domain__landing_batch --> m_domain__landing_order
    m_domain__landing_order --> g_domain__state
    m_domain__landing_order --> m_domain__conflict_lane
    m_domain__merge_hold --> g_domain__machine
```
