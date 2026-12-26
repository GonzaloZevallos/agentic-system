Esta página muestra los módulos del adaptador `adapters.shell` y los imports que hacen; un nodo `<nombre> (paquete)` es otro paquete: con su página si es un paquete de `process`, sin ella si es de fuera.

- Padre: [Paquetes de process](packages-process.md)
- Hermanas:
  - [adapters.claude_sdk](packages-process-adapters-claude_sdk.md)
  - [adapters.filesystem (parte 1)](packages-process-adapters-filesystem-1.md)
  - [adapters.filesystem (parte 2)](packages-process-adapters-filesystem-2.md)
  - [adapters.git](packages-process-adapters-git.md)
  - [adapters.github (parte 1)](packages-process-adapters-github-1.md)
  - [adapters.github (parte 2)](packages-process-adapters-github-2.md)
  - [adapters.langgraph](packages-process-adapters-langgraph.md)
  - [adapters.smtp](packages-process-adapters-smtp.md)
  - [adapters](packages-process-adapters.md)
  - [application](packages-process-application.md)
  - [domain](packages-process-domain.md)

```mermaid
graph TD
    g_pkg__agentic__shared["agentic.shared (paquete)"]
    g_pkg__application["application (paquete)"]
    g_pkg__domain["domain (paquete)"]
    m_adapters__shell__commands["adapters.shell.commands"]
    m_adapters__shell__cpu_placement["adapters.shell.cpu_placement"]
    m_adapters__shell__inhibitor["adapters.shell.inhibitor"]
    m_adapters__shell__load_reader["adapters.shell.load_reader"]
    m_adapters__shell__perf_runner["adapters.shell.perf_runner"]
    m_adapters__shell__presence["adapters.shell.presence"]
    m_adapters__shell__reaper["adapters.shell.reaper"]
    m_adapters__shell__sample_app["adapters.shell.sample_app"]
    m_adapters__shell__stage0_candidate["adapters.shell.stage0_candidate"]
    m_adapters__shell__stop["adapters.shell.stop"]
    m_adapters__shell__commands --> g_pkg__agentic__shared
    m_adapters__shell__commands --> g_pkg__application
    m_adapters__shell__commands --> g_pkg__domain
    m_adapters__shell__commands --> m_adapters__shell__stop
    m_adapters__shell__perf_runner --> g_pkg__application
    m_adapters__shell__perf_runner --> g_pkg__domain
    m_adapters__shell__perf_runner --> m_adapters__shell__load_reader
    m_adapters__shell__perf_runner --> m_adapters__shell__stop
    m_adapters__shell__presence --> g_pkg__application
    m_adapters__shell__presence --> g_pkg__domain
    m_adapters__shell__reaper --> g_pkg__domain
    m_adapters__shell__sample_app --> g_pkg__agentic__shared
    m_adapters__shell__sample_app --> g_pkg__application
    m_adapters__shell__sample_app --> g_pkg__domain
    m_adapters__shell__sample_app --> m_adapters__shell__load_reader
    m_adapters__shell__stage0_candidate --> g_pkg__agentic__shared
    m_adapters__shell__stage0_candidate --> g_pkg__application
    m_adapters__shell__stage0_candidate --> g_pkg__domain
    m_adapters__shell__stop --> g_pkg__application
```
