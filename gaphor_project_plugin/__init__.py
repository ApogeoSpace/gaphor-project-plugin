import logging
import gi
import yaml
import os
from pathlib import Path

from gaphor.abc import ActionProvider, Service
from gaphor.diagram.event import DiagramSelectionChanged
from gaphor.diagram.group import owns
from gaphor.ui.event import ModelSelectionChanged
from gaphor.ui.filedialog import save_file_dialog, GAPHOR_FILTER
from gaphor.storage import save_generator as storage_save_generator
from gaphor.core.modeling import Diagram

from gi.repository import Adw, Gio
from gaphor.core import action, event_handler
from gaphor.core.modeling.event import ModelReady
import gaphor.ui.diagrampage as diagrampage
import gaphor.ui.modelbrowser as modelbrowser
import gaphor.UML as UML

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


class ProjectPlugin(Service, ActionProvider):     # 1.

    def __init__(self, tools_menu, event_manager, element_factory):                  # 2.
        self.tools_menu = tools_menu
        self.event_manager = event_manager
        self.element_factory = element_factory
        event_manager.subscribe(self.init_project)
        self.logger = logging.getLogger(__name__)
        self.dir = None
        self.project = None
        self.PROJECTFILENAME = "project.yaml"
        tools_menu.add_actions(self)

        # Track selected package for export action
        self._selected_package_id = None
        event_manager.subscribe(self._on_selection_changed)
        event_manager.subscribe(self._on_model_browser_selection_changed)

        # Patch diagram context menu to add "Export as Library" action
        self._patch_context_menu()

    def shutdown(self):                              # 4.
        self.event_manager.unsubscribe(self._on_selection_changed)
        self.event_manager.unsubscribe(self._on_model_browser_selection_changed)
        self._restore_context_menu()
        self.tools_menu.remove_actions(self)

    @action(                                         
        name="addlibrary",
        label=("Add Library"),
        tooltip=("Add a gaphor model as a library"),
    )
    def add_libraray_action(self):
        main_window = self.main_window
        ...  # gtk code left out

    @event_handler(ModelReady)                            
    def init_project(self, event: ModelReady):

        dir, filename =os.path.split(str(event.filename))
        
        self.dir=dir
        if os.path.exists(os.path.join(dir, self.PROJECTFILENAME)):
            with open(os.path.join(dir, self.PROJECTFILENAME), "r") as f:
                self.project = yaml.safe_load(f)
        else:
            self.project = {
                "models": [],
                "elements": {},
            }
            self.add_model(filename, self.element_factory)
            with open(os.path.join(self.dir, self.PROJECTFILENAME), "w") as f:
                yaml.dump(self.project, f)
        self.logger.info(f"Project Plugin: dir: {self.dir} - filename: {filename} - loaded {len(self.project['models'])} for {len(self.project['elements'])}")

    def add_model(self, model_filename, element_factory):
        self.project["models"].append(model_filename)
        for e in element_factory:
            self.add_element(0, e)

    def add_element(self, model_index, element):
        self.project['elements'][element.id] = model_index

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
            for _ in storage_save_generator(f, _PackageExportAdapter(elements)):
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