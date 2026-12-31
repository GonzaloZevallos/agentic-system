Esta página muestra las clases públicas de los módulos del grupo `reflection` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 1 de 2, con las clases en orden alfabético por módulo y clase.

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
  - [application: reflection (parte 2)](classes-process-application-reflection-2.md)
  - [application: support (parte 1)](classes-process-application-support-1.md)
  - [application: support (parte 10)](classes-process-application-support-10.md)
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
    class board_migrate__Applied["Applied"]
    class board_migrate__DryRun["DryRun"]
    class board_migrate__NothingToDo["NothingToDo"]
    class board_migrate__Refused["Refused"]
    class board_migrate__Rejected["Rejected"]
    class board_migrate__SelfCheckFailed["SelfCheckFailed"]
    class board_migrate__UnknownOutcome["UnknownOutcome"]
    class budget_round__BudgetCarry["BudgetCarry"]
    class budget_round__BudgetSink["BudgetSink"]
    class issue_reads__CachedIssueStates["CachedIssueStates"]
    class issue_reads__ServedRound["ServedRound"]
    class plan_carve_out__Judged["Judged"]
    class plan_carve_out__PlanSteps["PlanSteps"]
    issue_reads__ServedRound --> issue_reads__CachedIssueStates
```

## Relaciones con otras páginas

- [application: lifecycle (parte 3)](classes-process-application-lifecycle-3.md)
  - `issue_reads.ServedRound` se asocia con `round_reads.RoundReads`
- [application: support (parte 11)](classes-process-application-support-11.md)
  - `plan_carve_out.Judged` se asocia con `run_role.Output`
- [application: support (parte 7)](classes-process-application-support-7.md)
  - `issue_reads.ServedRound` se asocia con `ports.Ports`
