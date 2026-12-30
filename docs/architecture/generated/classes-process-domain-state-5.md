Esta página muestra las clases públicas de los módulos del grupo `state` de `agentic.core.process.domain` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 5 de 12, con las clases en orden alfabético por módulo y clase.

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
  - [domain: state (parte 6)](classes-process-domain-state-6.md)
  - [domain: state (parte 7)](classes-process-domain-state-7.md)
  - [domain: state (parte 8)](classes-process-domain-state-8.md)
  - [domain: state (parte 9)](classes-process-domain-state-9.md)

```mermaid
classDiagram
    class spec_delivery__SpecRefusalRecord["SpecRefusalRecord"]
    class spec_delivery__SpecStatePatch["SpecStatePatch"]
    class spec_route__SpecRefusalPatch["SpecRefusalPatch"]
    class task__ArmAssignment["ArmAssignment"]
    class task__AssumptionRow["AssumptionRow"]
    class task__Carried["Carried"]
    class task__CarveRecord["CarveRecord"]
    class task__ChangesRequested["ChangesRequested"]
    class task__CheckRun["CheckRun"]
    class task__CiCancelRerun["CiCancelRerun"]
    class task__CiGhostDispatch["CiGhostDispatch"]
    class task__CiJobTiming["CiJobTiming"]
    class task__CiLogRecord["CiLogRecord"]
    class task__CiSpeculation["CiSpeculation"]
    spec_route__SpecRefusalPatch --> spec_delivery__SpecRefusalRecord
```

## Relaciones con otras páginas

- [domain: state (parte 11)](classes-process-domain-state-11.md)
  - `task.TaskState` se asocia con `task.ArmAssignment`
- [domain: state (parte 4)](classes-process-domain-state-4.md)
  - `spec_delivery.SpecStatePatch` se asocia con `spec_delivery.SpecContract`
- [domain: state (parte 7)](classes-process-domain-state-7.md)
  - `spec_route.SpecRefusalPatch` hereda de `task.EscalationPatch`
- [domain: state (parte 8)](classes-process-domain-state-8.md)
  - `task.FullChecksJob` hereda de `task.CiLogRecord`
