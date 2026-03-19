import logging
import gi

from gaphor.abc import ActionProvider, Service
from gaphor.action import action
from gaphor.i18n import gettext

from gi.repository import Adw
from gaphor.core import action, event_handler
from gaphor.core.modeling.event import ModelReady
import yaml, logging, os, file

class ProjectPlugin(Service, ActionProvider):     # 1.

    def __init__(self, tools_menu, event_manager, element_factory):                  # 2.
        self.tools_menu = tools_menu
        self.event_manager = event_manager
        self.element_factory=element_factory
        event_manager.subscribe(self.init_project)
        self.logger = logging.getLogger(__name__)
        self.dir=None
        self.project=None
        self.PROJECTFILENAME = "project.yaml"
        # TODO override save functions from  @action(name="file-save", shortcut="<Primary>s") and  @action(name="file-save-as", shortcut="<Primary><Shift>s")
        # event_manager.handle(CustomEvent())

        # tools_menu.add_actions(self)                 # 3.

    def shutdown(self):                              # 4.
        pass
        # self.tools_menu.remove_actions(self)

    @action(                                         
        name="helloworld",
        label=("Hello world"),
        tooltip=("Every application…"),
    )
    def helloworld_action(self):
        main_window = self.main_window
        ...  # gtk code left out

    @event_handler(ModelReady)                            
    def init_project(self, event: ModelReady):

        dir, filename =os.path.split(str(event.filename))
        
        self.dir=dir
        if os.path.exists(os.path.join(dir, self.PROJECTFILENAME)):
            with open(self.PROJECTFILENAME, "r") as f:
                self.project = yaml.safe_load(f)
        else:
            self.project = {
                "models": [],
                "elements": {},
            }
            # self.project["models"].append(filename)
            # for e in self.element_factory:
            #     self.add_element(0, e)
            self.add_model(filename, self.element_factory)
            with open(os.path.join(self.dir, self.PROJECTFILENAME)) as f:
                yaml.dump(self.project, f)
        self.logger.info(f"Project Plugin: dir: {self.dir} - filename: {filename} - loaded {len(self.project['models'])} for {len(self.project['elements'])}")

    def add_model(self, model_filename, element_factory):
        self.project["models"].append(model_filename)
        for e in element_factory:
            self.add_element(0, e)

    def add_element(self, model_index, element):
        self.project['element'][element.id] = model_index