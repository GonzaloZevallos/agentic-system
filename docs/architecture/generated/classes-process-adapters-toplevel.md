Esta página muestra las clases públicas de los módulos del grupo `toplevel` de `agentic.core.process.adapters` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo.

- Padre: [Clases de adapters](classes-process-adapters.md)
- Hermanas:
  - [adapters: claude_sdk](classes-process-adapters-claude_sdk.md)
  - [adapters: filesystem (parte 1)](classes-process-adapters-filesystem-1.md)
  - [adapters: filesystem (parte 2)](classes-process-adapters-filesystem-2.md)
  - [adapters: git](classes-process-adapters-git.md)
  - [adapters: github (parte 1)](classes-process-adapters-github-1.md)
  - [adapters: github (parte 2)](classes-process-adapters-github-2.md)
  - [adapters: shell](classes-process-adapters-shell.md)
  - [adapters: smtp](classes-process-adapters-smtp.md)

```mermaid
classDiagram
    class evaluation__ClosedInbox["ClosedInbox"]
    class evaluation__EvaluationStack["EvaluationStack"]
    class evaluation__EvaluationTracker["EvaluationTracker"]
    class evaluation__EvaluationWorkspace["EvaluationWorkspace"]
    class evaluation__EvaluationWrite["EvaluationWrite"]
    class offline__GithubCalled["GithubCalled"]
    class offline__NoGithub["NoGithub"]
    class playbook_land_record__FilesystemLandRecord["FilesystemLandRecord"]
    class reflection_record__FilesystemReflectionRecord["FilesystemReflectionRecord"]
    class telemetry__NoTelemetry["NoTelemetry"]
    class telemetry__RoleSpan["RoleSpan"]
    class telemetry__Telemetry["Telemetry"]
```

## Relaciones con otras páginas

- [adapters: claude_sdk](classes-process-adapters-claude_sdk.md)
  - `claude_sdk.runner.ClaudeSdkRunner` agrega a `telemetry.Telemetry`
