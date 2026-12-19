from pathlib import Path
import ast
import re

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QAction,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)
from qgis.PyQt.QtCore import Qt
from qgis.core import (
    QgsCoordinateTransform,
    QgsFeature,
    QgsGeometry,
    QgsLineString,
    QgsMultiLineString,
    QgsMultiPolygon,
    QgsPolygon,
    QgsPointXY,
    QgsProject,
    QgsVectorDataProvider,
    QgsVectorLayer,
    QgsWkbTypes,
)

from .font_manager import load_embedded_fonts
from .layer_manager import (
    TopoUaLayerManager,
    normalize_geometry_to_multi_zm,
)
from .label_edit_tool import LabelEditMapTool
from .label_overlay import LabelOverlayController
from .label_overrides import LabelOverrideManager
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
        self.label_override_manager = LabelOverrideManager()
        self.label_override_manager.register()
        self._label_edit_tool = LabelEditMapTool(self._canvas, self)
        self._label_edit_active = False
        self._label_edit_windows = {}
        project = QgsProject.instance()
        project.layerWasAdded.connect(self._on_label_layer_added)
        project.layersWillBeRemoved.connect(self._on_label_layers_removed)
        for layer in project.mapLayers().values():
            self.label_override_manager.apply_to_layer(layer)
        self._canvas.contextMenuAboutToShow.connect(
            self._add_reverse_context_action)
        self._canvas.mapToolSet.connect(self._on_canvas_map_tool_set)
        self._label_overlay = LabelOverlayController(self._canvas, self)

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
        if getattr(self, '_label_overlay', None) is not None:
            self._label_overlay.cleanup()
            self._label_overlay = None
        if self._canvas is not None:
            try:
                self._canvas.contextMenuAboutToShow.disconnect(
                    self._add_reverse_context_action)
            except (TypeError, RuntimeError):
                pass
            try:
                self._canvas.mapToolSet.disconnect(
                    self._on_canvas_map_tool_set)
            except (TypeError, RuntimeError):
                pass
            self._canvas = None
        project = QgsProject.instance()
        try:
            project.layerWasAdded.disconnect(self._on_label_layer_added)
        except (TypeError, RuntimeError):
            pass
        try:
            project.layersWillBeRemoved.disconnect(
                self._on_label_layers_removed)
        except (TypeError, RuntimeError):
            pass
        if self.label_override_manager:
            self.label_override_manager.unregister()
            self.label_override_manager = None
        if self._label_edit_tool is not None:
            if self._label_edit_active:
                self._label_edit_tool.deactivate()
            self._label_edit_tool = None
        for key in list(self._label_edit_windows.keys()):
            self._close_label_edit_window(key)
        self._label_edit_windows = {}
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

    def _on_label_layer_added(self, layer):
        if self.label_override_manager:
            self.label_override_manager.apply_to_layer(layer)

    def _on_label_layers_removed(self, layer_ids):
        if self.label_override_manager:
            for layer_id in layer_ids:
                self.label_override_manager.remove_layer(layer_id)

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
        self._add_label_lifecycle_context_actions(
            menu, layer, feature)
        self._add_change_layer_submenu(menu)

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
            'Перевірити центральне сховище підписів'
            if exists
            else 'Створити центральне сховище підписів'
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

    def _add_label_lifecycle_context_actions(
            self, menu, layer, feature):
        if not isinstance(layer, QgsVectorLayer):
            return
        if feature is None:
            return

        try:
            storage = LabelStorage(layer)
        except LabelStorageError:
            return

        lifecycle_menu = QMenu('Індивідуальні підписи', menu)
        try:
            feature_id = storage.feature_id_for_feature(feature)
        except LabelStorageError as error:
            lifecycle_menu.addAction(
                f'Немає стабільного feature_id: {error}'
            ).setEnabled(False)
            menu.addMenu(lifecycle_menu)
            return

        try:
            labels = self._rendered_labels_for_feature(layer, feature)
        except LabelStorageError as error:
            lifecycle_menu.addSeparator()
            lifecycle_menu.addAction(
                f'Немає актуальних результатів підписування: {error}'
            ).setEnabled(False)
            menu.addMenu(lifecycle_menu)
            return

        if not labels:
            lifecycle_menu.addAction(
                'Для об’єкта немає відображених підписів'
            ).setEnabled(False)
            menu.addMenu(lifecycle_menu)
            return

        label_groups = {}
        for label in labels:
            label_groups.setdefault(label['label_id'], []).append(label)

        for label_id, instances in label_groups.items():
            label = instances[0]
            label_text = label['text'] or 'Без тексту'
            label_menu = lifecycle_menu.addMenu(
                f'{label_text} [{label_id}]')

            if len(instances) > 1:
                label_menu.addAction(
                    'Кілька екземплярів одного підпису: '
                    'редагування недоступне'
                ).setEnabled(False)
                continue

            try:
                record = (
                    storage.get_record(feature_id, label_id)
                    if storage.table_exists()
                    else None
                )
            except LabelStorageError as error:
                label_menu.addAction(
                    f'Помилка сховища: {error}'
                ).setEnabled(False)
                continue
            status = (
                'Індивідуальний запис існує'
                if record is not None
                else 'Нормативний підпис без індивідуальних змін'
            )
            label_menu.addAction(status).setEnabled(False)
            label_menu.addSeparator()
            self._add_label_record_actions(
                label_menu,
                target_layer=layer,
                feature_id=feature_id,
                label_id=label_id,
                record=record,
            )

        lifecycle_menu.addSeparator()
        cleanup_action = lifecycle_menu.addAction(
            'Очистити сирітські записи')
        cleanup_action.triggered.connect(
            lambda checked=False, target_layer=layer:
            self._cleanup_orphan_label_records(target_layer))

        menu.addMenu(lifecycle_menu)

    # ------------------------------------------------------------------
    # Контекстне меню канваса: «Скопіювати в...»
    # ------------------------------------------------------------------

    def _add_change_layer_submenu(self, menu):
        """Додає пункт «Скопіювати в...» з підменю до контекстного меню канваса."""
        change_layer_menu = QMenu('Скопіювати в...', menu)
        change_layer_menu.aboutToShow.connect(
            lambda: self._populate_change_layer_submenu(change_layer_menu))
        menu.addMenu(change_layer_menu)

    def _populate_change_layer_submenu(self, submenu):
        """Динамічно заповнює підменю списком сумісних цільових шарів.

        Викликається сигналом aboutToShow перед кожним відкриттям підменю.
        """
        submenu.clear()

        layer_features_pairs = self._find_selected_features()
        if layer_features_pairs is None:
            action = submenu.addAction('Немає виділених об\'єктів')
            action.setEnabled(False)
            return

        if len(layer_features_pairs) > 1:
            action = submenu.addAction(
                'Виділення у декількох шарах — операція заборонена')
            action.setEnabled(False)
            return

        source_layer, selected_features = layer_features_pairs[0]

        target_layers = self._find_compatible_target_layers(source_layer)

        if not target_layers:
            action = submenu.addAction('Немає сумісних шарів')
            action.setEnabled(False)
            return

        for target_layer in target_layers:
            action = submenu.addAction(target_layer.name())
            action.setData(target_layer.id())
            action.triggered.connect(
                lambda checked=False, tl=target_layer:
                self._execute_change_layer(tl))

    def _find_selected_features(self):
        """Збирає всі виділені об'єкти з усіх векторних шарів проєкту.

        Returns:
            list[(QgsVectorLayer, list[QgsFeature])] — пари шарів і їх
                виділених об'єктів;
            None — виділення відсутнє.
        """
        result = []
        for layer in QgsProject.instance().mapLayers().values():
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                continue
            selected = list(layer.selectedFeatures())
            if len(selected) > 0:
                result.append((layer, selected))
        if len(result) == 0:
            return None
        return result

    @staticmethod
    def _geometry_type_key(layer):
        """Формує ключ типу геометрії шару для порівняння сумісності.

        Returns:
            tuple(base_type, is_multi, has_z, has_m)
        """
        wkb = layer.wkbType()
        return (
            QgsWkbTypes.flatType(wkb),
            QgsWkbTypes.isMultiType(wkb),
            QgsWkbTypes.hasZ(wkb),
            QgsWkbTypes.hasM(wkb),
        )

    @staticmethod
    def _geometry_category(layer):
        """Повертає геометричну категорію шару (Point/LineString/Polygon).

        Дозволяє порівнювати шари за категорією, ігноруючи відмінності
        Single/Multi та наявності Z/M.
        """
        return QgsWkbTypes.flatType(layer.wkbType())

    def _find_compatible_target_layers(self, source_layer):
        """Знаходить векторні шари, сумісні з вихідним шаром для копіювання.

        Критерії:
        - векторний шар;
        - відрізняється від вихідного;
        - однакова геометрична категорія (Point/LineString/Polygon);
        - підтримує додавання об'єктів (AddFeatures).
        """
        source_category = self._geometry_category(source_layer)
        targets = []
        for layer in QgsProject.instance().mapLayers().values():
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                continue
            if layer.id() == source_layer.id():
                continue
            if self._geometry_category(layer) != source_category:
                continue
            caps = layer.dataProvider().capabilities()
            if not (caps & QgsVectorDataProvider.AddFeatures):
                continue
            targets.append(layer)
        return targets

    def _execute_change_layer(self, target_layer):
        """Виконує копіювання об'єктів з вихідного шару на цільовий.

        Перевіряє актуальність вихідного шару та виділення, копіює виключно
        геометрію (включаючи Z/M), трансформує CRS за потреби, додає об'єкти
        до цільового шару. Вихідні об'єкти не видаляються.
        """
        # 3.1. Повторна перевірка вихідного шару та виділення
        layer_features_pairs = self._find_selected_features()
        if layer_features_pairs is None:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                'Виділення відсутнє. Виберіть об\'єкти на полотні перед '
                'викликом команди.')
            return
        if len(layer_features_pairs) > 1:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                'Виділені об\'єкти знаходяться у декількох шарах. '
                'Копіювання можливе лише з одного вихідного шару.')
            return

        source_layer, selected_features = layer_features_pairs[0]

        # Переконатися, що вихідний шар ще існує та активний
        if not source_layer.isValid():
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Вихідний шар "{source_layer.name()}" більше не дійсний.')
            return

        # 3.1. Перевірити сумісність із вибраним цільовим шаром
        if not target_layer.isValid():
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Цільовий шар "{target_layer.name()}" більше не дійсний.')
            return

        source_category = self._geometry_category(source_layer)
        target_category = self._geometry_category(target_layer)
        if source_category != target_category:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Несумісні категорії геометрії між вихідним шаром '
                f'"{source_layer.name()}" і цільовим шаром '
                f'"{target_layer.name()}".')
            return

        caps = target_layer.dataProvider().capabilities()
        if not (caps & QgsVectorDataProvider.AddFeatures):
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Цільовий шар "{target_layer.name()}" не підтримує '
                f'додавання об\'єктів.')
            return

        if not selected_features:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Вихідний шар "{source_layer.name()}" не містить '
                f'виділених об\'єктів.')
            return

        # 3.2. Підготовка геометрій (незалежні копії, тільки геометрія,
        #      збереження Z/M, трансформація CRS за потреби)
        source_crs = source_layer.crs()
        target_crs = target_layer.crs()
        needs_transform = source_crs != target_crs

        transform = None
        if needs_transform:
            transform = QgsCoordinateTransform(
                source_crs, target_crs, QgsProject.instance()
            )

        new_features = []
        for source_feature in selected_features:
            geom = QgsGeometry(source_feature.geometry())
            if geom is None or geom.isNull():
                QMessageBox.warning(
                    self.iface.mainWindow(),
                    'Скопіювати в...',
                    f'Об\'єкт {source_feature.id()} у шарі '
                    f'"{source_layer.name()}" не має геометрії.')
                return

            if needs_transform and transform is not None:
                try:
                    geom.transform(transform)
                except Exception as transform_error:
                    QMessageBox.warning(
                        self.iface.mainWindow(),
                        'Скопіювати в...',
                        f'Помилка трансформації CRS для об\'єкта '
                        f'{source_feature.id()}:\n{transform_error}')
                    return

                # Переконатися, що трансформація не спричинила втрати Z/M
                source_has_z = QgsWkbTypes.hasZ(source_feature.geometry().wkbType())
                source_has_m = QgsWkbTypes.hasM(source_feature.geometry().wkbType())
                if source_has_z and not QgsWkbTypes.hasZ(geom.wkbType()):
                    QMessageBox.warning(
                        self.iface.mainWindow(),
                        'Скопіювати в...',
                        f'Трансформація CRS втрачає Z-координати для об\'єкта '
                        f'{source_feature.id()}. Операція скасована.')
                    return
                if source_has_m and not QgsWkbTypes.hasM(geom.wkbType()):
                    QMessageBox.warning(
                        self.iface.mainWindow(),
                        'Скопіювати в...',
                        f'Трансформація CRS втрачає M-координати для об\'єкта '
                        f'{source_feature.id()}. Операція скасована.')
                    return

            # Нормалізувати геометрію на тип цільового шару (Multi*ZM)
            geom, norm_error = normalize_geometry_to_multi_zm(
                geom, target_layer.wkbType())
            if norm_error is not None:
                QMessageBox.warning(
                    self.iface.mainWindow(),
                    'Скопіювати в...',
                    f'Не вдалося нормалізувати геометрію об\'єкта '
                    f'{source_feature.id()}:\n{norm_error}')
                return

            new_feature = QgsFeature()
            new_feature.setGeometry(geom)
            new_features.append(new_feature)

        if not new_features:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                'Немає об\'єктів з коректною геометрією для копіювання.')
            return

        # 3.3. Додавання до цільового шару (Undo/Redo blok на обох шарах)
        source_layer.beginEditCommand('Копіювання об\'єктів')
        target_layer.beginEditCommand('Копіювання об\'єктів')

        try:
            add_result = target_layer.dataProvider().addFeatures(new_features)
            if isinstance(add_result, bool):
                if not add_result:
                    target_layer.destroyEditCommand()
                    source_layer.destroyEditCommand()
                    QMessageBox.warning(
                        self.iface.mainWindow(),
                        'Скопіювати в...',
                        f'Не вдалося додати об\'єкти до цільового шару '
                        f'"{target_layer.name()}".')
                    return
                added_ids = None
            elif isinstance(add_result, (list, tuple)):
                if len(add_result) == 0:
                    added_ids = []
                elif isinstance(add_result[0], bool):
                    if not add_result[0]:
                        target_layer.destroyEditCommand()
                        source_layer.destroyEditCommand()
                        QMessageBox.warning(
                            self.iface.mainWindow(),
                            'Скопіювати в...',
                            f'Не вдалося додати об\'єкти до цільового шару '
                            f'"{target_layer.name()}".')
                        return
                    if len(add_result) > 1 and add_result[1] is not None:
                        added_ids = [f.id() for f in add_result[1]]
                    else:
                        added_ids = None
                else:
                    added_ids = [
                        int(f.id()) if hasattr(f, 'id') else int(f)
                        for f in add_result
                    ]
            else:
                added_ids = None

            added_count = (
                len(added_ids) if added_ids is not None
                else len(new_features))
            if added_count != len(new_features):
                target_layer.destroyEditCommand()
                source_layer.destroyEditCommand()
                QMessageBox.warning(
                    self.iface.mainWindow(),
                    'Скопіювати в...',
                    f'Не вдалося додати всі об\'єкти до цільового шару '
                    f'"{target_layer.name()}".\n'
                    f'Додано: {added_count} з {len(new_features)}.')
                return

            source_layer.endEditCommand()
            target_layer.endEditCommand()

            target_layer.triggerRepaint()

            QMessageBox.information(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Об\'єкти скопійовано в цільовий шар.\n'
                f'Вихідний шар: "{source_layer.name()}"\n'
                f'Цільовий шар: "{target_layer.name()}"\n'
                f'Скопійовано об\'єктів: {added_count}')

        except Exception as error:
            target_layer.destroyEditCommand()
            source_layer.destroyEditCommand()
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Скопіювати в...',
                f'Помилка при копіюванні об\'єктів:\n{error}')
            raise

    def _rendered_labels_for_feature(self, layer, feature):
        results = self._canvas.labelingResults(False)
        if results is None:
            raise LabelStorageError(
                'результати підписування ще не готові')

        labels = []
        for position in results.allLabels():
            if position.isUnplaced:
                continue
            if (position.layerID != layer.id()
                    or position.featureId != feature.id()):
                continue

            provider_id = str(position.providerID or '').strip()
            labels.append({
                'label_id': provider_id or 'simple',
                'text': position.labelText,
            })
        return labels

    def _add_label_record_actions(
            self, record_menu, target_layer,
            feature_id, label_id, record):

        point_action = record_menu.addAction(
            'Задати положення X/Y')
        point_action.triggered.connect(
            lambda checked=False:
            self._set_label_record_point(
                target_layer, feature_id, label_id))

        angle_action = record_menu.addAction(
            'Задати кут повороту')
        angle_action.triggered.connect(
            lambda checked=False:
            self._set_label_record_angle(
                target_layer, feature_id, label_id))

        size_action = record_menu.addAction(
            'Задати кегль у мм')
        size_action.triggered.connect(
            lambda checked=False:
            self._set_label_record_size(
                target_layer, feature_id, label_id))

        if record is None:
            return

        record_menu.addSeparator()
        clear_point_action = record_menu.addAction(
            'Очистити положення')
        clear_point_action.triggered.connect(
            lambda checked=False:
            self._update_label_record(
                target_layer, feature_id, label_id,
                point=None))

        clear_angle_action = record_menu.addAction(
            'Очистити кут')
        clear_angle_action.triggered.connect(
            lambda checked=False:
            self._update_label_record(
                target_layer, feature_id, label_id,
                rotation_deg=None))

        clear_size_action = record_menu.addAction(
            'Очистити кегль')
        clear_size_action.triggered.connect(
            lambda checked=False:
            self._update_label_record(
                target_layer, feature_id, label_id,
                font_size_mm=None))

        record_menu.addSeparator()
        delete_action = record_menu.addAction(
            'Скинути всі індивідуальні параметри')
        delete_action.triggered.connect(
            lambda checked=False:
            self._delete_label_record(
                target_layer, feature_id, label_id))

    def _set_label_record_point(
            self, layer, feature_id, label_id):
        try:
            x, accepted = QInputDialog.getDouble(
                self.iface.mainWindow(),
                'Положення підпису',
                'Координата X:',
                0.0,
                -999999999.0,
                999999999.0,
                6,
            )
            if not accepted:
                return
            y, accepted = QInputDialog.getDouble(
                self.iface.mainWindow(),
                'Положення підпису',
                'Координата Y:',
                0.0,
                -999999999.0,
                999999999.0,
                6,
            )
            if not accepted:
                return

            storage = LabelStorage(layer)
            self._apply_label_record_change(
                storage,
                feature_id,
                label_id,
                point=QgsPointXY(x, y),
            )
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Положення підпису',
                str(error),
            )

    def _set_label_record_angle(
            self, layer, feature_id, label_id):
        try:
            value, accepted = QInputDialog.getDouble(
                self.iface.mainWindow(),
                'Кут повороту',
                'Кут у градусах:',
                0.0,
                0.0,
                359.999,
                3,
            )
            if not accepted:
                return
            storage = LabelStorage(layer)
            self._apply_label_record_change(
                storage,
                feature_id,
                label_id,
                rotation_deg=value % 360.0,
            )
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Кут підпису',
                str(error),
            )

    def _set_label_record_size(
            self, layer, feature_id, label_id):
        try:
            value, accepted = QInputDialog.getDouble(
                self.iface.mainWindow(),
                'Кегль підпису',
                'Розмір у міліметрах:',
                3.0,
                0.1,
                100.0,
                2,
            )
            if not accepted:
                return
            storage = LabelStorage(layer)
            self._apply_label_record_change(
                storage,
                feature_id,
                label_id,
                font_size_mm=value,
            )
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Кегль підпису',
                str(error),
            )

    def _apply_label_record_change(
            self, storage, feature_id, label_id,
            point=Ellipsis, rotation_deg=Ellipsis,
            font_size_mm=Ellipsis):
        if storage.table_exists():
            record = storage.get_record(feature_id, label_id)
            if record is not None:
                record = storage.update_record(
                    feature_id,
                    label_id,
                    point=point,
                    rotation_deg=rotation_deg,
                    font_size_mm=font_size_mm,
                )
                self.label_override_manager.record_changed(
                    storage.main_layer, feature_id, label_id, record)
                self._refresh_label_layer(storage.main_layer)
                return record
        storage.ensure_table()
        record = storage.create_record(
            feature_id,
            label_id,
            point=None if point is Ellipsis else point,
            rotation_deg=(
                None if rotation_deg is Ellipsis else rotation_deg),
            font_size_mm=(
                None if font_size_mm is Ellipsis else font_size_mm),
        )
        self.label_override_manager.record_changed(
            storage.main_layer, feature_id, label_id, record)
        self._refresh_label_layer(storage.main_layer)
        return record

    def _update_label_record(
            self, layer, feature_id, label_id,
            point=Ellipsis, rotation_deg=Ellipsis,
            font_size_mm=Ellipsis):
        try:
            storage = LabelStorage(layer)
            if storage.get_record(feature_id, label_id) is None:
                raise LabelStorageError(
                    'Індивідуальний запис підпису не існує.')
            storage.update_record(
                feature_id,
                label_id,
                point=point,
                rotation_deg=rotation_deg,
                font_size_mm=font_size_mm,
            )
            record = storage.get_record(feature_id, label_id)
            self.label_override_manager.record_changed(
                storage.main_layer, feature_id, label_id, record)
            self._refresh_label_layer(storage.main_layer)
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Запис підпису',
                str(error),
            )

    def _delete_label_record(
            self, layer, feature_id, label_id):
        reply = QMessageBox.question(
            self.iface.mainWindow(),
            'Скинути індивідуальні параметри',
            f'Скинути індивідуальні параметри «{label_id}» для '
            f'feature_id={feature_id}?',
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            storage = LabelStorage(layer)
            storage.delete_record(feature_id, label_id)
            self.label_override_manager.record_deleted(
                layer, feature_id, label_id)
            self._refresh_label_layer(layer)
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Запис підпису',
                str(error),
            )

    def _cleanup_orphan_label_records(self, layer):
        try:
            storage = LabelStorage(layer)
            if not storage.table_exists():
                QMessageBox.information(
                    self.iface.mainWindow(),
                    'Записи підписів',
                    'Центральне сховище підписів ще не створено.',
                )
                return
            deleted = storage.cleanup_orphans()
            self.label_override_manager.refresh_layer(layer)
            self._refresh_label_layer(layer)
            QMessageBox.information(
                self.iface.mainWindow(),
                'Записи підписів',
                f'Видалено сирітських записів: {deleted}',
            )
        except LabelStorageError as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Записи підписів',
                str(error),
            )

    def _refresh_label_layer(self, layer):
        layer.triggerRepaint()
        if self._canvas is not None:
            self._canvas.refresh()

    # ------------------------------------------------------------------
    # Вікно редагування індивідуальних підписів
    # ------------------------------------------------------------------

    class _LabelEditDialog(QDialog):
        """Не-модальне вікно редагування одного індивідуального підпису."""

        def __init__(self, plugin, layer, feature_id, label_id, record):
            super().__init__(plugin.iface.mainWindow())
            self.plugin = plugin
            self.layer = layer
            self.feature_id = feature_id
            self.label_id = label_id
            self.setWindowTitle(f'Індивідуальний підпис: {label_id}')
            self.setModal(False)

            layout = QVBoxLayout(self)

            # Положення X
            layout.addWidget(QLabel('Положення X (м):'))
            self.spin_x = QDoubleSpinBox()
            self.spin_x.setRange(-999999.0, 999999.0)
            self.spin_x.setDecimals(3)
            self.spin_x.setValue(record['point'].x() if record['point'] else 0.0)
            layout.addWidget(self.spin_x)

            # Положення Y
            layout.addWidget(QLabel('Положення Y (м):'))
            self.spin_y = QDoubleSpinBox()
            self.spin_y.setRange(-999999.0, 999999.0)
            self.spin_y.setDecimals(3)
            self.spin_y.setValue(record['point'].y() if record['point'] else 0.0)
            layout.addWidget(self.spin_y)

            # Кут повороту
            layout.addWidget(QLabel('Кут повороту (град.):'))
            self.spin_angle = QDoubleSpinBox()
            self.spin_angle.setRange(0.0, 359.999)
            self.spin_angle.setDecimals(2)
            self.spin_angle.setValue(record['rotation_deg'] if record['rotation_deg'] is not None else 0.0)
            layout.addWidget(self.spin_angle)

            # Кегль
            layout.addWidget(QLabel('Кегль (мм):'))
            self.spin_size = QDoubleSpinBox()
            self.spin_size.setRange(0.1, 100.0)
            self.spin_size.setDecimals(2)
            self.spin_size.setValue(record['font_size_mm'] if record['font_size_mm'] is not None else 3.0)
            layout.addWidget(self.spin_size)

            # Кнопки
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok |
                QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(self._apply)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)

        def _apply(self):
            storage = LabelStorage(self.layer)
            try:
                storage.update_record(
                    self.feature_id,
                    self.label_id,
                    point=QgsPointXY(self.spin_x.value(), self.spin_y.value()),
                    rotation_deg=self.spin_angle.value(),
                    font_size_mm=self.spin_size.value(),
                )
                self.plugin.label_override_manager.record_changed(
                    self.layer, self.feature_id, self.label_id,
                    {
                        'point': QgsPointXY(self.spin_x.value(), self.spin_y.value()),
                        'rotation_deg': self.spin_angle.value(),
                        'font_size_mm': self.spin_size.value(),
                    },
                )
                self.plugin._refresh_label_layer(self.layer)
                self.accept()
            except LabelStorageError as error:
                QMessageBox.warning(
                    self.plugin.iface.mainWindow(),
                    'Індивідуальний підпис',
                    str(error),
                )

    def _on_selection_changed(self):
        """Обробник зміни вибору об'єктів на полотні."""
        layer_features_pairs = self._find_selected_features()
        if layer_features_pairs is None:
            self._hide_label_edit_windows()
            return

        # Збираємо поточні ключі вибраних об'єктів та їх підписів
        current_keys = set()
        for layer, features in layer_features_pairs:
            try:
                storage = LabelStorage(layer)
                if not storage.table_exists():
                    storage.ensure_table()
            except LabelStorageError:
                continue
            for feature in features:
                try:
                    feature_id = storage.feature_id_for_feature(feature)
                except LabelStorageError:
                    continue
                try:
                    labels = self._rendered_labels_for_feature(layer, feature)
                except LabelStorageError:
                    continue
                for label in labels:
                    label_id = label['label_id']
                    key = (layer.id(), feature_id, label_id)
                    current_keys.add(key)

                    # Якщо вікно ще не відкрите — створюємо/отримуємо запис та відкриваємо вікно
                    if key not in self._label_edit_windows:
                        record = storage.get_record(feature_id, label_id)
                        if record is None:
                            # Створюємо запис із значеннями за замовчуванням
                            try:
                                record = storage.create_record(
                                    feature_id,
                                    label_id,
                                    point=None,
                                    rotation_deg=None,
                                    font_size_mm=None,
                                )
                            except LabelStorageError:
                                continue
                        if record is None:
                            continue
                        try:
                            dialog = self._LabelEditDialog(
                                self, layer, feature_id, label_id, record)
                            dialog.show()
                            self._label_edit_windows[key] = dialog
                        except Exception:
                            continue

        # Закриваємо вікна для об'єктів, яких більше немає у виборі
        keys_to_close = [
            key for key in self._label_edit_windows
            if key not in current_keys
        ]
        for key in keys_to_close:
            self._close_label_edit_window(key)

    def _close_label_edit_window(self, key):
        dialog = self._label_edit_windows.pop(key, None)
        if dialog is not None:
            try:
                dialog.reject()
            except (RuntimeError, AttributeError):
                pass

    def _hide_label_edit_windows(self):
        for key in list(self._label_edit_windows.keys()):
            self._close_label_edit_window(key)


    # ------------------------------------------------------------------
    # Інтерактивне редагування підпису (сітка 3x3)
    # ------------------------------------------------------------------

    def start_label_edit(self, layer, feature_id, label_id, label_geometry):
        """Активує інструмент інтерактивного редагування підпису."""
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return False
        if self._label_edit_active:
            return False

        ok = self._label_edit_tool.set_label_context(
            layer, feature_id, label_id, label_geometry)
        if not ok:
            return False

        self._label_edit_active = True
        self._canvas.setMapTool(self._label_edit_tool)
        self._label_edit_tool.activate()
        return True

    def _initialize_individual_label(self, position):
        """Create the empty override record for a rendered label on double-click."""
        layer = QgsProject.instance().mapLayer(position.layerID)
        if (not isinstance(layer, QgsVectorLayer) or not layer.isValid()
                or not layer.labelsEnabled()
                or layer.name() == LabelStorage.TABLE_NAME):
            return False

        feature = layer.getFeature(position.featureId)
        if not feature.isValid():
            return False

        provider_id = str(position.providerID or '').strip()
        label_id = provider_id or 'simple'
        try:
            storage = LabelStorage(layer)
            storage.ensure_table()
            feature_pk = storage.feature_id_for_feature(feature)
            record = storage.get_record(feature_pk, label_id)
            if record is None:
                record = storage.create_record(
                    feature_pk,
                    label_id,
                    point=None,
                    rotation_deg=None,
                    font_size_mm=None,
                )
            self.label_override_manager.record_changed(
                layer, feature_pk, label_id, record)
            self._refresh_label_layer(layer)
            return True
        except (LabelStorageError, ValueError, TypeError) as error:
            QMessageBox.warning(
                self.iface.mainWindow(),
                'Індивідуальний підпис',
                str(error),
            )
            return False

    def stop_label_edit(self):
        """Деактивує інструмент інтерактивного редагування."""
        if not self._label_edit_active:
            return
        self._label_edit_active = False
        self._label_edit_tool.deactivate()
        if self._canvas is not None:
            self._canvas.unsetMapTool(self._label_edit_tool)

    # ------------------------------------------------------------------
    # Контекстне меню: інтерактивне редагування
    # ------------------------------------------------------------------

    def _add_label_record_actions(
            self, record_menu, target_layer,
            feature_id, label_id, record):

        point_action = record_menu.addAction(
            'Задати положення X/Y')
        point_action.triggered.connect(
            lambda checked=False:
            self._set_label_record_point(
                target_layer, feature_id, label_id))

        angle_action = record_menu.addAction(
            'Задати кут повороту')
        angle_action.triggered.connect(
            lambda checked=False:
            self._set_label_record_angle(
                target_layer, feature_id, label_id))

        size_action = record_menu.addAction(
            'Задати кегль у мм')
        size_action.triggered.connect(
            lambda checked=False:
            self._set_label_record_size(
                target_layer, feature_id, label_id))

        if record is None:
            return

        record_menu.addSeparator()
        clear_point_action = record_menu.addAction(
            'Очистити положення')
        clear_point_action.triggered.connect(
            lambda checked=False:
            self._update_label_record(
                target_layer, feature_id, label_id,
                point=None))

        clear_angle_action = record_menu.addAction(
            'Очистити кут')
        clear_angle_action.triggered.connect(
            lambda checked=False:
            self._update_label_record(
                target_layer, feature_id, label_id,
                rotation_deg=None))

        clear_size_action = record_menu.addAction(
            'Очистити кегль')
        clear_size_action.triggered.connect(
            lambda checked=False:
            self._update_label_record(
                target_layer, feature_id, label_id,
                font_size_mm=None))

        record_menu.addSeparator()
        delete_action = record_menu.addAction(
            'Скинути всі індивідуальні параметри')
        delete_action.triggered.connect(
            lambda checked=False:
            self._delete_label_record(
                target_layer, feature_id, label_id))

        record_menu.addSeparator()
        edit_action = record_menu.addAction(
            'Редагувати на карті (переміщення / оборот / кегль)')
        edit_action.triggered.connect(
            lambda checked=False:
            self._start_interactive_label_edit(
                target_layer, feature_id, label_id))

    def _start_interactive_label_edit(self, layer, feature_id, label_id):
        """Запускає інтерактивне редагування підпису на полотні."""
        label_pos = self._find_label_position(layer, feature_id, label_id)
        if label_pos is None:
            return
        self.start_label_edit(layer, feature_id, label_id, label_pos)

    def _find_label_position(self, layer, feature_id, label_id):
        """Знаходить QgsLabelPosition для заданого feature і label_id."""
        results = self._canvas.labelingResults(False)
        if results is None:
            return None
        for position in results.allLabels():
            if position.isUnplaced:
                continue
            if position.layerID != layer.id():
                continue
            if position.featureId != feature_id:
                continue
            provider_id = str(position.providerID or '').strip()
            pos_label_id = provider_id or 'simple'
            if pos_label_id == label_id:
                return position
        return None

    def _on_canvas_map_tool_set(self, new_tool, old_tool):
        """Деактивує інструмент редагування підписів при переключенні інструменту мапи."""
        if self._label_edit_active and new_tool is not self._label_edit_tool:
            self.stop_label_edit()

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
                if QgsWkbTypes.flatType(part.wkbType()) != QgsWkbTypes.LineString:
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
                if QgsWkbTypes.flatType(part.wkbType()) != QgsWkbTypes.Polygon:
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
