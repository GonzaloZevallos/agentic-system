Esta página muestra las clases públicas de los módulos del grupo `support` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 6 de 10, con las clases en orden alfabético por módulo y clase.

- Padre: [Clases de application](classes-process-application.md)
- Hermanas:
  - [application: build](classes-process-application-build.md)
  - [application: checks (parte 1)](classes-process-application-checks-1.md)
  - [application: checks (parte 2)](classes-process-application-checks-2.md)
  - [application: definition](classes-process-application-definition.md)
  - [application: landing](classes-process-application-landing.md)
  - [application: lifecycle (parte 1)](classes-process-application-lifecycle-1.md)
  - [application: lifecycle (parte 2)](classes-process-application-lifecycle-2.md)
  - [application: lifecycle (parte 3)](classes-process-application-lifecycle-3.md)
  - [application: reflection](classes-process-application-reflection.md)
  - [application: support (parte 1)](classes-process-application-support-1.md)
  - [application: support (parte 10)](classes-process-application-support-10.md)
  - [application: support (parte 2)](classes-process-application-support-2.md)
  - [application: support (parte 3)](classes-process-application-support-3.md)
  - [application: support (parte 4)](classes-process-application-support-4.md)
  - [application: support (parte 5)](classes-process-application-support-5.md)
  - [application: support (parte 7)](classes-process-application-support-7.md)
  - [application: support (parte 8)](classes-process-application-support-8.md)
  - [application: support (parte 9)](classes-process-application-support-9.md)

```mermaid
classDiagram
    class ports__OpenPullRequests["OpenPullRequests"]
    class ports__OwnerRuleEntry["OwnerRuleEntry"]
    class ports__PendingPaths["PendingPaths"]
    class ports__PerfLock["PerfLock"]
    class ports__PerfRunner["PerfRunner"]
    class ports__Ports["Ports"]
    class ports__Presubmit["Presubmit"]
    class ports__ProcessReaper["ProcessReaper"]
    class ports__ProductKnowledge["ProductKnowledge"]
    class ports__ProductStack["ProductStack"]
    class ports__Prompts["Prompts"]
    class ports__QueueEntry["QueueEntry"]
    class ports__RateLimitWatch["RateLimitWatch"]
    class ports__RawResult["RawResult"]
    class ports__RemergeDiffUnsupported["RemergeDiffUnsupported"]
    ports__Ports --> ports__ProcessReaper
    ports__Ports --> ports__ProductKnowledge
    ports__Ports --> ports__ProductStack
    ports__Ports --> ports__Prompts
```

## Relaciones con otras páginas

- [application: checks (parte 2)](classes-process-application-checks-2.md)
  - `presubmit.CheckoutPresubmit` agrega a `ports.Ports`
- [application: landing](classes-process-application-landing.md)
  - `landing_plan.LandingContext` se asocia con `ports.Ports`
- [application: reflection](classes-process-application-reflection.md)
  - `issue_reads.ServedRound` se asocia con `ports.Ports`
- [application: support (parte 1)](classes-process-application-support-1.md)
  - `ports.Ports` se asocia con `limits.RunLimits`
- [application: support (parte 2)](classes-process-application-support-2.md)
  - `ports.Ports` se asocia con `ports.CheckScheduler`
  - `ports.RawResult` se asocia con `ports.CheckRuns`
- [application: support (parte 3)](classes-process-application-support-3.md)
  - `ports.Ports` se asocia con `ports.Commands`
  - `ports.Ports` se asocia con `ports.FlagVocabulary`
  - `ports.Ports` se asocia con `ports.GhCallLog`
  - `ports.RemergeDiffUnsupported` hereda de `ports.GitError`
- [application: support (parte 4)](classes-process-application-support-4.md)
  - `ports.Ports` se asocia con `ports.Inbox`
- [application: support (parte 7)](classes-process-application-support-7.md)
  - `ports.Ports` se asocia con `ports.RoleRunner`
  - `ports.Ports` se asocia con `ports.SampleApp`
- [application: support (parte 8)](classes-process-application-support-8.md)
  - `ports.Ports` se asocia con `ports.TaskDocuments`
  - `ports.Ports` se asocia con `ports.Tracker`
- [application: support (parte 9)](classes-process-application-support-9.md)
  - `ports.Ports` se asocia con `ports.Workspace`
