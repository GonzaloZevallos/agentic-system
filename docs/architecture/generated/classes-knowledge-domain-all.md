Esta página muestra las clases públicas de todos los módulos de `agentic.core.knowledge.domain` y sus relaciones (herencia, composición, agregación y asociación); las relaciones con clases de otras páginas no se dibujan y se listan debajo del diagrama. Cada clase se identifica por su módulo y su nombre: si dos clases de la página se llaman igual, la etiqueta incluye el módulo.

- Padre: [Clases de domain](classes-knowledge-domain.md)

```mermaid
classDiagram
    class design_direction__DirectionReading["DirectionReading"]
    class knowledge_index__KnowledgeIndex["KnowledgeIndex"]
    class owner_rules__Entry["Entry"]
    class owner_rules__OwnerRule["OwnerRule"]
    class owner_rules__Rejected["Rejected"]
    class stack__Computed["Computed"]
    class stack__DeclaredRiskArea["DeclaredRiskArea"]
    class stack__DependsOn["DependsOn"]
    class stack__Disabled["Disabled"]
    class stack__KeyReference["KeyReference"]
    class stack__NotDeclared["NotDeclared"]
    class stack__StackUnreadable["StackUnreadable"]
    stack__NotDeclared --|> stack__StackUnreadable
```
