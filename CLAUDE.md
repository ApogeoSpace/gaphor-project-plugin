# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project Overview

A **Gaphor plugin** that extends the Gaphor modeling tool with project management capabilities. All core logic lives in `gaphor_project_plugin/__init__.py`.

## Architecture

### Plugin Structure
- **Main class**: `ProjectPlugin(Service, ActionProvider)` — injected by Gaphor's DI with `tools_menu`, `event_manager`, `element_factory`, `modeling_language`, `main_window`
- **Entry point**: `pyproject.toml` → `[project.entry-points."gaphor.services"]` → service name `"projects"`
- **Events**: subscribes via `event_manager.subscribe()`; currently handles `ModelReady`, `DiagramSelectionChanged`, `ModelSelectionChanged`
- **Actions**: `@action` decorator registers items in the Tools menu; async actions are used for anything involving dialogs or I/O

### Features

**Add Library** (`add_libraray_action` in Tools menu)
- Flow: dialog → git clone/submodule → load into temp factory → merge into main factory → save `project.yaml`
- `_show_add_library_dialog()`: shows `Adw.AlertDialog` with URL entry and submodule checkbox; returns `(url, add_as_submodule)` or `None`; passes `self.main_window.window` (the `Gtk.Window`) to `dialog.choose()` — not `self.main_window` (the service object)
- `_clone_repository(url, add_as_submodule)`: runs `git submodule add` or `git clone` via `subprocess`; initialises a git repo in `self.dir` if needed; returns `Path` to cloned dir
- `_load_library(clone_dir)`: globs for `*.gaphor`, loads into a fresh `ElementFactory` via `gaphor.storage.load`; returns `(lib_factory, gaphor_file_path)`
- `_register_library_elements(lib_factory, project_index)`: iterates temp factory, records `element.id → project_index` in `self.project['elements']`, writes each element into `self.element_factory._elements` (internal dict — no public adoption API exists); `lib_factory.shutdown()` is called in a `finally` block

**Export Package as Library** (`export_package_as_library` in context menu)
- Right-click a `UML.Package` in diagram canvas or model browser → "Export as Library"
- `_collect_package_elements(package)` → `_collect_recursive()` performs three-tier traversal:
  1. Standard UML ownership via `owns()` from `gaphor.diagram.group`
  2. `ownedDiagram` (Gaphor extension, not in UML spec)
  3. `ownedPresentation` items within diagrams (leaf nodes, not traversed further)
- Cycle detection: `if element in elements` check before processing
- `_PackageExportAdapter` wraps collected elements for `storage.save_generator`; implements `__iter__`, `__contains__`, `size()`; uses dual storage (list for order, set for O(1) containment)

**Project YAML** (`project.yaml` in the model's directory)
- Tracks `models` (list of file paths) and `elements` (dict of `element.id → model_index`)
- Created on first `ModelReady` event; updated when a library is added

### Key Gaphor Gotchas
- `main_window` is a service object (`gaphor.ui.mainwindow.MainWindow`), not a widget. Pass `main_window.window` to GTK APIs.
- `ElementFactory` has no public API for adopting external elements; write directly to `_elements` dict.
- Never use `+=` on Gaphor collection proxies (`ownedElement`, etc.); they don't support `__iadd__`. Convert to list/set first.
- `modeling_language` is required by `gaphor.storage.load` when loading into a temp factory.

## Development Setup

```bash
poetry install
poetry run gaphor install-schemas   # required before running tests
poetry run pytest
poetry run pytest tests/test_plugin.py::test_hello_world -v
poetry build
```

- Python 3.11–3.13 (Gaphor doesn't support 3.14+)
- Linux with GTK4, libadwaita, dbus, and a window manager (mutter) for tests
- Tests use Gaphor's `Application` fixture; access plugin via `session.get_service("project")`
- CI runs in a Fedora 41 container (`.github/workflows/build.yml`)

## Code Style

- Docstrings on every method: one-sentence summary, return value, and parameters for non-trivial methods
- Inline comments explain **why**, not what — especially for Gaphor-specific quirks and non-obvious control flow
- Keep it simple; don't over-engineer
