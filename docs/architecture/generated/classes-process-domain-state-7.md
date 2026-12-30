Esta página muestra las clases públicas de los módulos del grupo `state` de `agentic.core.process.domain` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 7 de 12, con las clases en orden alfabético por módulo y clase.

- Padre: [Clases de domain](classes-process-domain.md)
- Hermanas:
  - [domain: checks (parte 1)](classes-process-domain-checks-1.md)
  - [domain: checks (parte 2)](classes-process-domain-checks-2.md)
  - [domain: checks (parte 3)](classes-process-domain-checks-3.md)
  - [domain: checks (parte 4)](classes-process-domain-checks-4.md)
  - [domain: checks (parte 5)](classes-process-domain-checks-5.md)
  - [domain: landing (parte 1)](classes-process-domain-landing-1.md)
  - [domain: landing (parte 2)](classes-process-domain-landing-2.md)
  - [domain: landing (parte 3)](classes-process-domain-landing-3.md)
  - [domain: landing (parte 4)](classes-process-domain-landing-4.md)
  - [domain: landing (parte 5)](classes-process-domain-landing-5.md)
  - [domain: landing (parte 6)](classes-process-domain-landing-6.md)
  - [domain: machine (parte 1)](classes-process-domain-machine-1.md)
  - [domain: machine (parte 2)](classes-process-domain-machine-2.md)
  - [domain: machine (parte 3)](classes-process-domain-machine-3.md)
  - [domain: machine (parte 4)](classes-process-domain-machine-4.md)
  - [domain: machine (parte 5)](classes-process-domain-machine-5.md)
  - [domain: machine (parte 6)](classes-process-domain-machine-6.md)
  - [domain: machine (parte 7)](classes-process-domain-machine-7.md)
  - [domain: machine (parte 8)](classes-process-domain-machine-8.md)
  - [domain: playbook (parte 1)](classes-process-domain-playbook-1.md)
  - [domain: playbook (parte 2)](classes-process-domain-playbook-2.md)
  - [domain: playbook (parte 3)](classes-process-domain-playbook-3.md)
  - [domain: roles (parte 1)](classes-process-domain-roles-1.md)
  - [domain: roles (parte 2)](classes-process-domain-roles-2.md)
  - [domain: roles (parte 3)](classes-process-domain-roles-3.md)
  - [domain: roles (parte 4)](classes-process-domain-roles-4.md)
  - [domain: roles (parte 5)](classes-process-domain-roles-5.md)
  - [domain: roles (parte 6)](classes-process-domain-roles-6.md)
  - [domain: state (parte 1)](classes-process-domain-state-1.md)
  - [domain: state (parte 10)](classes-process-domain-state-10.md)
  - [domain: state (parte 11)](classes-process-domain-state-11.md)
  - [domain: state (parte 12)](classes-process-domain-state-12.md)
  - [domain: state (parte 2)](classes-process-domain-state-2.md)
  - [domain: state (parte 3)](classes-process-domain-state-3.md)
  - [domain: state (parte 4)](classes-process-domain-state-4.md)
  - [domain: state (parte 5)](classes-process-domain-state-5.md)
  - [domain: state (parte 6)](classes-process-domain-state-6.md)
  - [domain: state (parte 8)](classes-process-domain-state-8.md)
  - [domain: state (parte 9)](classes-process-domain-state-9.md)

```mermaid
classDiagram
    class task__DrawingEscalationPatch["DrawingEscalationPatch"]
    class task__DrawingRow["DrawingRow"]
    class task__EarlySplitRow["EarlySplitRow"]
    class task__EscalationPatch["EscalationPatch"]
    class task__EscalationPauseEntry["EscalationPauseEntry"]
    class task__EstimateRecord["EstimateRecord"]
    class task__EstimateRevision["EstimateRevision"]
    class task__EvaluatedPatch["EvaluatedPatch"]
    class task__EvaluationRef["EvaluationRef"]
    class task__Failure["Failure"]
    class task__FailurePauseEntry["FailurePauseEntry"]
    class task__FindingRecord["FindingRecord"]
    class task__FinishedPatch["FinishedPatch"]
    class task__FlakeRecord["FlakeRecord"]
    task__DrawingEscalationPatch --|> task__EscalationPatch
    task__EvaluatedPatch --|> task__FinishedPatch
```

## Relaciones con otras páginas

- [domain: state (parte 11)](classes-process-domain-state-11.md)
  - `task.TaskState` se asocia con `task.EvaluationRef`
- [domain: state (parte 5)](classes-process-domain-state-5.md)
  - `spec_route.SpecRefusalPatch` hereda de `task.EscalationPatch`
- [domain: state (parte 6)](classes-process-domain-state-6.md)
  - `task.DrawingEscalationPatch` se asocia con `task.DrawingEscalation`
- [domain: state (parte 9)](classes-process-domain-state-9.md)
  - `task.PlanHeld` se asocia con `task.EstimateRecord`
