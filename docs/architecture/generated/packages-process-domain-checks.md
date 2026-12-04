Esta página muestra los módulos del grupo `checks` de `domain` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera.

- Padre: [domain](packages-process-domain.md)
- Hermanas:
  - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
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
    g_domain__machine["machine (grupo)"]
    g_domain__state["state (grupo)"]
    m_domain__check_results["domain.check_results"]
    m_domain__check_runs["domain.check_runs"]
    m_domain__check_schedule["domain.check_schedule"]
    m_domain__ci["domain.ci"]
    m_domain__ci_push["domain.ci_push"]
    m_domain__ci_workflow["domain.ci_workflow"]
    m_domain__coverage["domain.coverage"]
    m_domain__master_gain["domain.master_gain"]
    m_domain__merge_ci["domain.merge_ci"]
    m_domain__merge_conflict["domain.merge_conflict"]
    m_domain__performance["domain.performance"]
    m_domain__presubmit["domain.presubmit"]
    m_domain__run_check["domain.run_check"]
    m_domain__speculation["domain.speculation"]
    m_domain__suppressions["domain.suppressions"]
    m_domain__check_runs --> m_domain__presubmit
    m_domain__ci --> g_domain__machine
    m_domain__ci --> g_domain__state
    m_domain__ci --> m_domain__presubmit
    m_domain__master_gain --> m_domain__check_results
    m_domain__merge_ci --> g_domain__state
    m_domain__merge_ci --> m_domain__master_gain
    m_domain__merge_conflict --> g_domain__state
    m_domain__merge_conflict --> m_domain__presubmit
    m_domain__presubmit --> g_domain__state
    m_domain__run_check --> m_domain__presubmit
    m_domain__speculation --> g_domain__state
```
