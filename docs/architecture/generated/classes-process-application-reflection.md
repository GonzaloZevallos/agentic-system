Esta página muestra las clases públicas de los módulos del grupo `reflection` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo.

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
  - [application: support (parte 1)](classes-process-application-support-1.md)
  - [application: support (parte 10)](classes-process-application-support-10.md)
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
    class issue_reads__CachedIssueStates["CachedIssueStates"]
    class issue_reads__ServedRound["ServedRound"]
    class reflect__Fact["Fact"]
    class reflect__Reflected["Reflected"]
    class reflect_run__Known["Known"]
    class reflect_run__Outcome["Outcome"]
    class split_sweep__RepointResult["RepointResult"]
    class stack_review__StackReview["StackReview"]
    class stage0_escalation__Stage0Escalation["Stage0Escalation"]
    class stage0_failure__SmokeFailurePolicy["SmokeFailurePolicy"]
    class worktree_sweep__SweepCarry["SweepCarry"]
    issue_reads__ServedRound --> issue_reads__CachedIssueStates
```

## Relaciones con otras páginas

- [application: lifecycle (parte 3)](classes-process-application-lifecycle-3.md)
  - `issue_reads.ServedRound` se asocia con `round_reads.RoundReads`
- [application: support (parte 6)](classes-process-application-support-6.md)
  - `issue_reads.ServedRound` se asocia con `ports.Ports`
