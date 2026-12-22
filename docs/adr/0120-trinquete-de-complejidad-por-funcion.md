---
status: accepted
date: 2026-12-22
---

# Trinquete de complejidad por función

GH-1439. El repo no tiene un tope de complejidad por función, y activar las reglas de ruff sobre el
código existente fallaría en cientos de funciones. Este ADR registra las decisiones del trinquete
que las parte B y siguientes construyen; esta parte A solo declara el archivo como generado y deja
los mensajes de las guardas de arquitectura con su arreglo.

## Decisión

- **Las reglas quedan fuera del `select` de ruff.** Las reglas C901, PLR0911, PLR0912 y PLR0915 no
  entran en `select`. Las hace cumplir un trinquete por función, con clave `(ruta, qualname, regla)`
  y valores exactos.
- **El baseline solo se achica.** `--write` baja un valor o borra una entrada, y se niega a agregar
  una o a subir un valor. `--rename` mueve una clave sin subirla. Un diff del archivo nunca agrega
  una entrada ni sube un valor, salvo su creación en la parte B.
- **Umbrales y exclusiones viven solo en `pyproject.toml`.** La herramienta llama a ruff con
  `--isolated`, de modo que ninguna otra configuración cambia lo que cuenta, y ningún test ni script
  repite un número o una ruta.
- **El baseline se declara `generated:`.** `scripts/complexity_baseline.json` va bajo la clave
  `generated:` del stack, así que no cuenta contra el presupuesto de tamaño (D-973ac74f: los
  archivos generados nunca cuentan). La revisión sigue viendo su diff. La clave se lee del commit
  base de la tarea, por eso debe estar en master antes de que el archivo aterrice.
- **Un conflicto en el baseline se resuelve tomando cualquiera de los dos lados** y corriendo
  `--write`, que recalcula el archivo sin poder subirlo.
- **Costo.** Una pasada de ruff sobre `agentic/` por cada entrega que toca código fuente, lineal en
  el tamaño del paquete: unos 2 s esperados, acotado en 10 s.

## Guardas de arquitectura

Los mensajes de seis guardas de `tests/test_architecture.py` (la regla de dependencias y las de
lanzamiento de `gh` y `subprocess`) pasan por `remediation(regla, arreglo)` de
`tests/remediation.py`: una línea con lo violado y el arreglo, escrita para un agente. Ninguna guarda
cambia lo que afirma, solo su mensaje.

## Consecuencias

- La clave `generated:` rige desde la tarea siguiente al merge de esta parte.
- Este ADR toma el número 0120 por ser el siguiente libre en master.
