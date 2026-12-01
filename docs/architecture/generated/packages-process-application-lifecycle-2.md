Esta página muestra los módulos del grupo `lifecycle` de `application` y los imports que hacen; un nodo `<nombre> (grupo)` es otro grupo de `application`, `<nombre> (grupo de domain)` un grupo de `domain` (cada grupo tiene su página) y `<nombre> (paquete)` otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. Los imports hacia `domain` se resumen en un solo nodo `domain (paquete)` porque dibujar un nodo por grupo no cabe en el presupuesto de diagramas. El grupo se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético, y las otras partes aparecen como nodos `<grupo> parte <n> (grupo)`.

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
  - [application: reflection (parte 1)](packages-process-application-reflection-1.md)
  - [application: reflection (parte 2)](packages-process-application-reflection-2.md)
  - [application: support (parte 1)](packages-process-application-support-1.md)
  - [application: support (parte 2)](packages-process-application-support-2.md)

```mermaid
graph TD
    g_application__build["build (grupo)"]
    g_application__definition["definition (grupo)"]
    g_application__landing["landing (grupo)"]
    g_application__lifecycle__1["lifecycle parte 1 (grupo)"]
    g_application__reflection["reflection (grupo)"]
    g_application__support["support (grupo)"]
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_application__restore["application.restore"]
    m_application__resume["application.resume"]
    m_application__risk_net["application.risk_net"]
    m_application__round_reads["application.round_reads"]
    m_application__schedule["application.schedule"]
    m_application__scratch_sweep["application.scratch_sweep"]
    m_application__split_sweep["application.split_sweep"]
    m_application__stage0_rotate["application.stage0_rotate"]
    m_application__stop["application.stop"]
    m_application__worktree_sweep["application.worktree_sweep"]
    m_application__restore --> g_application__landing
    m_application__restore --> g_application__lifecycle__1
    m_application__restore --> g_application__support
    m_application__restore --> g_pkg__domain
    m_application__restore --> m_application__resume
    m_application__resume --> g_application__build
    m_application__resume --> g_application__definition
    m_application__resume --> g_application__landing
    m_application__resume --> g_application__lifecycle__1
    m_application__resume --> g_application__reflection
    m_application__resume --> g_application__support
    m_application__resume --> g_pkg__agentic__shared
    m_application__resume --> g_pkg__domain
    m_application__risk_net --> g_application__support
    m_application__risk_net --> g_pkg__agentic__shared
    m_application__risk_net --> g_pkg__domain
    m_application__round_reads --> g_application__support
    m_application__schedule --> g_application__support
    m_application__schedule --> g_pkg__agentic__shared
    m_application__schedule --> g_pkg__domain
    m_application__scratch_sweep --> g_application__support
    m_application__scratch_sweep --> g_pkg__agentic__shared
    m_application__scratch_sweep --> g_pkg__domain
    m_application__split_sweep --> g_application__support
    m_application__split_sweep --> g_pkg__domain
    m_application__stage0_rotate --> g_application__support
    m_application__stage0_rotate --> g_pkg__domain
    m_application__stop --> g_application__support
    m_application__worktree_sweep --> g_application__support
    m_application__worktree_sweep --> g_pkg__domain
```
