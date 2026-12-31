Esta página muestra los módulos del grupo `definition` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. Los imports hacia `domain` se resumen en un solo nodo `domain (paquete)` porque dibujar un nodo por grupo no cabe en el presupuesto de diagramas. El grupo se dividió por cantidad: esta es la parte 1 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [application](packages-process-application.md)
- Hermanas:
  - [application: build (parte 1)](packages-process-application-build-1.md)
  - [application: build (parte 2)](packages-process-application-build-2.md)
  - [application: checks (parte 1)](packages-process-application-checks-1.md)
  - [application: checks (parte 2)](packages-process-application-checks-2.md)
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
    g_application__checks["checks (grupo)"]
    g_application__definition__2["definition parte 2 (grupo)"]
    g_application__support["support (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_application__base_workflows["application.base_workflows"]
    m_application__classify["application.classify"]
    m_application__copy["application.copy"]
    m_application__define["application.define"]
    m_application__design["application.design"]
    m_application__design_direction["application.design_direction"]
    m_application__design_gate["application.design_gate"]
    m_application__design_question["application.design_question"]
    m_application__diagnose["application.diagnose"]
    m_application__base_workflows --> g_application__support
    m_application__base_workflows --> g_pkg__domain
    m_application__classify --> g_application__support
    m_application__classify --> g_pkg__agentic__shared
    m_application__classify --> g_pkg__domain
    m_application__copy --> g_application__support
    m_application__copy --> g_pkg__agentic__shared
    m_application__copy --> g_pkg__domain
    m_application__define --> g_application__definition__2
    m_application__define --> g_application__support
    m_application__define --> g_pkg__agentic__shared
    m_application__define --> g_pkg__domain
    m_application__design --> g_application__support
    m_application__design --> g_pkg__agentic__shared
    m_application__design --> g_pkg__domain
    m_application__design --> m_application__design_direction
    m_application__design_direction --> g_application__support
    m_application__design_direction --> g_pkg__domain
    m_application__design_gate --> g_application__support
    m_application__design_gate --> g_pkg__agentic__shared
    m_application__design_gate --> g_pkg__domain
    m_application__design_question --> g_application__support
    m_application__design_question --> g_pkg__agentic__shared
    m_application__design_question --> g_pkg__domain
    m_application__diagnose --> g_application__checks
    m_application__diagnose --> g_application__support
    m_application__diagnose --> g_pkg__agentic__shared
    m_application__diagnose --> g_pkg__domain
```
