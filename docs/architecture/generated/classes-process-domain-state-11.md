Esta página muestra las clases públicas de los módulos del grupo `state` de `agentic.core.process.domain` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 11 de 12, con las clases en orden alfabético por módulo y clase.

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
  - [domain: state (parte 12)](classes-process-domain-state-12.md)
  - [domain: state (parte 2)](classes-process-domain-state-2.md)
  - [domain: state (parte 3)](classes-process-domain-state-3.md)
  - [domain: state (parte 4)](classes-process-domain-state-4.md)
  - [domain: state (parte 5)](classes-process-domain-state-5.md)
  - [domain: state (parte 6)](classes-process-domain-state-6.md)
  - [domain: state (parte 7)](classes-process-domain-state-7.md)
  - [domain: state (parte 8)](classes-process-domain-state-8.md)
  - [domain: state (parte 9)](classes-process-domain-state-9.md)

```mermaid
classDiagram
    class task__ReviewScopeRecord["ReviewScopeRecord"]
    class task__RoleRun["RoleRun"]
    class task__SettledRow["SettledRow"]
    class task__ShadowRecord["ShadowRecord"]
    class task__SlicesClosedPatch["SlicesClosedPatch"]
    class task__SplitTree["SplitTree"]
    class task__StackParent["StackParent"]
    class task__StackPause["StackPause"]
    class task__StackRestack["StackRestack"]
    class task__StackUnfetchable["StackUnfetchable"]
    class task__StallRecord["StallRecord"]
    class task__Subtask["Subtask"]
    class task__TaskInput["TaskInput"]
    class task__TaskState["TaskState"]
    task__TaskState --|> task__TaskInput
```

## Relaciones con otras páginas

- [domain: landing (parte 6)](classes-process-domain-landing-6.md)
  - `stacking.ParentLink` se asocia con `task.StackParent`
- [domain: state (parte 10)](classes-process-domain-state-10.md)
  - `task.TaskState` se asocia con `task.PlanRoute`
- [domain: state (parte 12)](classes-process-domain-state-12.md)
  - `task.Subtask` se asocia con `task_path.PromoteRequest`
  - `task.TaskState` se asocia con `task_path.Promotion`
- [domain: state (parte 5)](classes-process-domain-state-5.md)
  - `task.TaskState` se asocia con `task.ArmAssignment`
- [domain: state (parte 7)](classes-process-domain-state-7.md)
  - `task.TaskState` se asocia con `task.EvaluationRef`
- [domain: state (parte 8)](classes-process-domain-state-8.md)
  - `task.TaskState` se asocia con `task.FullChecksRecord`
  - `task.TaskState` se asocia con `task.InterviewStats`
- [domain: state (parte 9)](classes-process-domain-state-9.md)
  - `task.TaskState` se asocia con `task.ObjectsPause`
