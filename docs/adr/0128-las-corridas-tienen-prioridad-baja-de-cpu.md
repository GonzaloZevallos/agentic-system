---
status: accepted
date: 2026-12-25
---

# Las corridas tienen prioridad baja de CPU

GH-1623. Las corridas compiten por la CPU con el trabajo propio del dueño de la máquina. Toda
corrida (`run`, `resume`, `merge`, `land`), la haya lanzado el poller o una persona, se baja la
prioridad a sí misma y a todo lo que arranca. El poller y la shell que la lanzó no cambian.

**Estado:** decidido en GH-1623.

1. **Un scope por corrida dentro de `agentic.slice`, con peso de CPU 10 y nice 10.**
   `agentic/core/process/adapters/shell/cpu_placement.py:SystemdCpuPlacement` le pide al manager de
   usuario, con `busctl --user`, el slice con `CPUWeight` y un scope
   `agentic-run-<pid>-<azar>.scope` con el pid del proceso y `CollectMode=inactive-or-failed`. Una
   corrida lanzada por otra recibe su propio scope. El nice es un objetivo absoluto, puesto con
   `os.setpriority` en cada hilo: un hilo que ya está en 10 o más queda como está
   (`SystemdCpuPlacement._renice`), y los hijos heredan cgroup y nice.
2. **Es un puerto, y no falla la corrida.**
   `agentic/core/process/application/ports.py:CpuPlacement` tiene un solo método, `lower`: `None` es
   ubicada, un texto es el motivo. Nunca lanza y todo lo que espera entra en un plazo de 10 s
   (`SystemdCpuPlacement.deadline_s`). `agentic/cli.py:_low_priority` lo llama antes de tomar el
   lock, después de los retornos de `--detach` y `--dry-run`; con motivo, imprime
   `agentic: low CPU priority unavailable: <motivo>` en stderr y el comando sigue igual.
3. **Solo ese adaptador cambia prioridades o crea unidades.** Lo comprueba
   `tests/test_architecture.py:test_only_the_placement_adapter_changes_priority_or_creates_units`.
4. **`adapters/shell/inhibitor.py` conserva su forma**: una función de módulo sin puerto
   (`inhibitor.hold`, que `agentic/cli.py:_inhibited` usa). No se migra.

## La delegación leída en la máquina

El peso solo existe si el manager de usuario tiene delegado el controlador `cpu`. Leído el
2026-12-25 en la máquina del dueño, uid 1000, con systemd 259:

```
$ cat /sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/cgroup.subtree_control
cpu memory pids
```

Donde no está delegado, el slice no tiene `cpu.weight` y el adaptador lo da como motivo
(`SystemdCpuPlacement._not_placed`); el nice se aplica igual.

## Por qué ADR-0052 no lo impide

[ADR-0052](0052-el-sistema-detiene-los-procesos-que-un-rol-dejo-en-segundo-plano.md) descartó un
scope de cgroup por intento como forma de **matar** procesos, porque ataría cada corrida a systemd y
cambiaría lo que significa `KillMode=process`. Acá el scope es uno por corrida, es opcional y solo
lleva prioridad: matar sigue yendo por marca (`agentic/core/process/adapters/shell/reaper.py`), y
`KillMode=process` (`scripts/systemd/agentic-poll.service.in`) sigue valiendo para las corridas que
no se pudieron ubicar.

## Límites

- Los contenedores que corre el daemon de Docker quedan fuera del slice: los arranca el daemon, no
  la corrida, así que no heredan su cgroup; el scope solo recibe el pid de la corrida
  (`agentic/core/process/adapters/shell/cpu_placement.py:SystemdCpuPlacement._place`).
- Las sesiones de login fuera del manager de usuario no están cubiertas por el peso, y una corrida
  lanzada desde una puede empezar hasta 10 s tarde (`SystemdCpuPlacement.deadline_s`).
- Las corridas vivas cuando esto llega se quedan donde están: `_low_priority` solo se llama al
  arrancar el comando.
- Que un `git` (`agentic/core/process/adapters/git/bounded.py`) o un `gh`
  (`agentic/core/process/adapters/github/run.py`) muerto por el stop de un scope se trate bien no
  está probado por un test.
- Un comando que convierte SIGTERM en otro código de salida no se reconoce como detenido:
  `agentic/core/process/adapters/shell/stop.py` solo mira `-15` y `143`.
- `merge` y `land` tienen `NullStopFlag` (`agentic/composition.py:default_ports`), así que un check
  local muerto ahí puede leerse como rojo.
