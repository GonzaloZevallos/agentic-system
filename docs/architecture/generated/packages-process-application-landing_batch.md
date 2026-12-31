Esta página muestra los módulos del grupo `landing_batch` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera.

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
  - [application: reflection (parte 1)](packages-process-application-reflection-1.md)
  - [application: reflection (parte 2)](packages-process-application-reflection-2.md)
  - [application: support (parte 1)](packages-process-application-support-1.md)
  - [application: support (parte 2)](packages-process-application-support-2.md)

```mermaid
graph TD
    g_application__support["support (grupo)"]
    g_domain__checks["checks (grupo de domain)"]
    g_domain__landing["landing (grupo de domain)"]
    g_domain__machine["machine (grupo de domain)"]
    g_domain__state["state (grupo de domain)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    m_application__landing_batch_facts["application.landing_batch_facts"]
    m_application__landing_batch_round["application.landing_batch_round"]
    m_application__landing_batch_verdict["application.landing_batch_verdict"]
    m_application__poll_batch["application.poll_batch"]
    m_application__landing_batch_facts --> g_application__support
    m_application__landing_batch_facts --> g_domain__landing
    m_application__landing_batch_facts --> g_domain__machine
    m_application__landing_batch_facts --> g_domain__state
    m_application__landing_batch_round --> g_application__support
    m_application__landing_batch_round --> g_domain__checks
    m_application__landing_batch_round --> g_domain__landing
    m_application__landing_batch_round --> g_domain__state
    m_application__landing_batch_round --> g_pkg__agentic__shared
    m_application__landing_batch_round --> m_application__landing_batch_verdict
    m_application__landing_batch_verdict --> g_application__support
    m_application__landing_batch_verdict --> g_domain__checks
    m_application__landing_batch_verdict --> g_domain__landing
    m_application__landing_batch_verdict --> g_pkg__agentic__shared
    m_application__poll_batch --> g_application__support
    m_application__poll_batch --> g_domain__landing
    m_application__poll_batch --> g_pkg__agentic__shared
    m_application__poll_batch --> m_application__landing_batch_facts
    m_application__poll_batch --> m_application__landing_batch_round
    m_application__poll_batch --> m_application__landing_batch_verdict
```
