Esta página muestra los módulos del adaptador `adapters.github` y los imports que hacen; un nodo `<nombre> (paquete)` es otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El adaptador se dividió por cantidad: esta es la parte 2 de 2, con módulos consecutivos en orden alfabético; un import de un módulo de otra parte aparece como el nodo `adapters.github (paquete)`.

- Padre: [Paquetes de process](packages-process.md)
- Hermanas:
  - [adapters.claude_sdk](packages-process-adapters-claude_sdk.md)
  - [adapters.filesystem (parte 1)](packages-process-adapters-filesystem-1.md)
  - [adapters.filesystem (parte 2)](packages-process-adapters-filesystem-2.md)
  - [adapters.git](packages-process-adapters-git.md)
  - [adapters.github (parte 1)](packages-process-adapters-github-1.md)
  - [adapters.langgraph](packages-process-adapters-langgraph.md)
  - [adapters.shell](packages-process-adapters-shell.md)
  - [adapters.smtp](packages-process-adapters-smtp.md)
  - [adapters](packages-process-adapters.md)
  - [application](packages-process-application.md)
  - [domain](packages-process-domain.md)

```mermaid
graph TD
    g_pkg__application["application (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_adapters__github__gh_call_log["adapters.github.gh_call_log"]
    m_adapters__github__inbox["adapters.github.inbox"]
    m_adapters__github__label_timeline["adapters.github.label_timeline"]
    m_adapters__github__open_pull_requests["adapters.github.open_pull_requests"]
    m_adapters__github__rate_limit_watch["adapters.github.rate_limit_watch"]
    m_adapters__github__run["adapters.github.run"]
    m_adapters__github__tracker["adapters.github.tracker"]
    m_adapters__github__gh_call_log --> g_pkg__domain
    m_adapters__github__inbox --> g_pkg__application
    m_adapters__github__inbox --> g_pkg__domain
    m_adapters__github__inbox --> m_adapters__github__run
    m_adapters__github__inbox --> m_adapters__github__tracker
    m_adapters__github__label_timeline --> g_pkg__application
    m_adapters__github__label_timeline --> m_adapters__github__run
    m_adapters__github__open_pull_requests --> g_pkg__application
    m_adapters__github__rate_limit_watch --> g_pkg__domain
    m_adapters__github__rate_limit_watch --> m_adapters__github__run
    m_adapters__github__run --> g_pkg__application
    m_adapters__github__run --> g_pkg__domain
    m_adapters__github__tracker --> g_pkg__application
    m_adapters__github__tracker --> g_pkg__domain
    m_adapters__github__tracker --> m_adapters__github__open_pull_requests
    m_adapters__github__tracker --> m_adapters__github__run
```
