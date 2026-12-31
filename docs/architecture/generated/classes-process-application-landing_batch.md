Esta página muestra las clases públicas de los módulos del grupo `landing_batch` de `agentic.core.process.application` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo.

- Padre: [Clases de application](classes-process-application.md)
- Hermanas:
  - [application: build](classes-process-application-build.md)
  - [application: checks (parte 1)](classes-process-application-checks-1.md)
  - [application: checks (parte 2)](classes-process-application-checks-2.md)
  - [application: definition (parte 1)](classes-process-application-definition-1.md)
  - [application: definition (parte 2)](classes-process-application-definition-2.md)
  - [application: landing (parte 1)](classes-process-application-landing-1.md)
  - [application: landing (parte 2)](classes-process-application-landing-2.md)
  - [application: lifecycle (parte 1)](classes-process-application-lifecycle-1.md)
  - [application: lifecycle (parte 2)](classes-process-application-lifecycle-2.md)
  - [application: lifecycle (parte 3)](classes-process-application-lifecycle-3.md)
  - [application: reflection (parte 1)](classes-process-application-reflection-1.md)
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
    class landing_batch_facts__Collector["Collector"]
    class landing_batch_facts__MemberReading["MemberReading"]
    class landing_batch_round__ComposeFacts["ComposeFacts"]
    class landing_batch_round__Decision["Decision"]
    class landing_batch_round__DissolvedBatch["DissolvedBatch"]
    class landing_batch_round__Launch["Launch"]
    class landing_batch_round__Launched["Launched"]
    class landing_batch_verdict__BatchRead["BatchRead"]
    class landing_batch_verdict__StoredBatch["StoredBatch"]
    class poll_batch__BatchStep["BatchStep"]
```

## Relaciones con otras páginas

- [application: support (parte 7)](classes-process-application-support-7.md)
  - `poll_batch.BatchStep` se asocia con `ports.Ports`
- [application: support (parte 8)](classes-process-application-support-8.md)
  - `poll_batch.BatchStep` se asocia con `ports.RunLock`
