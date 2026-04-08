# gaphor-project-plugin

![Python](https://img.shields.io/badge/python-3.11--3.13-blue)
![License](https://img.shields.io/badge/license-Apache--2.0-green)

Gaphor plugin for multi-model project management.

Lets you compose a Gaphor project from multiple `.gaphor` files (libraries),
keep them in sync, and export reusable packages — all from inside the Gaphor UI.

## Features

- **Add Library** — import an external Gaphor model via `git clone` or `git submodule`;
  all its elements become available in the current model.
- **Export as Library** — right-click any UML Package in the canvas or model browser
  and export it as a standalone `.gaphor` file for reuse in other projects.
- **Multi-file save** — when a project has libraries, each library is saved to its own
  `.gaphor` file; cross-file references are preserved as element IDs.
- **Library sync** — deleting a root Package from the model automatically removes the
  corresponding library entry from `project.yaml`.

## Requirements

- [Gaphor](https://gaphor.org) >= 2.23
- Python 3.11–3.13
- Git (required for the *Add Library* feature)

## Installation

```bash
pip install git+https://github.com/<owner>/gaphor-project-plugin.git
```

After installation, restart Gaphor. The plugin registers itself automatically via
the `gaphor.services` entry point — no manual activation needed.

## Development

```bash
poetry install
poetry run gaphor install-schemas   # required before running tests
poetry run pytest
```

## How it works

When a model is first opened with this plugin active, a `project.yaml` file is
created next to the `.gaphor` file. It records:

- `models` — an ordered list of `.gaphor` file paths (index 0 is the main model).
- `elements` — a mapping of `element_id → model_index` for every element across
  all libraries.

On subsequent opens, the plugin reads `project.yaml` and reloads each library into
Gaphor's element factory so all cross-model references resolve correctly.

The *Add Library* action clones the target repository, finds its `.gaphor` file,
loads it into a temporary factory, and merges the elements into the main factory.
Transitive dependencies declared in the library's own `project.yaml` are resolved
automatically.

## License

[Apache-2.0](LICENSE)
