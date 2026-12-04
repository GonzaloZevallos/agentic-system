Esta página muestra los nodos de la fase `design` del grafo de roles y las aristas que la unen con otras fases; un nodo `<fase> (fase)` es otra fase, que se detalla en su página. Una flecha punteada es una arista condicional y una llena es fija.

- Padre: [Grafo de roles](role-graph.md)
- Hermanas:
  - [build](role-graph-build.md)
  - [classify](role-graph-classify.md)
  - [define](role-graph-define.md)
  - [deliver](role-graph-deliver.md)
  - [Escalado y reanudación](role-graph-escalation.md)
  - [land](role-graph-land.md)
  - [plan](role-graph-plan.md)

```mermaid
graph TD
    design_gate["design_gate"]
    design_question["design_question"]
    design_review["design_review"]
    phase_define["define (fase)"]
    phase_plan["plan (fase)"]
    ui_screens["ui_screens"]
    ux_flow["ux_flow"]
    ux_walk["ux_walk"]
    design_gate -.-> design_question
    design_gate -.-> phase_plan
    design_gate -.-> ui_screens
    design_gate -.-> ux_flow
    design_question -.-> design_gate
    design_question -.-> phase_plan
    design_question -.-> ui_screens
    design_review -.-> design_question
    design_review -.-> phase_define
    design_review -.-> phase_plan
    design_review -.-> ui_screens
    phase_define -.-> design_gate
    phase_define -.-> design_question
    phase_define -.-> ui_screens
    phase_define -.-> ux_flow
    phase_define -.-> ux_walk
    phase_plan -.-> design_question
    ui_screens -.-> design_question
    ui_screens -.-> design_review
    ui_screens -.-> phase_plan
    ux_flow -.-> design_question
    ux_flow -.-> phase_plan
    ux_flow -.-> ux_walk
    ux_walk -.-> design_question
    ux_walk -.-> phase_plan
    ux_walk -.-> ui_screens
    ux_walk -.-> ux_flow
```

Pueden escalar: `design_gate`, `design_question`, `design_review`, `ui_screens`, `ux_flow`, `ux_walk`
