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

## Common Development Notes

1. **Service Registration**: The plugin is auto-discovered by Gaphor via the entry point, so changes to the class name require updates to `pyproject.toml`.

2. **Event Handling**: Subscribe patterns in `__init__` persist for the plugin's lifetime. `shutdown()` is called on application exit.

3. **Logging**: Logger is initialized as `logging.getLogger(__name__)`, logs appear in Gaphor's output.

4. **Incomplete Features**: Comments in `__init__.py` indicate planned overrides for file-save actions and YAML-based project configuration loading.

5. **GTK/GObject Introspection**: Code uses `gi` (GObject Introspection) to access Gtk/Adw libraries. Runtime requires GTK4, cairo, and libadwaita system packages.
