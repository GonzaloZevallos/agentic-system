Esta página muestra los módulos del grupo `checks` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El grupo se dividió por cantidad: esta es la parte 1 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [application](packages-process-application.md)
- Hermanas:
  - [application: build (parte 1)](packages-process-application-build-1.md)
  - [application: build (parte 2)](packages-process-application-build-2.md)
  - [application: checks (parte 2)](packages-process-application-checks-2.md)
  - [application: definition (parte 1)](packages-process-application-definition-1.md)
  - [application: definition (parte 2)](packages-process-application-definition-2.md)
  - [application: landing (parte 1)](packages-process-application-landing-1.md)
  - [application: landing (parte 2)](packages-process-application-landing-2.md)
  - [application: landing_batch](packages-process-application-landing_batch.md)
  - [application: lifecycle (parte 1)](packages-process-application-lifecycle-1.md)
  - [application: lifecycle (parte 2)](packages-process-application-lifecycle-2.md)
  - [application: reflection (parte 1)](packages-process-application-reflection-1.md)
  - [application: reflection (parte 2)](packages-process-application-reflection-2.md)
  - [application: support (parte 1)](packages-process-application-support-1.md)
  - [application: support (parte 2)](packages-process-application-support-2.md)

```mermaid
graph TD
    g_application__reflection["reflection (grupo)"]
    g_application__support["support (grupo)"]
    g_domain__checks["checks (grupo de domain)"]
    g_domain__landing["landing (grupo de domain)"]
    g_domain__machine["machine (grupo de domain)"]
    g_domain__roles["roles (grupo de domain)"]
    g_domain__state["state (grupo de domain)"]
    m_application__adr_collision["application.adr_collision"]
    m_application__adr_commit["application.adr_commit"]
    m_application__api_break["application.api_break"]
    m_application__ci_flakes["application.ci_flakes"]
    m_application__ci_ref_sweep["application.ci_ref_sweep"]
    m_application__ci_rerun["application.ci_rerun"]
    m_application__ci_review["application.ci_review"]
    m_application__conflict_lane_round["application.conflict_lane_round"]
    m_application__conflict_record["application.conflict_record"]
    m_application__coverage_guard["application.coverage_guard"]
    m_application__drawing_probe["application.drawing_probe"]
    m_application__adr_collision --> g_application__support
    m_application__adr_collision --> g_domain__landing
    m_application__adr_commit --> g_application__support
    m_application__adr_commit --> g_domain__landing
    m_application__api_break --> g_application__support
    m_application__api_break --> g_domain__landing
    m_application__ci_flakes --> g_application__support
    m_application__ci_flakes --> g_domain__checks
    m_application__ci_flakes --> g_domain__state
    m_application__ci_ref_sweep --> g_application__reflection
    m_application__ci_ref_sweep --> g_application__support
    m_application__ci_ref_sweep --> g_domain__state
    m_application__ci_rerun --> g_application__support
    m_application__ci_rerun --> g_domain__checks
    m_application__ci_rerun --> g_domain__state
    m_application__ci_review --> g_application__support
    m_application__ci_review --> g_domain__checks
    m_application__ci_review --> g_domain__state
    m_application__conflict_lane_round --> g_domain__landing
    m_application__conflict_lane_round --> g_domain__state
    m_application__conflict_record --> g_application__support
    m_application__conflict_record --> g_domain__checks
    m_application__conflict_record --> g_domain__machine
    m_application__coverage_guard --> g_application__support
    m_application__coverage_guard --> g_domain__checks
    m_application__drawing_probe --> g_application__support
    m_application__drawing_probe --> g_domain__machine
    m_application__drawing_probe --> g_domain__roles
    m_application__drawing_probe --> g_domain__state
```
