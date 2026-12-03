Esta página muestra las clases públicas de los módulos del grupo `checks` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo.

- Padre: [Clases de application](classes-process-application.md)
- Hermanas:
  - [application: build](classes-process-application-build.md)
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
  - [application: support (parte 6)](classes-process-application-support-6.md)
  - [application: support (parte 7)](classes-process-application-support-7.md)
  - [application: support (parte 8)](classes-process-application-support-8.md)
  - [application: support (parte 9)](classes-process-application-support-9.md)

```mermaid
classDiagram
    class ci_review__CiEvidence["CiEvidence"]
    class conflict_record__ConflictCarry["ConflictCarry"]
    class conflict_record__ConflictRound["ConflictRound"]
    class coverage_guard__InvariantCoverageGuard["InvariantCoverageGuard"]
    class master_health__MasterRedCarry["MasterRedCarry"]
    class perf__PerfExit["PerfExit"]
    class perf__PerfInterrupted["PerfInterrupted"]
    class perf__PerfRefused["PerfRefused"]
    class perf__Report["Report"]
    class presubmit__CheckoutPresubmit["CheckoutPresubmit"]
    class presubmit__ForwardForm["ForwardForm"]
    class presubmit__Readiness["Readiness"]
    class presubmit__Reuse["Reuse"]
    class run_check__RunCheck["RunCheck"]
    class schema_guard__RoleSchemaGuard["RoleSchemaGuard"]
    run_check__RunCheck o-- presubmit__CheckoutPresubmit
```

## Relaciones con otras páginas

- [application: support (parte 4)](classes-process-application-support-4.md)
  - `presubmit.Readiness` se asocia con `ports.LoadReader`
- [application: support (parte 6)](classes-process-application-support-6.md)
  - `presubmit.CheckoutPresubmit` agrega a `ports.Ports`
