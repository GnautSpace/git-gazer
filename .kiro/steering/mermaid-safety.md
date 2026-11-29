# Mermaid Safety Steering — GitGazer

When generating or editing any Mermaid diagram code in this workspace:

1. **Always use `flowchart LR`** as the graph type for architectural diagrams unless explicitly told otherwise.
2. **Quote all labels** that contain spaces, punctuation, parentheses, or any non-alphanumeric character:
   ```
   A["my label (v2)"] --> B["other.module"]
   ```
3. **Never exceed 20 top-level nodes.** When a diagram would have more, group nodes using `subgraph` blocks.
4. **Every `subgraph` must be closed** by a matching `end`. Unclosed subgraphs are a hard error.
5. **Never hardcode node IDs** that collide with Mermaid reserved words: `subgraph`, `end`, `graph`, `flowchart`, `classDef`, `class`, `direction`.
6. After writing any Mermaid block, mentally verify balanced brackets `[]`, `()`, `{}` on every node definition line.

Violations of these rules will cause `MermaidSafetyError` to be raised at runtime.
