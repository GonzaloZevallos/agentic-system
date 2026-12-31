Esta página muestra las clases públicas de los módulos del grupo `support` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 11 de 11, con las clases en orden alfabético por módulo y clase.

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
    class run_role__EstimateCapReached["EstimateCapReached"]
    class run_role__EstimateStop["EstimateStop"]
    class run_role__GuardChain["GuardChain"]
    class run_role__Output["Output"]
    class run_role__PromptFailure["PromptFailure"]
    class run_role__RoleFailure["RoleFailure"]
    class run_role__TaskCapReached["TaskCapReached"]
    class spec_guard__Changed["Changed"]
    class spec_guard__Intact["Intact"]
    class spec_guard__Unreadable["Unreadable"]
    class stack_facts__StackMemo["StackMemo"]
    class stack_hold__StackHold["StackHold"]
```

## Relaciones con otras páginas

- [application: reflection (parte 1)](classes-process-application-reflection-1.md)
  - `plan_carve_out.Judged` se asocia con `run_role.Output`
- [application: support (parte 10)](classes-process-application-support-10.md)
  - `run_role.EstimateCapReached` hereda de `run_role.Escalating`
  - `run_role.PromptFailure` hereda de `run_role.Escalating`
  - `run_role.RoleFailure` hereda de `run_role.Escalating`
  - `run_role.TaskCapReached` hereda de `run_role.Escalating`
- [application: support (parte 2)](classes-process-application-support-2.md)
  - `run_role.Output` se asocia con `ports.CheckRuns`
- [application: support (parte 8)](classes-process-application-support-8.md)
  - `run_role.GuardChain` agrega a `ports.SchemaGuard`
