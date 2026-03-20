# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project Overview

A **Gaphor plugin** that extends the Gaphor modeling tool with project management capabilities. All core logic lives in `gaphor_project_plugin/__init__.py`.

## Architecture

### Plugin Structure
- **Main class**: `ProjectPlugin(Service, ActionProvider)` — injected by Gaphor's DI with `tools_menu`, `event_manager`, `element_factory`, `modeling_language`, `main_window`, `file_manager`
- **Entry point**: `pyproject.toml` → `[project.entry-points."gaphor.services"]` → service name `"projects"`
- **Events**: subscribes via `event_manager.subscribe()`; handles `ModelReady`, `DiagramSelectionChanged`, `ModelSelectionChanged`, `ElementDeleted`
- **Actions**: `@action` decorator registers items in the Tools menu; async actions are used for anything involving dialogs or I/O

### Features

**Add Library** (`add_libraray_action` in Tools menu)
- Flow: dialog → git clone/submodule → load into temp factory → merge into main factory → collect transitive deps → save `project.yaml`
- `_show_add_library_dialog()`: shows `Adw.AlertDialog` with URL entry and submodule checkbox; returns `(url, add_as_submodule)` or `None`; passes `self.main_window.window` (the `Gtk.Window`) to `dialog.choose()` — not `self.main_window` (the service object)
- `_clone_repository(url, add_as_submodule)`: runs `git submodule add` or `git clone` via `subprocess`; initialises a git repo in `self.dir` if needed; returns `Path` to cloned dir
- `_load_library(clone_dir)`: globs for `*.gaphor`, loads into a fresh `ElementFactory` via `gaphor.storage.load`; returns `(lib_factory, gaphor_file_path)`
- `_register_library_elements(lib_factory, project_index)`: iterates temp factory, records `element.id → project_index` in `self.project['elements']`, writes each element into `self.element_factory._elements` (internal dict — no public adoption API exists); first-wins collision handling (logs warning, skips); `lib_factory._elements.clear()` before shutdown to prevent unlink through main event_manager
- `_collect_transitive_deps(lib_dir, seen)`: reads `lib_dir/project.yaml`, resolves transitive dependencies not already in `self.project["models"]`; returns list of `(abs_path, project-rel-str)`; `seen` is pre-seeded with already-registered paths

**Reload on project open** (`_reload_libraries`)
- Called from `init_project` when `project.yaml` already exists; skips index 0 (already loaded by Gaphor); loads each library into a temp factory and calls `_register_library_elements`

**Export Package as Library** (`export_package_as_library` in context menu)
- Right-click a `UML.Package` in diagram canvas or model browser → "Export as Library"
- `_collect_package_elements(package)` → `_collect_recursive()` performs three-tier traversal:
  1. Standard UML ownership via `owns()` from `gaphor.diagram.group`
  2. `ownedDiagram` (Gaphor extension, not in UML spec)
  3. `ownedPresentation` items within diagrams (leaf nodes, not traversed further)
- Cycle detection: `if element in elements` check before processing
- `_PackageExportAdapter` wraps collected elements for `storage.save_generator`; implements `__iter__`, `__contains__`, `size()`; uses dual storage (list for order, set for O(1) containment)

**Save splitting** (`_patch_file_manager_save` / `_restore_file_manager_save`)
- Installed when `project.yaml` exists; routes index-0 elements to main file, index 1+ to their own files
- Patch: async closure set as instance attribute on `file_manager`; for index 0 temporarily swaps `fm.element_factory` with `_ModelSaveAdapter` then calls original save (preserves status/error/events); for index 1+ writes directly via `storage.save_generator`
- Restore: `del self.file_manager.__dict__['save']` exposes original class method; called on every `ModelReady` and `shutdown`
- `_ModelSaveAdapter`: duck-types `ElementFactory` (`__iter__`, `__contains__`, `size()`); `__contains__` covers all elements (not just the file subset) so cross-file references are preserved as IDs

**Library deletion sync** (`_on_element_deleted` / `_remove_library`)
- `_on_element_deleted(event)`: handles `ElementDeleted`; if deleted element is a root package and last root of its library → `_remove_library`; otherwise removes only that element entry; saves YAML
- `_remove_library(library_index)`: removes path from `models`, purges all elements at that index from `elements`, decrements higher indices; updates `_library_roots`
- `_library_roots: dict[int, set[str]]`: tracks root-package IDs per library index; built during `_register_library_elements`

**Project YAML** (`project.yaml` in the model's directory)
- Tracks `models` (list of file paths, index 0 = main) and `elements` (dict of `element.id → model_index`)
- Created on first `ModelReady` for a new model; loaded and libraries reloaded on subsequent opens

### Helpers
- `add_model(model_filename, element_factory)`: appends a path to `self.project["models"]`, returns its index
- `add_element(model_index, element)`: records `element.id → model_index` in `self.project["elements"]`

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
