from pathlib import Path
import ast
import re

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMenu, QMessageBox
from qgis.PyQt.QtCore import Qt
from qgis.core import (
    QgsGeometry,
    QgsLineString,
    QgsMultiLineString,
    QgsMultiPolygon,
    QgsPolygon,
    QgsVectorLayer,
    QgsWkbTypes,
)

from .font_manager import load_embedded_fonts
from .layer_manager import TopoUaLayerManager
from .label_storage import LabelStorage, LabelStorageError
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
        load_embedded_fonts(self.plugin_dir)
        global explanations
        explanations = _read_explanations(
            self.plugin_dir / 'explanation.ini', iface.mainWindow())
        self.action = None
        self.toolbar = None
        self.dockwidget = None
        self.layer_manager = TopoUaLayerManager(
            iface, self.plugin_dir)
        self._canvas = iface.mapCanvas()
        self._canvas.contextMenuAboutToShow.connect(
            self._add_reverse_context_action)

    def initGui(self):
        self.action = QAction(
            QIcon(str(self.plugin_dir / 'images' / 'icon.svg')),
            'topo_ua', self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addPluginToMenu('&topo_ua', self.action)
        self.toolbar = self.iface.addToolBar("Topo UA")
        self.toolbar.setObjectName("TopoUaToolbar")
        self.toolbar.addAction(self.action)

    def unload(self):
        if self._canvas is not None:
            try:
                self._canvas.contextMenuAboutToShow.disconnect(
                    self._add_reverse_context_action)
            except (TypeError, RuntimeError):
                pass
            self._canvas = None
        if self.layer_manager:
            self.layer_manager.unload()
            self.layer_manager = None
        if self.action:
            self.iface.removePluginMenu('&topo_ua', self.action)
            if self.toolbar is not None:
                self.toolbar.removeAction(self.action)
                self.iface.mainWindow().removeToolBar(self.toolbar)
                self.toolbar.close()
                self.toolbar.setParent(None)
                self.toolbar.deleteLater()
                self.toolbar = None
            self.action = None
        if self.dockwidget:
            try:
                self.dockwidget.cleanup()
            except (TypeError, RuntimeError):
                pass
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

    def _add_reverse_context_action(self, menu, event):
        layer = self.iface.activeLayer()
        selected = (layer.selectedFeatures()
                    if layer is not None and hasattr(layer, 'selectedFeatures')
                    else [])
        feature = selected[0] if len(selected) == 1 else None
        supported = False
        if feature is not None and feature.hasGeometry():
            geometry = feature.geometry()
            supported = not geometry.isNull() and QgsWkbTypes.flatType(
                geometry.wkbType()) in (
                    QgsWkbTypes.LineString,
                    QgsWkbTypes.MultiLineString,
                    QgsWkbTypes.Polygon,
                    QgsWkbTypes.MultiPolygon,
                )

        action = menu.addAction('Реверс')
        action.setEnabled(supported)
        if supported:
            action.triggered.connect(
                lambda checked=False, target_layer=layer,
                feature_id=feature.id(): self._reverse_selected_geometry(
                    target_layer, feature_id))

        self._add_label_storage_context_actions(menu, layer)

    def _add_label_storage_context_actions(self, menu, layer):
        if not isinstance(layer, QgsVectorLayer):
            return
        if not layer.isValid():
            return

        try:
            storage = LabelStorage(layer)
        except LabelStorageError:
            return

        labels_menu = QMenu('Підписи', menu)
        exists = storage.table_exists()
        action_text = (
            'Перевірити сховище _labels'
            if exists
            else 'Створити сховище _labels'
        )
        action = labels_menu.addAction(action_text)
        action.triggered.connect(
            lambda checked=False, target=layer:
            self._manage_label_storage(target))
        menu.addMenu(labels_menu)

    def _manage_label_storage(self, layer):
        try:
            storage = LabelStorage(layer)
            was_created = not storage.table_exists()
            labels_layer = storage.ensure_table()
            problems = storage.validate_structure()
            count = storage.record_count()

            title = 'Сховище підписів'
            if problems:
                QMessageBox.warning(
                    self.iface.mainWindow(),
                    title,
                    f'Таблиця «{storage.table_name}» перевірена з '
                    f'зауваженнями:\n'
                    + '\n'.join(f'• {problem}' for problem in problems)
                    + f'\nЗаписів: {count}',
                )
                return

            message = (
                f'Створено таблицю «{storage.table_name}».'
                if was_created
                else f'Таблиця «{storage.table_name}» доступна.'
            )
            message += (
                f'\nCRS: {labels_layer.crs().authid()}'
                f'\nЗаписів: {count}'
            )
            QMessageBox.information(
                self.iface.mainWindow(),
                title,
                message,
            )
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Сховище підписів',
                str(error),
            )

    @staticmethod
    def _reversed_geometry(geometry):
        abstract = geometry.constGet()
        wkb_type = QgsWkbTypes.flatType(geometry.wkbType())

        if wkb_type == QgsWkbTypes.LineString:
            reversed_abstract = abstract.reversed()
        elif wkb_type == QgsWkbTypes.MultiLineString:
            if abstract.numGeometries() == 0:
                return QgsGeometry(abstract.clone())
            reversed_abstract = QgsMultiLineString()
            for index in range(abstract.numGeometries()):
                part = abstract.geometryN(index)
                if not isinstance(part, QgsLineString):
                    return None
                if not reversed_abstract.addGeometry(part.reversed()):
                    return None
        elif wkb_type == QgsWkbTypes.Polygon:
            reversed_abstract = TopoUa._reversed_polygon(abstract)
        elif wkb_type == QgsWkbTypes.MultiPolygon:
            if abstract.numGeometries() == 0:
                return QgsGeometry(abstract.clone())
            reversed_abstract = QgsMultiPolygon()
            for index in range(abstract.numGeometries()):
                part = abstract.geometryN(index)
                if not isinstance(part, QgsPolygon):
                    return None
                reversed_part = TopoUa._reversed_polygon(part)
                if reversed_part is None or not reversed_abstract.addGeometry(
                        reversed_part):
                    return None
        else:
            return None

        return (QgsGeometry(reversed_abstract)
                if reversed_abstract is not None else None)

    @staticmethod
    def _reversed_polygon(polygon):
        exterior = polygon.exteriorRing()
        if exterior is None and polygon.numInteriorRings() == 0:
            return polygon.clone()
        if exterior is None:
            return None
        result = QgsPolygon()
        result.setExteriorRing(exterior.reversed())
        for index in range(polygon.numInteriorRings()):
            ring = polygon.interiorRing(index)
            if ring is None:
                return None
            result.addInteriorRing(ring.reversed())
        return result

    def _reverse_selected_geometry(self, layer, feature_id):
        if layer is None or not layer.isValid():
            return
        feature = layer.getFeature(feature_id)
        if feature is None or not feature.hasGeometry():
            return
        reversed_geometry = self._reversed_geometry(feature.geometry())
        if reversed_geometry is None:
            return

        if not layer.isEditable() and not layer.startEditing():
            QMessageBox.warning(
                self.iface.mainWindow(), 'Реверс',
                f'Не вдалося увімкнути редагування шару «{layer.name()}».')
            return

        layer.beginEditCommand('Реверс геометрії')
        try:
            if not layer.changeGeometry(feature_id, reversed_geometry):
                layer.destroyEditCommand()
                QMessageBox.warning(
                    self.iface.mainWindow(), 'Реверс',
                    f'Не вдалося змінити геометрію об’єкта у шарі '
                    f'«{layer.name()}».')
                return
            layer.endEditCommand()
        except Exception:
            layer.destroyEditCommand()
            raise
        layer.triggerRepaint()
