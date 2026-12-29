Esta página muestra los grupos de módulos de `domain` y una flecha por cada grupo que importa módulos de otro; cada nodo `<nombre> (grupo)` tiene su página. Los imports hacia otros paquetes se leen en la página de cada grupo, y los grupos se definen en `CLUSTERS`, en `scripts/docs/groups.py`.

- Padre: [Paquetes de process](packages-process.md)
- Hermanas:
  - [adapters.claude_sdk](packages-process-adapters-claude_sdk.md)
  - [adapters.filesystem (parte 1)](packages-process-adapters-filesystem-1.md)
  - [adapters.filesystem (parte 2)](packages-process-adapters-filesystem-2.md)
  - [adapters.git](packages-process-adapters-git.md)
  - [adapters.github (parte 1)](packages-process-adapters-github-1.md)
  - [adapters.github (parte 2)](packages-process-adapters-github-2.md)
  - [adapters.langgraph](packages-process-adapters-langgraph.md)
  - [adapters.shell](packages-process-adapters-shell.md)
  - [adapters.smtp](packages-process-adapters-smtp.md)
  - [adapters](packages-process-adapters.md)
  - [application](packages-process-application.md)
- Grupos:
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

```mermaid
graph TD
    g_domain__checks["checks (grupo)"]
    g_domain__landing["landing (grupo)"]
    g_domain__machine["machine (grupo)"]
    g_domain__playbook["playbook (grupo)"]
    g_domain__roles["roles (grupo)"]
    g_domain__state["state (grupo)"]
    g_domain__checks --> g_domain__machine
    g_domain__checks --> g_domain__roles
    g_domain__checks --> g_domain__state
    g_domain__landing --> g_domain__checks
    g_domain__landing --> g_domain__machine
    g_domain__landing --> g_domain__roles
    g_domain__landing --> g_domain__state
    g_domain__machine --> g_domain__checks
    g_domain__machine --> g_domain__landing
    g_domain__machine --> g_domain__roles
    g_domain__machine --> g_domain__state
    g_domain__playbook --> g_domain__checks
    g_domain__playbook --> g_domain__landing
    g_domain__playbook --> g_domain__roles
    g_domain__playbook --> g_domain__state
    g_domain__roles --> g_domain__checks
    g_domain__roles --> g_domain__landing
    g_domain__roles --> g_domain__machine
    g_domain__roles --> g_domain__state
    g_domain__state --> g_domain__checks
    g_domain__state --> g_domain__landing
    g_domain__state --> g_domain__machine
    g_domain__state --> g_domain__roles
```
