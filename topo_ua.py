from pathlib import Path
import ast
import re

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox
from qgis.PyQt.QtCore import Qt

from .layer_manager import TopoUaLayerManager
from .topo_ua_dockwidget import TopoUaDockWidget


explanations = {}


def _read_explanations(path, parent=None):
    loaded = {}
    pattern = re.compile(r'^\s*(\d+)\s*=\s*(".*")\s*$')
    try:
        lines = path.read_bytes().decode('utf-8').splitlines()
    except (OSError, UnicodeDecodeError) as error:
        QMessageBox.warning(
            parent, 'topo_ua',
            f'Не вдалося прочитати explanation.ini:\n{error}')
        return loaded

    invalid_lines = []
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        match = pattern.match(line)
        if not match:
            invalid_lines.append(line_number)
            continue
        try:
            value = ast.literal_eval(match.group(2))
        except (SyntaxError, ValueError):
            invalid_lines.append(line_number)
            continue
        if not isinstance(value, str):
            invalid_lines.append(line_number)
            continue
        loaded[int(match.group(1))] = value
    if invalid_lines:
        QMessageBox.warning(
            parent, 'topo_ua',
            'Некоректні записи у explanation.ini, рядки: '
            + ', '.join(str(number) for number in invalid_lines[:20]))
    return loaded


class TopoUa:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = Path(__file__).parent
        global explanations
        explanations = _read_explanations(
            self.plugin_dir / 'explanation.ini', iface.mainWindow())
        self.action = None
        self.dockwidget = None
        self.layer_manager = TopoUaLayerManager(
            iface, self.plugin_dir)

    def initGui(self):
        self.action = QAction(
            QIcon(str(self.plugin_dir / 'images' / 'icon.svg')),
            'topo_ua', self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addPluginToMenu('&topo_ua', self.action)
        self.iface.addToolBarIcon(self.action)

    def unload(self):
        if self.layer_manager:
            self.layer_manager.unload()
            self.layer_manager = None
        if self.action:
            self.iface.removePluginMenu('&topo_ua', self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None
        if self.dockwidget:
            self.iface.removeDockWidget(self.dockwidget)
            self.dockwidget.deleteLater()
            self.dockwidget = None

    def run(self):
        if self.layer_manager is None:
            self.layer_manager = TopoUaLayerManager(
                self.iface, self.plugin_dir)
        if self.dockwidget is None:
            self.dockwidget = TopoUaDockWidget(
                self.iface.mainWindow(), self.iface, explanations,
                self.layer_manager)
            self.iface.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea,
                                     self.dockwidget)
            self.dockwidget.show()
            if self.dockwidget.is_collapsed:
                self.dockwidget.show_section(self.dockwidget.active_key)
            self.dockwidget.raise_()
        elif self.dockwidget.isVisible():
            self.dockwidget.hide()
        else:
            self.dockwidget.show()
            if self.dockwidget.is_collapsed:
                self.dockwidget.show_section(self.dockwidget.active_key)
            self.dockwidget.raise_()
