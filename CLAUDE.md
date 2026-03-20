# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a **Gaphor plugin** that extends the Gaphor modeling tool with project management capabilities. Gaphor is a UML/modeling application built on GTK4. The plugin integrates as a service into Gaphor's architecture.

## Architecture & Key Concepts

### Plugin Structure
- **Single-file plugin**: All core logic is in `gaphor_project_plugin/__init__.py`
- **Main class**: `ProjectPlugin` extends both `Service` and `ActionProvider` from Gaphor's ABC
- **Dependency injection**: Constructor receives `tools_menu`, `event_manager`, and `element_factory` from Gaphor's service container
- **Entry point**: Configured in `pyproject.toml` under `[project.entry-points."gaphor.services"]`

### Event-Driven Architecture
- The plugin subscribes to Gaphor events via `event_manager.subscribe()`
- Currently listens for `ModelReady` events when a model file is loaded
- Plans to handle file save events (see TODO comments)

### Action System
- Uses Gaphor's `@action` decorator to register menu items and keyboard shortcuts
- Actions are registered with name, label, and tooltip
- The `helloworld_action()` is a stub for the `Tools` menu entry

### Package Export Feature
- `export_package_as_library()` action allows exporting a UML Package as a standalone `.gaphor` file
- Uses `_collect_recursive()` to gather all owned elements (packages, classes, diagrams, etc.)
- Element collection uses Gaphor's `owns()` function from `gaphor.diagram.group` for standard UML ownership
- Additionally handles Gaphor-specific items: `ownedDiagram` and diagram `ownedPresentation` items
- `_PackageExportAdapter` wraps the collected elements for serialization via `storage.save_generator`
  - Implements `__iter__`, `__contains__`, and `size()` to match the expected interface

## Development Setup

### Prerequisites
- **Python 3.11-3.13** (NOT 3.14+; Gaphor doesn't support 3.14 yet)
- Poetry >=2.0
- Linux with GTK4 development headers (tests require dbus, mutter window manager)

### Installation & Commands
```bash
# Install dependencies
poetry install

# Install Gaphor schemas (required for testing)
poetry run gaphor install-schemas

# Run tests (requires X11/Wayland + dbus)
poetry run pytest

# Run single test
poetry run pytest tests/test_plugin.py::test_hello_world -v

# Build package
poetry build
```

### Testing
- Tests are in `tests/test_plugin.py` using pytest fixtures
- The CI pipeline (`.github/workflows/build.yml`) runs tests in a Fedora 41 container with all GTK dependencies
- Tests use Gaphor's `Application` fixture to spin up a full application instance
- Tests access the plugin via `session.get_service("project")`

## Configuration Files

- **pyproject.toml**: Package metadata, dependencies, pytest config, entry point registration
  - Requires Python 3.11-3.13
  - Dev dependency on Gaphor >=2.23
  - Entry point: service name "projects" maps to `ProjectPlugin` class
- **poetry.lock**: Locked dependency versions (use `poetry update` carefully due to GTK/Gaphor constraints)

## Code Style & Documentation

### Commenting Standards
- **All code must be properly commented** with docstrings and inline explanations
- Class docstrings should explain purpose and key interface requirements
- Method docstrings should document:
  - What the method does (one sentence)
  - What it returns or collects (for complex methods)
  - Args/parameters with types and meanings (for multi-parameter methods)
- Inline comments explain **design decisions** and **why**, not what (code is self-documenting)
  - Example: "Avoid `+=` on collection proxies; they don't support it" rather than "add to list"
  - Document Gaphor-specific extensions vs. standard UML semantics
- Comments for non-obvious control flow (cycle detection, order of operations, etc.)

### Export Implementation Details
The `_collect_recursive()` and `_PackageExportAdapter` have detailed comments explaining:
- **Dual storage** in adapter (list for iteration order, set for O(1) containment)
- **Three-tier traversal** in collection:
  1. Standard UML ownership via `owns()` (handles ownedElement, ownedMember)
  2. Gaphor extension for `ownedDiagram` (not in UML specification)
  3. Leaf nodes for diagram `ownedPresentation` (not traversed further)
- **Cycle handling** with element-in-set check before processing
- **Interface contract** required by `storage.save_generator` (`__iter__`, `__contains__`, `size()`)


## Common Development Notes

1. **Service Registration**: The plugin is auto-discovered by Gaphor via the entry point, so changes to the class name require updates to `pyproject.toml`.

2. **Event Handling**: Subscribe patterns in `__init__` persist for the plugin's lifetime. `shutdown()` is called on application exit.

3. **Logging**: Logger is initialized as `logging.getLogger(__name__)`, logs appear in Gaphor's output.

4. **Element Collection & Ownership** (see detailed comments in `_collect_recursive()`):
   - `_collect_recursive()` performs three-tier traversal with cycle detection
   - Tier 1: Standard UML ownership via `owns()` from `gaphor.diagram.group` (ownedElement, ownedMember)
   - Tier 2: Gaphor extension `ownedDiagram` (not in UML specification)
   - Tier 3: Diagram presentation items (`ownedPresentation`) collected as leaf nodes, not traversed further
   - Cycle detection: Check `if element in elements` before processing to handle graphs with multiple parents
   - Never use `+=` on Gaphor collection proxies (they don't support `__iadd__` or `__add__`); convert to list/set first

5. **Export Serialization** (see detailed comments in `_PackageExportAdapter`):
   - `_PackageExportAdapter` implements the interface required by `storage.save_generator`:
     - `__iter__`: yield elements in order for serialization
     - `__contains__`: check if element should be included (called during save)
     - `size()`: return element count
   - Dual storage pattern: list for iteration order, set for fast O(1) containment checks
   - The adapter is passed pre-collected elements; it does not perform traversal

6. **Incomplete Features**: Comments in `__init__.py` indicate planned overrides for file-save actions and YAML-based project configuration loading.

7. **GTK/GObject Introspection**: Code uses `gi` (GObject Introspection) to access Gtk/Adw libraries. Runtime requires GTK4, cairo, and libadwaita system packages.
