Esta página muestra los módulos del grupo `definition` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. Los imports hacia `domain` se resumen en un solo nodo `domain (paquete)` porque dibujar un nodo por grupo no cabe en el presupuesto de diagramas. El grupo se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

- Padre: [application](packages-process-application.md)
- Hermanas:
  - [application: build (parte 1)](packages-process-application-build-1.md)
  - [application: build (parte 2)](packages-process-application-build-2.md)
  - [application: checks (parte 1)](packages-process-application-checks-1.md)
  - [application: checks (parte 2)](packages-process-application-checks-2.md)
  - [application: definition (parte 1)](packages-process-application-definition-1.md)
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
    g_application__definition__1["definition parte 1 (grupo)"]
    g_application__support["support (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_application__discard["application.discard"]
    m_application__final_validation["application.final_validation"]
    m_application__footprint_round["application.footprint_round"]
    m_application__interview["application.interview"]
    m_application__interview_drawing["application.interview_drawing"]
    m_application__perf["application.perf"]
    m_application__qa_performance["application.qa_performance"]
    m_application__spec_draft["application.spec_draft"]
    m_application__validate_prd["application.validate_prd"]
    m_application__discard --> g_application__support
    m_application__discard --> g_pkg__agentic__shared
    m_application__discard --> g_pkg__domain
    m_application__final_validation --> g_application__definition__1
    m_application__final_validation --> g_application__support
    m_application__final_validation --> g_pkg__agentic__shared
    m_application__final_validation --> g_pkg__domain
    m_application__footprint_round --> g_application__support
    m_application__footprint_round --> g_pkg__domain
    m_application__interview --> g_application__support
    m_application__interview --> g_pkg__agentic__shared
    m_application__interview --> g_pkg__domain
    m_application__interview --> m_application__interview_drawing
    m_application__interview_drawing --> g_application__support
    m_application__interview_drawing --> g_pkg__domain
    m_application__perf --> g_application__support
    m_application__perf --> g_pkg__agentic__shared
    m_application__perf --> g_pkg__domain
    m_application__qa_performance --> g_application__support
    m_application__qa_performance --> g_pkg__agentic__shared
    m_application__qa_performance --> g_pkg__domain
    m_application__qa_performance --> m_application__perf
    m_application__spec_draft --> g_application__support
    m_application__spec_draft --> g_pkg__agentic__shared
    m_application__spec_draft --> g_pkg__domain
    m_application__validate_prd --> g_application__support
    m_application__validate_prd --> g_pkg__agentic__shared
    m_application__validate_prd --> g_pkg__domain
    m_application__validate_prd --> m_application__spec_draft
```
