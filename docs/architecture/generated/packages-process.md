Esta página muestra los paquetes de `agentic.core.process`: `domain`, `application`, `adapters` y cada tipo de adaptador, con una flecha por cada paquete que importa a otro. Cada página dibuja los imports que hacen sus módulos, no quién los importa: las flechas que llegan a un paquete se leen en la página del paquete que importa.

- Páginas:
  - [domain](packages-process-domain.md)
    - [domain: checks (parte 1)](packages-process-domain-checks-1.md)
    - [domain: checks (parte 2)](packages-process-domain-checks-2.md)
    - [domain: landing (parte 1)](packages-process-domain-landing-1.md)
    - [domain: landing (parte 2)](packages-process-domain-landing-2.md)
    - [domain: machine (parte 1)](packages-process-domain-machine-1.md)
    - [domain: machine (parte 2)](packages-process-domain-machine-2.md)
    - [domain: machine (parte 3)](packages-process-domain-machine-3.md)
    - [domain: playbook](packages-process-domain-playbook.md)
    - [domain: roles (parte 1)](packages-process-domain-roles-1.md)
    - [domain: roles (parte 2)](packages-process-domain-roles-2.md)
    - [domain: state (parte 1)](packages-process-domain-state-1.md)
    - [domain: state (parte 2)](packages-process-domain-state-2.md)
  - [application](packages-process-application.md)
    - [application: build (parte 1)](packages-process-application-build-1.md)
    - [application: build (parte 2)](packages-process-application-build-2.md)
    - [application: checks (parte 1)](packages-process-application-checks-1.md)
    - [application: checks (parte 2)](packages-process-application-checks-2.md)
    - [application: definition (parte 1)](packages-process-application-definition-1.md)
    - [application: definition (parte 2)](packages-process-application-definition-2.md)
    - [application: landing (parte 1)](packages-process-application-landing-1.md)
    - [application: landing (parte 2)](packages-process-application-landing-2.md)
    - [application: landing_batch](packages-process-application-landing_batch.md)
    - [application: lifecycle (parte 1)](packages-process-application-lifecycle-1.md)
    - [application: lifecycle (parte 2)](packages-process-application-lifecycle-2.md)
    - [application: reflection (parte 1)](packages-process-application-reflection-1.md)
    - [application: reflection (parte 2)](packages-process-application-reflection-2.md)
    - [application: support (parte 1)](packages-process-application-support-1.md)
    - [application: support (parte 2)](packages-process-application-support-2.md)
  - [adapters](packages-process-adapters.md)
  - [adapters.claude_sdk](packages-process-adapters-claude_sdk.md)
  - [adapters.filesystem (parte 1)](packages-process-adapters-filesystem-1.md)
  - [adapters.filesystem (parte 2)](packages-process-adapters-filesystem-2.md)
  - [adapters.git](packages-process-adapters-git.md)
  - [adapters.github (parte 1)](packages-process-adapters-github-1.md)
  - [adapters.github (parte 2)](packages-process-adapters-github-2.md)
  - [adapters.langgraph](packages-process-adapters-langgraph.md)
  - [adapters.shell](packages-process-adapters-shell.md)
  - [adapters.smtp](packages-process-adapters-smtp.md)

```mermaid
graph TD
    g_pkg__adapters["adapters (paquete)"]
    g_pkg__adapters__claude_sdk["adapters.claude_sdk (paquete)"]
    g_pkg__adapters__filesystem["adapters.filesystem (paquete)"]
    g_pkg__adapters__git["adapters.git (paquete)"]
    g_pkg__adapters__github["adapters.github (paquete)"]
    g_pkg__adapters__langgraph["adapters.langgraph (paquete)"]
    g_pkg__adapters__shell["adapters.shell (paquete)"]
    g_pkg__adapters__smtp["adapters.smtp (paquete)"]
    g_pkg__application["application (paquete)"]
    g_pkg__domain["domain (paquete)"]
    g_pkg__adapters --> g_pkg__application
    g_pkg__adapters --> g_pkg__domain
    g_pkg__adapters__claude_sdk --> g_pkg__adapters
    g_pkg__adapters__claude_sdk --> g_pkg__adapters__git
    g_pkg__adapters__claude_sdk --> g_pkg__application
    g_pkg__adapters__claude_sdk --> g_pkg__domain
    g_pkg__adapters__filesystem --> g_pkg__adapters
    g_pkg__adapters__filesystem --> g_pkg__application
    g_pkg__adapters__filesystem --> g_pkg__domain
    g_pkg__adapters__git --> g_pkg__application
    g_pkg__adapters__git --> g_pkg__domain
    g_pkg__adapters__github --> g_pkg__application
    g_pkg__adapters__github --> g_pkg__domain
    g_pkg__adapters__langgraph --> g_pkg__adapters
    g_pkg__adapters__langgraph --> g_pkg__application
    g_pkg__adapters__langgraph --> g_pkg__domain
    g_pkg__adapters__shell --> g_pkg__application
    g_pkg__adapters__shell --> g_pkg__domain
    g_pkg__adapters__smtp --> g_pkg__application
    g_pkg__application --> g_pkg__domain
```
