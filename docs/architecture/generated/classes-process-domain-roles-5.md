Esta página muestra las clases públicas de los módulos del grupo `roles` de `agentic.core.process.domain` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo. El grupo se dividió por cantidad: esta es la parte 5 de 6, con las clases en orden alfabético por módulo y clase.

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
  - [domain: state (parte 7)](classes-process-domain-state-7.md)
  - [domain: state (parte 8)](classes-process-domain-state-8.md)
  - [domain: state (parte 9)](classes-process-domain-state-9.md)

```mermaid
classDiagram
    class schemas__PlatformAnswersWithAssumptions["PlatformAnswersWithAssumptions"]
    class schemas__Reflection["Reflection"]
    class schemas__Review["Review"]
    class schemas__RoleOutput["RoleOutput"]
    class schemas__Ruling["Ruling"]
    class schemas__SecurityFinding["SecurityFinding"]
    class schemas__SecurityReview["SecurityReview"]
    class schemas__SolutionTurn["SolutionTurn"]
    class schemas__StackProposal["StackProposal"]
    class schemas__Subtask["Subtask"]
    class schemas__TechAnswers["TechAnswers"]
    class schemas__TechAnswersWithAssumptions["TechAnswersWithAssumptions"]
    class schemas__TechPlan["TechPlan"]
    class schemas__TechPlanWithAssumptions["TechPlanWithAssumptions"]
    class schemas__UiDesignDraft["UiDesignDraft"]
    schemas__Reflection --|> schemas__RoleOutput
    schemas__Review --|> schemas__RoleOutput
    schemas__Ruling --|> schemas__RoleOutput
    schemas__SecurityReview --|> schemas__Review
    schemas__StackProposal --|> schemas__RoleOutput
    schemas__TechAnswers --|> schemas__RoleOutput
    schemas__TechAnswersWithAssumptions --|> schemas__TechAnswers
    schemas__TechPlan --|> schemas__RoleOutput
    schemas__TechPlanWithAssumptions --|> schemas__TechPlan
```

## Relaciones con otras páginas

- [domain: roles (parte 2)](classes-process-domain-roles-2.md)
  - `schemas.Answers` hereda de `schemas.RoleOutput`
  - `schemas.CarveOutOutput` hereda de `schemas.RoleOutput`
  - `schemas.Classification` hereda de `schemas.RoleOutput`
  - `schemas.Consolidation` hereda de `schemas.RoleOutput`
  - `schemas.Consultation` hereda de `schemas.RoleOutput`
  - `schemas.CopyDraft` hereda de `schemas.RoleOutput`
  - `schemas.CopyReview` hereda de `schemas.RoleOutput`
- [domain: roles (parte 3)](classes-process-domain-roles-3.md)
  - `schemas.Delivery` hereda de `schemas.RoleOutput`
  - `schemas.DesignDraft` hereda de `schemas.RoleOutput`
  - `schemas.DesignReview` hereda de `schemas.RoleOutput`
  - `schemas.Diagnosis` hereda de `schemas.RoleOutput`
  - `schemas.FinalValidation` hereda de `schemas.RoleOutput`
  - `schemas.UiDesignDraft` hereda de `schemas.DesignDraft`
- [domain: roles (parte 4)](classes-process-domain-roles-4.md)
  - `schemas.InterviewTurn` hereda de `schemas.RoleOutput`
  - `schemas.LandingDiagnosis` hereda de `schemas.RoleOutput`
  - `schemas.PRD` hereda de `schemas.RoleOutput`
  - `schemas.PlanCritique` hereda de `schemas.RoleOutput`
  - `schemas.PlanSize` hereda de `schemas.RoleOutput`
  - `schemas.PlatformAnswersWithAssumptions` hereda de `schemas.PlatformAnswers`
  - `schemas.PlatformAnswers` hereda de `schemas.RoleOutput`
  - `schemas.SolutionTurn` hereda de `schemas.InterviewTurn`
- [domain: roles (parte 6)](classes-process-domain-roles-6.md)
  - `schemas.UiDesignReview` hereda de `schemas.RoleOutput`
  - `schemas.Verdict` hereda de `schemas.RoleOutput`
