Esta página muestra los módulos del grupo `reflection` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 1 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [application](packages-process-application.md)
- Hermanas:
  - [application: build (parte 1)](packages-process-application-build-1.md)
  - [application: build (parte 2)](packages-process-application-build-2.md)
  - [application: checks (parte 1)](packages-process-application-checks-1.md)
  - [application: checks (parte 2)](packages-process-application-checks-2.md)
  - [application: definition (parte 1)](packages-process-application-definition-1.md)
  - [application: definition (parte 2)](packages-process-application-definition-2.md)
  - [application: landing (parte 1)](packages-process-application-landing-1.md)
  - [application: landing (parte 2)](packages-process-application-landing-2.md)
  - [application: lifecycle (parte 1)](packages-process-application-lifecycle-1.md)
  - [application: lifecycle (parte 2)](packages-process-application-lifecycle-2.md)
  - [application: reflection (parte 2)](packages-process-application-reflection-2.md)
  - [application: support (parte 1)](packages-process-application-support-1.md)
  - [application: support (parte 2)](packages-process-application-support-2.md)

```mermaid
graph TD
    g_application__checks["checks (grupo)"]
    g_application__landing["landing (grupo)"]
    g_application__lifecycle["lifecycle (grupo)"]
    g_application__reflection__2["reflection parte 2 (grupo)"]
    g_application__support["support (grupo)"]
    g_domain__checks["checks (grupo de domain)"]
    g_domain__landing["landing (grupo de domain)"]
    g_domain__machine["machine (grupo de domain)"]
    g_domain__playbook["playbook (grupo de domain)"]
    g_domain__roles["roles (grupo de domain)"]
    g_domain__state["state (grupo de domain)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    m_application__board_sync["application.board_sync"]
    m_application__early_size["application.early_size"]
    m_application__issue_cache["application.issue_cache"]
    m_application__landing_regenerate["application.landing_regenerate"]
    m_application__owner_rules["application.owner_rules"]
    m_application__playbook_land["application.playbook_land"]
    m_application__board_sync --> g_application__lifecycle
    m_application__board_sync --> g_application__support
    m_application__board_sync --> g_domain__landing
    m_application__board_sync --> g_domain__state
    m_application__early_size --> g_application__landing
    m_application__early_size --> g_application__support
    m_application__early_size --> g_domain__landing
    m_application__early_size --> g_domain__roles
    m_application__early_size --> g_domain__state
    m_application__early_size --> g_pkg__agentic__shared
    m_application__issue_cache --> g_application__support
    m_application__issue_cache --> g_domain__machine
    m_application__landing_regenerate --> g_application__checks
    m_application__landing_regenerate --> g_application__landing
    m_application__landing_regenerate --> g_application__lifecycle
    m_application__landing_regenerate --> g_application__support
    m_application__landing_regenerate --> g_domain__checks
    m_application__landing_regenerate --> g_domain__landing
    m_application__landing_regenerate --> g_domain__machine
    m_application__landing_regenerate --> g_domain__state
    m_application__landing_regenerate --> g_pkg__agentic__shared
    m_application__owner_rules --> g_application__support
    m_application__owner_rules --> g_domain__roles
    m_application__owner_rules --> g_domain__state
    m_application__owner_rules --> g_pkg__agentic__shared
    m_application__playbook_land --> g_application__reflection__2
    m_application__playbook_land --> g_application__support
    m_application__playbook_land --> g_domain__checks
    m_application__playbook_land --> g_domain__playbook
    m_application__playbook_land --> g_domain__state
```
