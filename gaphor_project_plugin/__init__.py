import logging
import shutil
import subprocess
import yaml
from pathlib import Path

from gaphor.abc import ActionProvider, Service
from gaphor.diagram.event import DiagramSelectionChanged
from gaphor.diagram.group import owns
from gaphor.ui.event import ModelSelectionChanged
from gaphor.ui.filedialog import save_file_dialog, GAPHOR_FILTER
from gaphor.core.modeling import Diagram, ElementFactory
from gaphor.core.modeling.presentation import Presentation
import gaphor.storage as storage

from gi.repository import Adw, Gio, Gtk
from gaphor.core import action, event_handler
from gaphor.core.modeling.event import ModelReady, ElementDeleted, ElementCreated, DerivedSet
from gaphor.transaction import Transaction
import gaphor.ui.diagrampage as diagrampage
import gaphor.ui.modelbrowser as modelbrowser
import gaphor.UML as UML

class _ModelSaveAdapter:
    """Adapter to save only the elements belonging to one model file.

    __iter__ yields only the file's elements; __contains__ covers all elements
    in the combined factory so cross-file references are preserved as IDs.
    """

    def __init__(self, file_elements, all_elements_set):
        self._elements = list(file_elements)
        self._all = all_elements_set

    def __iter__(self):
        return iter(self._elements)

    def __contains__(self, element):
        return element in self._all

    def size(self):
        return len(self._elements)


class _PackageExportAdapter:
    """Adapter for exporting a set of elements via gaphor.storage.save_generator.

    Implements the required interface:
    - __iter__: iterate over elements to serialize
    - __contains__: check if element should be included (called during serialization)
    - size(): return count of elements
    """

    def __init__(self, elements):
        # Store as list (for ordered iteration) and set (for fast containment checks)
        self._elements = list(elements)
        self._set = set(elements)

    def __iter__(self):
        """Yield elements for serialization."""
        return iter(self._elements)

    def __contains__(self, element):
        """Check if element is part of the export set (used by save_generator)."""
        return element in self._set

    def size(self):
        """Return total number of elements to be serialized."""
        return len(self._elements)


class ProjectPlugin(Service, ActionProvider):
    PROJECTFILENAME = "project.yaml"

    def __init__(self, tools_menu, event_manager, element_factory, modeling_language, main_window, file_manager):
        self.tools_menu = tools_menu
        self.event_manager = event_manager
        self.element_factory = element_factory
        self.modeling_language = modeling_language
        self.main_window = main_window
        self.file_manager = file_manager
        self._original_fm_save = None
        event_manager.subscribe(self.init_project)
        self.logger = logging.getLogger(__name__)
        self.dir = None
        self.project = None
        tools_menu.add_actions(self)

        # Track selected package for export action
        self._selected_package_id = None
        event_manager.subscribe(self._on_selection_changed)
        event_manager.subscribe(self._on_model_browser_selection_changed)

        # Track root packages per library index for deletion sync
        self._library_roots: dict[int, set[str]] = {}
        event_manager.subscribe(self._on_element_deleted)

        # Track newly-created elements whose namespace is not yet set
        self._pending_elements: dict[str, object] = {}
        event_manager.subscribe(self._on_element_created)
        event_manager.subscribe(self._on_owner_changed)

        # Patch diagram context menu to add "Export as Library" action
        self._patch_context_menu()

    def shutdown(self):
        self._restore_file_manager_save()
        self.event_manager.unsubscribe(self.init_project)
        self.event_manager.unsubscribe(self._on_selection_changed)
        self.event_manager.unsubscribe(self._on_model_browser_selection_changed)
        self.event_manager.unsubscribe(self._on_element_deleted)
        self.event_manager.unsubscribe(self._on_element_created)
        self.event_manager.unsubscribe(self._on_owner_changed)
        self._restore_context_menu()
        self.tools_menu.remove_actions(self)

    @action(
        name="addlibrary",
        label="Add Library",
        tooltip="Add a gaphor model as a library",
    )
    async def add_library_action(self):
        """Add a git-hosted Gaphor model as a library to the current project."""
        if self.project is None or self.dir is None:
            self.logger.warning("Cannot add library: no model is currently loaded.")
            return

        result = await self._show_add_library_dialog()
        if result is None:
            return
        url, add_as_submodule = result

        lib_factory = None
        try:
            clone_dir = self._clone_repository(url, add_as_submodule)
            lib_factory, gaphor_file = self._load_library(clone_dir)
            # Compute path relative to project directory for portability
            relative_path = gaphor_file.relative_to(self.dir).as_posix()
            project_index = len(self.project["models"])
            self._register_library_elements(lib_factory, project_index)
            self.project["models"].append(relative_path)
        except Exception as e:
            self.logger.error(f"Failed to add library: {e}")
            return
        finally:
            # Always shut down the temp factory to release its resources
            if lib_factory is not None:
                lib_factory.shutdown()

        # Load transitive dependencies declared in the library's own project.yaml.
        # Pre-seed seen with already-registered library paths to skip redundant traversal.
        seen = {(Path(self.dir) / p).resolve() for p in self.project["models"][1:]}
        try:
            transitive_deps = self._collect_transitive_deps(clone_dir, seen)
        except Exception as e:
            self.logger.error(f"Failed to collect transitive deps for '{relative_path}': {e}")
            transitive_deps = []

        for dep_abs, dep_rel in transitive_deps:
            dep_factory = None
            try:
                dep_factory = ElementFactory()
                with open(dep_abs, encoding="utf-8") as f:
                    storage.load(f, dep_factory, self.modeling_language)
                dep_index = len(self.project["models"])
                self._register_library_elements(dep_factory, dep_index)
                self.project["models"].append(dep_rel)
                self.logger.info(f"Added transitive library '{dep_rel}' with index {dep_index}")
            except Exception as e:
                self.logger.error(f"Failed to add transitive library '{dep_rel}': {e}")
            finally:
                if dep_factory is not None:
                    dep_factory.shutdown()

        # Persist updated project YAML
        with open(Path(self.dir) / self.PROJECTFILENAME, "w", encoding="utf-8") as f:
            yaml.dump(self.project, f)

        # Install the per-file save patch if not already active.
        # _patch_file_manager_save is only called from init_project when project.yaml
        # already existed on disk; the first time a library is added in a session it
        # would otherwise never be installed, causing all elements to be written to the
        # main file on the next save.
        self._patch_file_manager_save()

        self.logger.info(f"Added library '{relative_path}' with index {project_index}")

    async def _show_add_library_dialog(self) -> tuple | None:
        """Show dialog to collect git repository URL and submodule option.

        Returns (url, add_as_submodule) or None if user cancelled.
        """
        # Build custom content: URL entry and submodule checkbox stacked vertically
        content = Gtk.Box.new(Gtk.Orientation.VERTICAL, 8)
        content.set_margin_top(8)
        content.set_margin_bottom(8)

        url_entry = Gtk.Entry.new()
        url_entry.set_placeholder_text("https://github.com/user/library.git")
        url_entry.set_hexpand(True)
        content.append(url_entry)

        submodule_check = Gtk.CheckButton.new_with_label("Add as git submodule")
        submodule_check.set_active(True)  # Default: yes
        content.append(submodule_check)

        dialog = Adw.AlertDialog.new("Add Library", "Enter the git repository URL:")
        dialog.set_extra_child(content)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("add", "Add")
        dialog.set_default_response("add")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)

        response = await dialog.choose(self.main_window.window)
        if response != "add":
            return None

        url = url_entry.get_text().strip()
        if not url:
            return None

        return url, submodule_check.get_active()

    def _clone_repository(self, url: str, add_as_submodule: bool) -> Path:
        """Clone a git repository into self.dir.

        If add_as_submodule is True: ensures self.dir is a git repo (initialises
        if needed) and registers the clone as a git submodule. Otherwise performs
        a plain clone.

        Returns the Path to the cloned directory.
        Raises subprocess.CalledProcessError on git failure.
        """
        # Derive a local directory name from the URL (strip trailing slash and .git suffix)
        repo_name = url.rstrip("/").split("/")[-1].removesuffix(".git")
        clone_dir = Path(self.dir) / repo_name

        if add_as_submodule:
            # Ensure self.dir is already tracked by git before adding a submodule
            result = subprocess.run(
                ["git", "-C", self.dir, "rev-parse", "--git-dir"],
                capture_output=True,
            )
            if result.returncode != 0:
                subprocess.run(["git", "-C", self.dir, "init"], check=True)

            # git submodule add requires at least one commit in the parent repo;
            # create an empty initial commit if the repo has none yet
            has_commits = subprocess.run(
                ["git", "-C", self.dir, "rev-parse", "HEAD"],
                capture_output=True,
            )
            if has_commits.returncode != 0:
                subprocess.run(
                    ["git", "-C", self.dir, "commit", "--allow-empty", "-m", "Initial commit"],
                    check=True,
                )

            # git submodule add clones the repo AND registers it in .gitmodules
            try:
                subprocess.run(
                    ["git", "-C", self.dir, "submodule", "add", url, repo_name],
                    check=True,
                )
            except subprocess.CalledProcessError:
                # Clean up any partial clone left behind so the user can retry
                if clone_dir.exists():
                    shutil.rmtree(clone_dir)
                raise
        else:
            try:
                subprocess.run(
                    ["git", "-C", self.dir, "clone", url, repo_name],
                    check=True,
                )
            except subprocess.CalledProcessError:
                if clone_dir.exists():
                    shutil.rmtree(clone_dir)
                raise

        return clone_dir

    def _load_library(self, clone_dir: Path) -> tuple:
        """Find and load the .gaphor file from clone_dir into a temporary ElementFactory.

        Returns (lib_factory, gaphor_file_path).
        Raises FileNotFoundError if no .gaphor file is found.
        """
        gaphor_files = list(clone_dir.glob("*.gaphor"))
        if not gaphor_files:
            raise FileNotFoundError(f"No .gaphor file found in {clone_dir}")

        gaphor_file = gaphor_files[0]
        lib_factory = ElementFactory()

        with open(gaphor_file, encoding="utf-8") as f:
            storage.load(f, lib_factory, self.modeling_language)

        return lib_factory, gaphor_file

    def _register_library_elements(self, lib_factory, project_index: int) -> None:
        """Register all elements from lib_factory into self.element_factory.

        For each element:
        - Records element.id → project_index in self.project['elements']
        - Injects a 'project' attribute onto the element object for runtime access
        - Registers the element in self.element_factory's internal element store

        If an element ID is already registered (collision), the existing entry is
        kept and a warning is logged. First registration wins — this handles the
        common case where two libraries share elements from a common ancestor.

        Note: Accesses self.element_factory._elements (internal dict) to register
        elements without re-creating them. ElementFactory provides no public API
        for adopting externally-created elements.
        """
        adopted = []
        # Track colliding elements: map lib_factory Python object id → main_factory element.
        # Used afterwards to rewire references in adopted elements so they point to the
        # already-existing main_factory objects rather than the orphaned lib_factory ones.
        collision_replace: dict[int, object] = {}
        for el in lib_factory:
            if el.id in self.element_factory._elements:
                # Collision: another library already registered this ID.
                # Keep the existing entry (first-wins) — silently overwriting would
                # orphan the first element and corrupt project['elements'] bookkeeping.
                main_el = self.element_factory._elements[el.id]
                collision_replace[id(el)] = main_el
                self.logger.warning(
                    f"Element ID collision for {el.id!r} in library index {project_index}, "
                    f"already registered by library index {self.project['elements'].get(el.id)}. "
                    "Keeping existing entry."
                )
                continue
            self.project["elements"][el.id] = project_index
            # Identify root packages while associations are still intact
            if isinstance(el, UML.Package) and not el.namespace:
                self._library_roots.setdefault(project_index, set()).add(el.id)
            # Best-effort: inject project index directly onto element for fast lookup
            try:
                setattr(el, "project", project_index)
            except (AttributeError, TypeError):
                # Element uses __slots__ or disallows dynamic attributes;
                # the project['elements'] dict remains the authoritative mapping
                pass
            # Adopt the element into the main factory by writing its internal store
            self.element_factory._elements[el.id] = el
            adopted.append(el)

        # Re-point adopted elements to the main factory, then drain lib_factory._elements
        # before shutdown(). shutdown() calls flush() → element.unlink() on everything
        # still in _elements. Adopted elements now live in self.element_factory, so their
        # unlink() would route events through the main event_manager and trigger the undo
        # manager outside a transaction. Clearing _elements makes flush() a no-op.
        for el in adopted:
            el._model = self.element_factory
        lib_factory._elements.clear()

        # If there were collisions, adopted elements may hold direct Python object
        # references (via association attributes stored as _attr_name) to the
        # orphaned lib_factory versions of those elements. Replace them with the
        # corresponding main_factory objects so the model browser can find parents.
        if collision_replace:
            for el in adopted:
                for attr, val in list(vars(el).items()):
                    if id(val) in collision_replace:
                        # Single association (e.g. _namespace)
                        object.__setattr__(el, attr, collision_replace[id(val)])
                    elif isinstance(val, (set, frozenset)) and any(
                        id(v) in collision_replace for v in val
                    ):
                        # To-many association stored as a raw set
                        new_set = type(val)(
                            collision_replace.get(id(v), v) for v in val
                        )
                        object.__setattr__(el, attr, new_set)

        # Notify the UI (model browser) about each newly adopted element.
        # Writing directly to _elements bypasses ElementFactory.create_as(), which
        # normally fires ElementCreated. Without this, the browser tree never updates.
        #
        # Fire events in topological order (parents before children): if a child
        # ElementCreated fires before its parent is in the browser tree, the child
        # node is either lost or placed at the wrong level in the hierarchy.
        element_map = {el.id: el for el in adopted}
        ordered: list = []
        seen_ids: set = set()

        def _visit(el):
            if el.id in seen_ids:
                return
            seen_ids.add(el.id)
            ns = getattr(el, 'namespace', None)
            if ns is not None and hasattr(ns, 'id') and ns.id in element_map:
                _visit(element_map[ns.id])
            ordered.append(el)

        for el in adopted:
            _visit(el)

        # Wrap in a transaction so the undo manager has an active transaction
        # when it processes ElementCreated events. Without this it raises
        # NotInTransactionException and immediately unlinks every adopted element.
        with Transaction(self.event_manager):
            for el in ordered:
                self.event_manager.handle(ElementCreated(self.element_factory, el))

    @event_handler(ModelReady)
    def init_project(self, event: ModelReady):
        if not event.filename:
            return

        event_path = Path(str(event.filename))
        model_dir = event_path.parent
        filename = event_path.name
        self.dir = str(model_dir)
        self._library_roots = {}
        self._pending_elements = {}
        self._restore_file_manager_save()  # reset on every new model load
        project_yaml = model_dir / self.PROJECTFILENAME
        if project_yaml.exists():
            with open(project_yaml, encoding="utf-8") as f:
                # safe_load returns None on an empty file; default to empty project structure
                self.project = yaml.safe_load(f) or {"models": [], "elements": {}}
            self._reload_libraries()
            self._patch_file_manager_save()
        else:
            self.project = {
                "models": [],
                "elements": {},
            }
            self._add_model(filename, self.element_factory)
            with open(project_yaml, "w", encoding="utf-8") as f:
                yaml.dump(self.project, f)
        self.logger.info(f"Project Plugin: dir: {self.dir} - filename: {filename} - loaded {len(self.project['models'])} for {len(self.project['elements'])}")

    def _reload_libraries(self) -> None:
        """Reload all library models from project.yaml into element_factory.

        Called on project reopen. Skips index 0 (the main model, already loaded
        by Gaphor). Each library path in self.project["models"] is relative to
        self.dir.
        """
        for i, model_path in enumerate(self.project["models"][1:], start=1):
            lib_file = Path(self.dir) / model_path
            if not lib_file.exists():
                self.logger.warning(f"Library file not found, skipping: {lib_file}")
                continue

            lib_factory = None
            try:
                lib_factory = ElementFactory()
                with open(lib_file, encoding="utf-8") as f:
                    storage.load(f, lib_factory, self.modeling_language)
                self._register_library_elements(lib_factory, i)
            except Exception as e:
                self.logger.error(f"Failed to reload library '{model_path}': {e}")
            finally:
                if lib_factory is not None:
                    lib_factory.shutdown()

    def _collect_transitive_deps(self, lib_dir: Path, seen: set | None = None) -> list[tuple[Path, str]]:
        """Recursively collect transitive library dependencies from lib_dir/project.yaml.

        Returns a list of (absolute_path, project-relative path string) for each
        transitive dependency not already in self.project["models"].
        `seen` is a set of resolved absolute .gaphor paths already processed;
        pre-seeded by the caller with already-registered entries to skip redundant traversal.
        """
        if seen is None:
            seen = set()

        yaml_path = lib_dir / self.PROJECTFILENAME
        if not yaml_path.exists():
            return []

        with open(yaml_path, encoding="utf-8") as f:
            lib_project = yaml.safe_load(f) or {}

        result = []
        for dep_rel in (lib_project.get("models") or [])[1:]:
            dep_abs = (lib_dir / dep_rel).resolve()
            if dep_abs in seen:
                continue
            seen.add(dep_abs)

            try:
                dep_project_rel = dep_abs.relative_to(Path(self.dir).resolve()).as_posix()
            except ValueError:
                self.logger.warning(f"Transitive dep outside project dir, skipping: {dep_abs}")
                continue

            if dep_project_rel not in self.project["models"]:
                result.append((dep_abs, dep_project_rel))

            # Recurse: dep_abs.parent is the library directory containing its project.yaml.
            # This works because _load_library globs clone_dir/*.gaphor, so the .gaphor
            # file is always at the library root — same dir as project.yaml.
            result.extend(self._collect_transitive_deps(dep_abs.parent, seen))

        return result

    def _add_model(self, model_filename, element_factory):
        self.project["models"].append(model_filename)
        for e in element_factory:
            self._add_element(0, e)

    def _add_element(self, model_index, element):
        self.project['elements'][element.id] = model_index

    def _patch_file_manager_save(self):
        """Replace file_manager.save with a version that routes elements per-file."""
        if self._original_fm_save is not None:
            return  # already patched
        self._original_fm_save = self.file_manager.save
        plugin = self
        fm = self.file_manager

        async def _patched_save(filename):
            """Save main model and each library to its own .gaphor file."""
            if not plugin.project:
                return await plugin._original_fm_save(filename)

            all_elements = list(plugin.element_factory)
            all_set = set(all_elements)

            # Save each model file using a filtered adapter
            for idx, model_rel_path in enumerate(plugin.project["models"]):
                if idx != 0:
                    target_path = Path(plugin.dir) / model_rel_path
                    if not target_path.exists():
                        plugin.logger.warning(f"Library file not found, skipping save for '{model_rel_path}'")
                        continue
                file_elements = [
                    e for e in all_elements
                    if plugin.project["elements"].get(e.id, 0) == idx
                ]
                if idx == 0:
                    # Use original save for the main file: it owns the status window,
                    # error handling, ModelSaved event, and Notification.
                    # Temporarily swap element_factory so original_save serialises
                    # only index-0 elements while still resolving cross-file references
                    # (cross-file refs are preserved as IDs via __contains__ on all_set).
                    fm.element_factory = _ModelSaveAdapter(file_elements, all_set)
                    try:
                        await plugin._original_fm_save(filename)
                    finally:
                        fm.element_factory = plugin.element_factory
                else:
                    with target_path.open("w", encoding="utf-8") as out:
                        for _ in storage.save_generator(out, _ModelSaveAdapter(file_elements, all_set)):
                            pass

            # Persist project.yaml so it's always in sync with the saved .gaphor files.
            # This handles window-close saves: Gaphor prompts to save on close,
            # which triggers _patched_save, ensuring the YAML is never stale on disk.
            with open(Path(plugin.dir) / plugin.PROJECTFILENAME, "w", encoding="utf-8") as f:
                yaml.dump(plugin.project, f)

        self.file_manager.save = _patched_save

    def _restore_file_manager_save(self):
        """Remove the save patch, restoring FileManager to its original behaviour."""
        if self._original_fm_save is None:
            return
        try:
            del self.file_manager.__dict__['save']
        except KeyError:
            pass
        self._original_fm_save = None

    def _patch_context_menu(self):
        """Monkey-patch context menus to add 'Export as Library' for packages."""
        # Patch diagram canvas menu
        original_dp = diagrampage.popup_model
        self._original_diagrampage_popup_model = original_dp

        def _patched_dp(element):
            menu = original_dp(element)
            if isinstance(element, UML.Package):
                part = Gio.Menu.new()
                part.append("Export as Library", "win.export-package-as-library")
                menu.append_section(None, part)
            return menu

        diagrampage.popup_model = _patched_dp

        # Patch model browser menu
        original_mb = modelbrowser.popup_model
        self._original_modelbrowser_popup_model = original_mb

        def _patched_mb(element, modeling_language):
            menu = original_mb(element, modeling_language)
            if isinstance(element, UML.Package):
                part = Gio.Menu.new()
                part.append("Export as Library", "win.export-package-as-library")
                menu.append_section(None, part)
            return menu

        modelbrowser.popup_model = _patched_mb

    def _restore_context_menu(self):
        """Restore the original context menu functions."""
        if hasattr(self, '_original_diagrampage_popup_model'):
            diagrampage.popup_model = self._original_diagrampage_popup_model
        if hasattr(self, '_original_modelbrowser_popup_model'):
            modelbrowser.popup_model = self._original_modelbrowser_popup_model

    @event_handler(DiagramSelectionChanged)
    def _on_selection_changed(self, event):
        """Track the currently selected package."""
        item = event.focused_item
        if item and hasattr(item, 'subject') and isinstance(item.subject, UML.Package):
            self._selected_package_id = item.subject.id
        else:
            self._selected_package_id = None

    @event_handler(ModelSelectionChanged)
    def _on_model_browser_selection_changed(self, event):
        """Track the currently selected package from the model browser."""
        element = event.focused_element
        if isinstance(element, UML.Package):
            self._selected_package_id = element.id
        else:
            self._selected_package_id = None

    @action(
        name="export-package-as-library",
        label="Export as Library",
        tooltip="Export the selected package as a .gaphor library file",
    )
    async def export_package_as_library(self):
        """Export the selected package as a standalone .gaphor library file."""
        if not self._selected_package_id:
            return

        package = self.element_factory.lookup(self._selected_package_id)
        if package is None:
            return

        filename = await save_file_dialog(
            "Export Package as Library",
            filename=Path(package.name or "library").with_suffix(".gaphor"),
            filters=GAPHOR_FILTER,
        )
        if not filename:
            return

        elements = self._collect_package_elements(package)
        with open(filename, "w", encoding="utf-8") as f:
            for _ in storage.save_generator(f, _PackageExportAdapter(elements)):
                pass

        self.logger.info(f"Exported '{package.name}' to {filename}")

    def _collect_package_elements(self, package):
        """Collect a package and all its recursively-owned elements for export.

        Returns a set containing:
        - The package itself
        - All nested packages, classes, and other UML elements
        - All diagrams owned by elements in the package
        - All diagram presentation items (shapes, connectors, labels, etc.)
        """
        elements = set()
        self._collect_recursive(package, elements)
        return elements

    def _collect_recursive(self, element, elements):
        """Recursively traverse ownership hierarchy starting from element.

        1. The element itself
        2. Elements owned via standard UML ownership (ownedElement, ownedMember)
           using gaphor.diagram.group.owns() for proper semantics
        3. Diagrams owned by this element (Gaphor-specific, not in UML spec)
        4. Presentation items within diagrams (shapes, connectors, etc.)

        Args:
            element: Starting UML element or Diagram
            elements: Set to accumulate all found elements
        """
        # Skip if already processed (handles cycles and multiple parents)
        if element in elements:
            return
        elements.add(element)

        # Traverse standard UML ownership chain (ownedElement, ownedMember)
        # The owns() function from gaphor.diagram.group handles UML group semantics
        for owned in owns(element):
            self._collect_recursive(owned, elements)

        # Gaphor extension: elements can own diagrams (not in UML specification)
        if hasattr(element, 'ownedDiagram'):
            for diagram in element.ownedDiagram:
                self._collect_recursive(diagram, elements)

        # Leaf nodes: collect all presentation items within a diagram
        # (shapes, connectors, labels) - these are not traversed further
        if isinstance(element, Diagram):
            for item in element.ownedPresentation:
                elements.add(item)

    @event_handler(ElementCreated)
    def _on_element_created(self, event) -> None:
        """Track newly-created elements in project["elements"] by parent file index."""
        if not self.project:
            return
        element = event.element
        el_id = element.id
        # Library elements are pre-registered before their ElementCreated fires; skip them.
        if el_id in self.project["elements"]:
            return
        # Presentation items: affiliate with the same file as their diagram.
        if isinstance(element, Presentation):
            diagram = event.diagram
            if diagram is not None:
                self.project["elements"][el_id] = self.project["elements"].get(diagram.id, 0)
            else:
                self.project["elements"][el_id] = 0
            return
        # Model elements: resolve from namespace if already set.
        namespace = getattr(element, "namespace", None)
        if namespace is not None:
            self.project["elements"][el_id] = self.project["elements"].get(namespace.id, 0)
        else:
            # Namespace not yet set (race condition from toolbox drag); defer resolution.
            self._pending_elements[el_id] = element
            self.project["elements"][el_id] = 0  # provisional default

    @event_handler(DerivedSet)
    def _on_owner_changed(self, event) -> None:
        """Update file-index when an element's namespace is set or changes."""
        if not self.project:
            return
        element = event.element
        el_id = element.id
        # Only care about elements we're tracking
        if el_id not in self.project["elements"] and el_id not in self._pending_elements:
            return
        namespace = getattr(element, "namespace", None)
        new_index = self.project["elements"].get(namespace.id, 0) if namespace is not None else 0
        self.project["elements"][el_id] = new_index
        self._pending_elements.pop(el_id, None)

    @event_handler(ElementDeleted)
    def _on_element_deleted(self, event) -> None:
        """Remove deleted library elements from project tracking and save YAML.

        If the deleted element is the last root package of a library, removes the
        entire library (all its elements and the models entry) and re-indexes.
        For non-root elements, removes only that element.
        Does nothing if the element is not tracked. For main-model elements
        (index 0), removes only their tracking entry.
        """
        if not self.project:
            return
        el_id = event.element.id
        if el_id not in self.project["elements"]:
            return
        library_index = self.project["elements"][el_id]
        if library_index == 0:
            # Main model elements: just clean up the entry, no library removal
            del self.project["elements"][el_id]
        elif el_id in self._library_roots.get(library_index, set()):
            # A root package was deleted — remove it from roots tracking
            self._library_roots[library_index].discard(el_id)
            if not self._library_roots[library_index]:
                # Last root gone → remove the whole library
                self._remove_library(library_index)
            else:
                # Other roots still exist — remove only this element
                del self.project["elements"][el_id]
        else:
            del self.project["elements"][el_id]
        with open(Path(self.dir) / self.PROJECTFILENAME, "w", encoding="utf-8") as f:
            yaml.dump(self.project, f)

    def _remove_library(self, library_index: int) -> None:
        """Remove a library and all its elements from project tracking.

        Removes the library path from project['models'], purges all element
        entries for that index from project['elements'], then decrements all
        indices greater than library_index to keep the list contiguous.
        Also updates _library_roots to reflect the new indices.
        If the library directory is a git submodule, deinits and removes it;
        otherwise removes the cloned directory from disk.
        """
        library_path = self.project["models"][library_index]
        # The library dir is the parent folder of the .gaphor file (e.g. "my-lib/model.gaphor" → "my-lib")
        lib_dir_rel = str(Path(library_path).parent)

        if lib_dir_rel != ".":
            lib_dir_abs = Path(self.dir) / lib_dir_rel
            # Check if the directory is a registered git submodule
            is_submodule = subprocess.run(
                ["git", "-C", self.dir, "submodule", "status", lib_dir_rel],
                capture_output=True,
            ).returncode == 0

            if is_submodule:
                # Deinit, unregister from the index, and clean up the .git/modules entry
                subprocess.run(
                    ["git", "-C", self.dir, "submodule", "deinit", "-f", lib_dir_rel],
                    capture_output=True,
                )
                subprocess.run(
                    ["git", "-C", self.dir, "rm", "-f", lib_dir_rel],
                    capture_output=True,
                )
                shutil.rmtree(Path(self.dir) / ".git" / "modules" / lib_dir_rel, ignore_errors=True)
                self.logger.info(f"Removed git submodule '{lib_dir_rel}'")
            elif lib_dir_abs.exists():
                shutil.rmtree(lib_dir_abs)
                self.logger.info(f"Removed cloned library directory '{lib_dir_rel}'")

        # Remove the library path, then purge its elements and re-index in one pass
        del self.project["models"][library_index]
        self.project["elements"] = {
            eid: (idx - 1 if idx > library_index else idx)
            for eid, idx in self.project["elements"].items()
            if idx != library_index
        }
        self._library_roots = {
            (idx - 1 if idx > library_index else idx): roots
            for idx, roots in self._library_roots.items()
            if idx != library_index
        }
        self.logger.info(f"Removed library at index {library_index} from project")