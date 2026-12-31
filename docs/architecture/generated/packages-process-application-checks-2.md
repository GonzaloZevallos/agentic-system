Esta página muestra los módulos del grupo `checks` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. Los imports hacia `domain` se resumen en un solo nodo `domain (paquete)` porque dibujar un nodo por grupo no cabe en el presupuesto de diagramas. El grupo se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [application](packages-process-application.md)
- Hermanas:
  - [application: build (parte 1)](packages-process-application-build-1.md)
  - [application: build (parte 2)](packages-process-application-build-2.md)
  - [application: checks (parte 1)](packages-process-application-checks-1.md)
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
    g_application__checks__1["checks parte 1 (grupo)"]
    g_application__definition["definition (grupo)"]
    g_application__landing["landing (grupo)"]
    g_application__support["support (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_application__drawing_probe["application.drawing_probe"]
    m_application__format_hold["application.format_hold"]
    m_application__full_checks["application.full_checks"]
    m_application__master_health["application.master_health"]
    m_application__merge_trust_cover["application.merge_trust_cover"]
    m_application__presubmit["application.presubmit"]
    m_application__run_check["application.run_check"]
    m_application__schema_guard["application.schema_guard"]
    m_application__security_axis["application.security_axis"]
    m_application__verifiers["application.verifiers"]
    m_application__drawing_probe --> g_application__support
    m_application__drawing_probe --> g_pkg__domain
    m_application__format_hold --> g_pkg__domain
    m_application__full_checks --> g_application__checks__1
    m_application__full_checks --> g_application__definition
    m_application__full_checks --> g_application__support
    m_application__full_checks --> g_pkg__agentic__shared
    m_application__full_checks --> g_pkg__domain
    m_application__full_checks --> m_application__presubmit
    m_application__master_health --> g_application__support
    m_application__master_health --> g_pkg__domain
    m_application__merge_trust_cover --> g_application__landing
    m_application__merge_trust_cover --> g_application__support
    m_application__merge_trust_cover --> g_pkg__domain
    m_application__presubmit --> g_application__checks__1
    m_application__presubmit --> g_application__support
    m_application__presubmit --> g_pkg__agentic__shared
    m_application__presubmit --> g_pkg__domain
    m_application__run_check --> g_application__support
    m_application__run_check --> g_pkg__domain
    m_application__run_check --> m_application__presubmit
    m_application__schema_guard --> g_pkg__domain
    m_application__security_axis --> g_application__support
    m_application__security_axis --> g_pkg__agentic__shared
    m_application__security_axis --> g_pkg__domain
    m_application__verifiers --> g_application__definition
    m_application__verifiers --> g_application__support
    m_application__verifiers --> g_pkg__agentic__shared
    m_application__verifiers --> g_pkg__domain
    m_application__verifiers --> m_application__full_checks
```
