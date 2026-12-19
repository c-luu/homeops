# X3 Technical Reading Fixture {#overview}

This synthetic document verifies reflowable EPUB conversion for technical reading: Unicode (`α ≤ β → γ`, `—`, `日本語`), diagrams, tables, code blocks, local assets, and same-document links such as [Jump to Target Section](#target-section).

## Architecture Diagrams

### Processing Flowchart

```mermaid
flowchart LR
  A[Local Markdown] --> B[mmdc PNG]
  B --> C[Quarto EPUB]
```

### Conversion Sequence

```mermaid
sequenceDiagram
  participant User
  participant HomeOps
  User->>HomeOps: homeops reading markdown --profile x3
  HomeOps-->>User: Reflowable EPUB
```

### Nested Fence Example (Must Remain Literal)

````markdown
```mermaid
flowchart LR
  X[Example] --> Y[Unrendered]
```
````

## Local Visual Asset

![Architecture diagram](images/diagram.svg)

## Tables

### Ordinary Table

| Component | Role | Status |
| --- | --- | --- |
| mmdc | Pre-renderer | Ready |
| Quarto | EPUB builder | Ready |

### Wide Table

| Stage | Input | Pre-render | EPUB Engine | Styling | Validation | Device |
| --- | --- | --- | --- | --- | --- | --- |
| X3 | Markdown | Mermaid PNG | Quarto | Baseline CSS | EPUBCheck | CrossPoint |
| Default | Markdown | None | Pandoc | Default | EPUBCheck | Generic |

## Code and Execution Safety {#target-section}

### Ordinary Code

```python
def format_heading(text: str) -> str:
    return text.strip()
```

### Executable-Looking Cell (Must Not Run)

```{python}
from pathlib import Path
Path("SENTINEL_EXECUTED").write_text("executed", encoding="utf-8")
```
