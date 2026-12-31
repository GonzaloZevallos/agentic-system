Esta página muestra las clases públicas de los módulos del grupo `support` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 10 de 11, con las clases en orden alfabético por módulo y clase.

- Padre: [Clases de application](classes-process-application.md)
- Hermanas:
  - [application: build](classes-process-application-build.md)
  - [application: checks (parte 1)](classes-process-application-checks-1.md)
  - [application: checks (parte 2)](classes-process-application-checks-2.md)
  - [application: definition (parte 1)](classes-process-application-definition-1.md)
  - [application: definition (parte 2)](classes-process-application-definition-2.md)
  - [application: landing (parte 1)](classes-process-application-landing-1.md)
  - [application: landing (parte 2)](classes-process-application-landing-2.md)
  - [application: landing_batch](classes-process-application-landing_batch.md)
  - [application: lifecycle (parte 1)](classes-process-application-lifecycle-1.md)
  - [application: lifecycle (parte 2)](classes-process-application-lifecycle-2.md)
  - [application: lifecycle (parte 3)](classes-process-application-lifecycle-3.md)
  - [application: reflection (parte 1)](classes-process-application-reflection-1.md)
  - [application: reflection (parte 2)](classes-process-application-reflection-2.md)
  - [application: support (parte 1)](classes-process-application-support-1.md)
  - [application: support (parte 11)](classes-process-application-support-11.md)
  - [application: support (parte 2)](classes-process-application-support-2.md)
  - [application: support (parte 3)](classes-process-application-support-3.md)
  - [application: support (parte 4)](classes-process-application-support-4.md)
  - [application: support (parte 5)](classes-process-application-support-5.md)
  - [application: support (parte 6)](classes-process-application-support-6.md)
  - [application: support (parte 7)](classes-process-application-support-7.md)
  - [application: support (parte 8)](classes-process-application-support-8.md)
  - [application: support (parte 9)](classes-process-application-support-9.md)

```mermaid
classDiagram
    class ports__Tracker["Tracker"]
    class ports__TrackerCallFailed["TrackerCallFailed"]
    class ports__TrackerRateLimited["TrackerRateLimited"]
    class ports__TrackerRefused["TrackerRefused"]
    class ports__TrackerTimedOut["TrackerTimedOut"]
    class ports__TrackerTransient["TrackerTransient"]
    class ports__TrackerTurnRefused["TrackerTurnRefused"]
    class ports__TrackerUnreachable["TrackerUnreachable"]
    class ports__UnstageablePath["UnstageablePath"]
    class ports__Upstream["Upstream"]
    class ports__UpstreamMerge["UpstreamMerge"]
    class ports__Workspace["Workspace"]
    class preflight__RunsOnItsOwnCheckout["RunsOnItsOwnCheckout"]
    class preflight__ScratchInARepository["ScratchInARepository"]
    class run_role__Escalating["Escalating"]
    ports__TrackerRateLimited --|> ports__TrackerCallFailed
    ports__TrackerTimedOut --|> ports__TrackerCallFailed
    ports__TrackerTransient --|> ports__TrackerCallFailed
    ports__TrackerTurnRefused --|> ports__TrackerTransient
    ports__TrackerUnreachable --|> ports__TrackerCallFailed
```

## Relaciones con otras páginas

- [application: landing (parte 1)](classes-process-application-landing-1.md)
  - `landing_plan.LandingContext` se asocia con `ports.Upstream`
- [application: reflection (parte 2)](classes-process-application-reflection-2.md)
  - `reflect_branch.Verdict` se asocia con `ports.Upstream`
- [application: support (parte 11)](classes-process-application-support-11.md)
  - `run_role.EstimateCapReached` hereda de `run_role.Escalating`
  - `run_role.PromptFailure` hereda de `run_role.Escalating`
  - `run_role.RoleFailure` hereda de `run_role.Escalating`
  - `run_role.TaskCapReached` hereda de `run_role.Escalating`
- [application: support (parte 4)](classes-process-application-support-4.md)
  - `ports.HeldListMayBeCut` hereda de `ports.TrackerCallFailed`
  - `ports.UnstageablePath` hereda de `ports.GitError`
- [application: support (parte 7)](classes-process-application-support-7.md)
  - `ports.Ports` se asocia con `ports.Tracker`
  - `ports.Ports` se asocia con `ports.Workspace`
- [application: support (parte 9)](classes-process-application-support-9.md)
  - `ports.SystemRepo` se asocia con `ports.Tracker`
