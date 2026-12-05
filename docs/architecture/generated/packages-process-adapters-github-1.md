Esta página muestra los módulos del adaptador `adapters.github` y los imports que hacen; un nodo `<nombre> (paquete)` es otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera. El adaptador se dividió por cantidad: esta es la parte 1 de 2, con módulos consecutivos en orden alfabético; un import de un módulo de otra parte aparece como el nodo `adapters.github (paquete)`.

- Padre: [Paquetes de process](packages-process.md)
- Hermanas:
  - [adapters.claude_sdk](packages-process-adapters-claude_sdk.md)
  - [adapters.filesystem (parte 1)](packages-process-adapters-filesystem-1.md)
  - [adapters.filesystem (parte 2)](packages-process-adapters-filesystem-2.md)
  - [adapters.git](packages-process-adapters-git.md)
  - [adapters.github (parte 2)](packages-process-adapters-github-2.md)
  - [adapters.langgraph](packages-process-adapters-langgraph.md)
  - [adapters.shell](packages-process-adapters-shell.md)
  - [adapters.smtp](packages-process-adapters-smtp.md)
  - [adapters](packages-process-adapters.md)
  - [application](packages-process-application.md)
  - [domain](packages-process-domain.md)

```mermaid
graph TD
    g_pkg__adapters__github["adapters.github (paquete)"]
    g_pkg__application["application (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_adapters__github__account["adapters.github.account"]
    m_adapters__github__activity["adapters.github.activity"]
    m_adapters__github__board["adapters.github.board"]
    m_adapters__github__board_schema["adapters.github.board_schema"]
    m_adapters__github__ci_logs["adapters.github.ci_logs"]
    m_adapters__github__commit_ci["adapters.github.commit_ci"]
    m_adapters__github__format_fix_reads["adapters.github.format_fix_reads"]
    m_adapters__github__account --> g_pkg__adapters__github
    m_adapters__github__account --> g_pkg__application
    m_adapters__github__account --> g_pkg__domain
    m_adapters__github__activity --> g_pkg__adapters__github
    m_adapters__github__activity --> g_pkg__application
    m_adapters__github__activity --> g_pkg__domain
    m_adapters__github__board --> g_pkg__adapters__github
    m_adapters__github__board --> g_pkg__application
    m_adapters__github__board --> g_pkg__domain
    m_adapters__github__board_schema --> g_pkg__adapters__github
    m_adapters__github__board_schema --> g_pkg__application
    m_adapters__github__board_schema --> g_pkg__domain
    m_adapters__github__board_schema --> m_adapters__github__board
    m_adapters__github__ci_logs --> g_pkg__adapters__github
    m_adapters__github__ci_logs --> g_pkg__application
    m_adapters__github__ci_logs --> g_pkg__domain
    m_adapters__github__commit_ci --> g_pkg__adapters__github
    m_adapters__github__commit_ci --> g_pkg__domain
    m_adapters__github__format_fix_reads --> g_pkg__adapters__github
    m_adapters__github__format_fix_reads --> g_pkg__application
```
