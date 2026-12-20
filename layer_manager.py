import json
import os
import re
import sqlite3
from pathlib import Path

from qgis.PyQt.QtCore import QTimer, QVariant
from qgis.PyQt.QtWidgets import QInputDialog, QMessageBox
from qgis.core import (
    Qgis,
    QgsCoordinateTransformContext,
    QgsField,
    QgsGeometry,
    QgsLineString,
    QgsMapLayer,
    QgsMessageLog,
    QgsMultiLineString,
    QgsMultiPoint,
    QgsMultiPolygon,
    QgsPoint,
    QgsPolygon,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)

from .settings import is_developer_mode
from .label_storage import LabelStorage, LabelStorageError


DEBUG = True


def _debug(message):
    if DEBUG:
        QgsMessageLog.logMessage(f'[topo_ua DEBUG] {message}', 'topo_ua',
                                 Qgis.MessageLevel.Info)


_QML_NAME_RE = re.compile(
    r'^(?P<scale>\d+)\.(?P<name>.+)\.qml$')
_LEGACY_QML_NAME_RE = re.compile(
    r'^g[^.]+\.(?P<scale>\d+)\.(?P<name>.+)\.qml$')
_VALID_SCALES = ('500', '1000', '2000', '5000')


# ------------------------------------------------------------------
# Нормалізація геометрії на Multi*ZM типи
# ------------------------------------------------------------------

def normalize_geometry_to_multi_zm(geometry, target_wkb_type):
    """
    Нормалізує геометрію на Multi*ZM тип за цільовою категорією.

    Args:
        geometry: QgsGeometry - вхідна геометрія.
        target_wkb_type: int - цільовий WKB тип (MultiPointZM,
            MultiLineStringZM, MultiPolygonZM).

    Returns:
        tuple: (QgsGeometry | None, str | None) — нормалізована геометрія
            або None з повідомленням про помилку.
    """
    if geometry is None or geometry.isNull():
        return None, "Геометрія є порожньою або некоректною."

    source_wkb = geometry.wkbType()
    source_base = QgsWkbTypes.flatType(source_wkb)
    target_base = QgsWkbTypes.flatType(target_wkb_type)

    category_map = {
        QgsWkbTypes.Point: 'point',
        QgsWkbTypes.MultiPoint: 'point',
        QgsWkbTypes.LineString: 'line',
        QgsWkbTypes.MultiLineString: 'line',
        QgsWkbTypes.Polygon: 'polygon',
        QgsWkbTypes.MultiPolygon: 'polygon',
    }

    source_category = category_map.get(source_base)
    target_category = category_map.get(target_base)

    if source_category is None:
        return None, (
            f"Невідомий тип геометрії джерела: "
            f"{QgsWkbTypes.displayString(source_wkb)}"
        )
    if target_category is None:
        return None, (
            f"Невідомий цільовий тип геометрії: "
            f"{QgsWkbTypes.displayString(target_wkb_type)}"
        )
    if source_category != target_category:
        return None, (
            f"Несумісні категорії геометрії: джерело '{source_category}', "
            f"ціль '{target_category}'."
        )

    # Перетворення на багаточастину тип (зберігає існуючі Z/M)
    geom = QgsGeometry(geometry)
    if not QgsWkbTypes.isMultiType(geom.wkbType()):
        if not geom.convertToMultiType():
            return None, (
                "Не вдалося перетворити геометрію на багаточастину форму."
            )
        if geom.isNull():
            return None, (
                "Не вдалося перетворити геометрію на багаточастину форму."
            )

    # Крок 1: Додати Z/M якщо цільовий тип вимагає, а джерело не має
    target_has_z = QgsWkbTypes.hasZ(target_wkb_type)
    target_has_m = QgsWkbTypes.hasM(target_wkb_type)

    if target_has_z and not QgsWkbTypes.hasZ(geom.wkbType()):
        abstract = geom.constGet().clone()
        abstract.addZValue(0.0)
        geom = QgsGeometry(abstract)
        if geom is None or geom.isNull():
            return None, "Не вдалося додати Z-координати до геометрії."

    if target_has_m and not QgsWkbTypes.hasM(geom.wkbType()):
        abstract = geom.constGet().clone()
        abstract.addMValue(0.0)
        geom = QgsGeometry(abstract)
        if geom is None or geom.isNull():
            return None, "Не вдалося додати M-координати до геометрії."

    # Крок 2: Перетворити на багаточастину тип (зберігає Z/M)
    if not QgsWkbTypes.isMultiType(geom.wkbType()):
        if not geom.convertToMultiType():
            return None, (
                "Не вдалося перетворити геометрію на багаточастину форму."
            )
        if geom.isNull():
            return None, (
                "Не вдалося перетворити геометрію на багаточастину форму."
            )

    return geom, None


def geometry_string_to_multi_zm_wkb(geometry_str):
    """
    Перетворює рядок типу геометрії (наприклад, 'Point', 'LineString',
    'Polygon', 'MultiPoint', 'MultiLineString', 'MultiPolygon') на
    відповідний Multi*ZM WKB тип.

    Args:
        geometry_str: str - рядок типу геометрії (z QgsWkbTypes.displayString()).

    Returns:
        int - WKB тип (MultiPointZM, MultiLineStringZM, MultiPolygonZM),
              або None якщо рядок не розпізнаваний.
    """
    mapping = {
        'Point': QgsWkbTypes.MultiPointZM,
        'MultiPoint': QgsWkbTypes.MultiPointZM,
        'MultiPointZM': QgsWkbTypes.MultiPointZM,
        'PointZ': QgsWkbTypes.MultiPointZM,
        'PointM': QgsWkbTypes.MultiPointZM,
        'PointZM': QgsWkbTypes.MultiPointZM,
        'LineString': QgsWkbTypes.MultiLineStringZM,
        'MultiLineString': QgsWkbTypes.MultiLineStringZM,
        'MultiLineStringZM': QgsWkbTypes.MultiLineStringZM,
        'LineStringZ': QgsWkbTypes.MultiLineStringZM,
        'LineStringM': QgsWkbTypes.MultiLineStringZM,
        'LineStringZM': QgsWkbTypes.MultiLineStringZM,
        'Polygon': QgsWkbTypes.MultiPolygonZM,
        'MultiPolygon': QgsWkbTypes.MultiPolygonZM,
        'MultiPolygonZM': QgsWkbTypes.MultiPolygonZM,
        'PolygonZ': QgsWkbTypes.MultiPolygonZM,
        'PolygonM': QgsWkbTypes.MultiPolygonZM,
        'PolygonZM': QgsWkbTypes.MultiPolygonZM,
    }
    return mapping.get(geometry_str)


class TopoUaLayerManager:
    GENERATED_LAYER_MIN_SCALE = 5000

    def __init__(self, iface, resource_root):
        self.iface = iface
        self.resource_root = Path(resource_root)
        self._is_active = True
        self._syncing_layers = set()
        self._connected_layers = set()
        self._pending_sync_layers = set()

        self._sync_timer = QTimer()
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(250)
        self._sync_timer.timeout.connect(self._process_pending_sync)

        if self.iface and hasattr(self.iface, 'layerTreeView'):
            tree_view = self.iface.layerTreeView()
            if tree_view and tree_view.layerTreeModel():
                tree_view.layerTreeModel().setFilterSettings(None)

        project = QgsProject.instance()
        project.projectSaved.connect(self._sync_project_layers)
        project.projectSaved.connect(self._embed_all_svg_markers)
        project.readProject.connect(self._embed_all_svg_markers)
        project.readProject.connect(self._connect_project_layers)
        project.layerWasAdded.connect(self._layer_was_added)
        project.layersWillBeRemoved.connect(self._on_layers_removed)
        project.cleared.connect(self._on_project_cleared)

        for layer in project.mapLayers().values():
            if (layer.customProperty('topo_ua/normative_id')
                    or self._layer_gpkg_path(layer, project) is not None):
                self._connect_layer(layer)

    def unload(self):
        """Disconnect all project signals and layer listeners on plugin unload."""
        self._is_active = False
        if hasattr(self, '_sync_timer'):
            self._sync_timer.stop()

        project = QgsProject.instance()
        try:
            project.projectSaved.disconnect(self._sync_project_layers)
        except (TypeError, RuntimeError):
            pass
        try:
            project.projectSaved.disconnect(self._embed_all_svg_markers)
        except (TypeError, RuntimeError):
            pass
        try:
            project.readProject.disconnect(self._embed_all_svg_markers)
        except (TypeError, RuntimeError):
            pass
        try:
            project.readProject.disconnect(self._connect_project_layers)
        except (TypeError, RuntimeError):
            pass
        try:
            project.layerWasAdded.disconnect(self._layer_was_added)
        except (TypeError, RuntimeError):
            pass
        try:
            project.layersWillBeRemoved.disconnect(self._on_layers_removed)
        except (TypeError, RuntimeError):
            pass
        try:
            project.cleared.disconnect(self._on_project_cleared)
        except (TypeError, RuntimeError):
            pass

        self._connected_layers.clear()
        self._syncing_layers.clear()
        self._pending_sync_layers.clear()

    @staticmethod
    def _layer_gpkg_path(layer, project):
        gpkg_value = layer.customProperty('topo_ua/gpkg_path')
        if gpkg_value:
            gpkg_path = Path(str(gpkg_value))
            if gpkg_path.is_file():
                return gpkg_path

        if not project.fileName():
            return None
        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        if not gpkg_path.is_file():
            return None

        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return None
        provider = layer.dataProvider()
        if provider is None:
            return None
        source = str(provider.dataSourceUri())
        source += '\n' + str(layer.source())
        if str(gpkg_path).casefold() in source.casefold():
            return gpkg_path
        return None

    @classmethod
    def _checkpoint_gpkg(cls, gpkg_path):
        if gpkg_path is None or not gpkg_path.is_file():
            return
        try:
            with cls._connect_sqlite(gpkg_path) as connection:
                result = connection.execute(
                    'PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if result is not None and result[0] != 0:
                    QgsMessageLog.logMessage(
                        f'GeoPackage WAL не повністю синхронізовано з '
                        f'{gpkg_path.name}: busy={result[0]}, '
                        f'log={result[1]}, checkpointed={result[2]}',
                        'topo_ua', Qgis.MessageLevel.Warning)
        except sqlite3.Error as error:
            QgsMessageLog.logMessage(
                f'Не вдалося перенести WAL у GeoPackage {gpkg_path.name}: '
                f'{error}',
                'topo_ua', Qgis.MessageLevel.Warning)

    def create_for_group(
            self, section_number, page_number, group_id, geometry=None,
            layer_name=None, template_key=None):
        _debug(f'create_for_group: section={section_number} page={page_number} group={group_id}')
        project = QgsProject.instance()
        if not project.fileName():
            self._error('Збережіть проєкт QGIS перед створенням шару.')
            return None
        project_path = Path(project.fileName())

        scale = self._working_scale(project)
        if scale is None:
            return None

        page_directory = str(page_number)
        page_code = page_directory.rsplit('.', 1)[-1]
        normative_id = (
            f'{section_number:02d}.{int(page_code):02d}.{group_id}')
        _debug(f'create_for_group: normative_id={normative_id} scale={scale}')
        template_key = (template_key or layer_name or '').strip()
        qml_path = self._find_qml(page_directory, template_key, scale)
        spec_path = qml_path.with_suffix('.json') if qml_path else None
        if qml_path is None or not spec_path.is_file():
            if not is_developer_mode():
                self._error(
                    f'Для нормативного знака {normative_id} відсутній еталонний '
                    'шаблон QML/JSON у бібліотеці плагіна.\n\n'
                    'Якщо ви формуєте бібліотеку умовних знаків, увімкніть '
                    '«Режим розробника бібліотеки» на вкладці «Налаштування».')
                return None
            template = self._create_template_from_layer(
                project, page_directory, group_id, scale, normative_id,
                geometry=geometry, new_name=layer_name,
                template_key=template_key)
            if template is None:
                return None
            qml_path, spec_path = template

        specification = self._read_spec(spec_path)
        if specification is None:
            return None
        if layer_name and layer_name.strip():
            specification = dict(specification)
            specification['name'] = layer_name.strip()

        gpkg_path = project_path.with_suffix('.gpkg')
        _debug(f'create_for_group: gpkg_path={gpkg_path} exists={gpkg_path.is_file()}')
        existing = self._find_existing(gpkg_path, normative_id, project)
        if existing is not None:
            _debug(f'create_for_group: existing layer found id={existing.id()}')
            existing.setCustomProperty('topo_ua/normative_id', normative_id)
            existing.setCustomProperty('topo_ua/scale_variant', scale)
            existing.setCustomProperty('topo_ua/resource_qml', str(qml_path))
            existing.setCustomProperty('topo_ua/gpkg_path', str(gpkg_path))
            self._set_generated_layer_visibility(existing)
            try:
                storage = LabelStorage(existing)
                storage.ensure_table()
            except LabelStorageError as error:
                self._error(f'Не вдалося ініціалізувати таблицю індивідуальних підписів: {error}')
            if existing.id() not in project.mapLayers():
                project.addMapLayer(existing)
            self._connect_layer(existing)
            return existing

        layer = self._create_memory_layer(
            specification, project.crs(), normative_id)
        if layer is None:
            return None
        if not self._load_style(layer, qml_path):
            self._error(f'Не вдалося застосувати стиль {qml_path.name}.')
            return None
        # Відновити правильну назву шару (loadNamedStyle може оновити ім'я з QML)
        layer.setName(specification['name'])

        error = self._write_layer(layer, gpkg_path, specification['name'])
        if error:
            self._error(f'Не вдалося зберегти шар у GeoPackage: {error}')
            return None

        stored_layer = QgsVectorLayer(
            f'{gpkg_path}|layername={specification["name"]}',
            specification['name'], 'ogr')
        if not stored_layer.isValid():
            self._error('Створений шар GeoPackage недоступний для QGIS.')
            return None
        if not self._load_style(stored_layer, qml_path):
            self._error(f'Не вдалося відновити стиль {qml_path.name}.')
            return None
        # Відновити правильну назву шару після завантаження стилю з QML
        stored_layer.setName(specification['name'])
        self._set_generated_layer_visibility(stored_layer)
        self._embed_svg_markers(stored_layer)
        stored_layer.setCustomProperty('topo_ua/normative_id', normative_id)
        stored_layer.setCustomProperty('topo_ua/scale_variant', scale)
        stored_layer.setCustomProperty(
            'topo_ua/resource_qml', str(qml_path))
        stored_layer.setCustomProperty(
            'topo_ua/gpkg_path', str(gpkg_path))
        try:
            self._save_metadata(
                gpkg_path, project, stored_layer, normative_id, scale,
                qml_path, specification)
        except sqlite3.Error as error:
            self._error(f'Не вдалося записати метадані GeoPackage: {error}')
            return None
        try:
            storage = LabelStorage(stored_layer)
            storage.ensure_table()
        except LabelStorageError as error:
            self._error(f'Не вдалося ініціалізувати таблицю індивідуальних підписів: {error}')
        project.addMapLayer(stored_layer)
        self._connect_layer(stored_layer)
        if not self._sync_layer(stored_layer, report_errors=True):
            project.removeMapLayer(stored_layer.id())
            return None
        return stored_layer

    @classmethod
    def _set_generated_layer_visibility(cls, layer):
        """Show plugin-generated layers at 1:5000 and more detailed scales."""
        layer.setScaleBasedVisibility(True)
        layer.setMinimumScale(cls.GENERATED_LAYER_MIN_SCALE)
        layer.setMaximumScale(0)

    def _create_template_from_layer(
            self, project, page_number, group_id, scale, normative_id,
            source_layer=None, new_name=None, geometry=None,
            template_key=None):
        if source_layer is None:
            if geometry is None:
                self._error(
                    f'Для {normative_id} не вдалося визначити геометрію шару. '
                    f'Перевірте налаштування проєкту.')
                return None
            # Створити порожній шар обраної геометрії (без додаткового діалогу)
            geom_type_str = QgsWkbTypes.displayString(
                geometry_string_to_multi_zm_wkb(
                    QgsWkbTypes.displayString(geometry)))
            source_layer = QgsVectorLayer(
                f'{geom_type_str}?crs={project.crs().authid()}',
                'Новий шаблон', 'memory')
            if not source_layer.isValid():
                self._error(
                    f'Для {normative_id} відсутній шаблон QML/JSON і не вдалося '
                    f'створити порожній шар геометрії '
                    f'{geom_type_str}.')
                return None
        if new_name is None:
            new_name, accepted = QInputDialog.getText(
                None, 'Назва нового шару', 'Введіть назву нового шару:',
                text=source_layer.name())
            new_name = new_name.strip()
            if not accepted or not new_name:
                return None

        template_key = (template_key or new_name).strip()
        if (not template_key or Path(template_key).name != template_key
                or '/' in template_key or '\\' in template_key):
            self._error('Назва шаблону містить неприпустимі символи.')
            return None
        directory = self.resource_root / 'QML' / page_number
        scale_variant = scale if scale else '500'
        qml_path = directory / (
            f'{scale_variant}.{template_key}.qml')
        spec_path = qml_path.with_suffix('.json')
        qml_existed = qml_path.exists()
        spec_existed = spec_path.exists()
        try:
            self._copy_template_style(source_layer, qml_path)
            self._save_template_specification(
                source_layer, spec_path, name=new_name)
        except (OSError, TypeError, ValueError) as error:
            paths_to_remove = []
            if not qml_existed:
                paths_to_remove.append(qml_path)
            if not spec_existed:
                paths_to_remove.append(spec_path)
            for path in paths_to_remove:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            self._error(
                f'Не вдалося створити шаблон для {normative_id}:\n{error}')
            return None
        return qml_path, spec_path

    @classmethod
    def _copy_template_style(cls, source_layer, target_path):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = target_path.with_name(target_path.name + '.tmp.qml')
        try:
            message, saved = cls._save_library_style(
                source_layer, temporary_path)
            if not saved:
                raise OSError(
                    message or f'Не вдалося записати {target_path.name}.')
            os.replace(temporary_path, target_path)
        except (OSError, TypeError, ValueError):
            try:
                temporary_path.unlink()
            except OSError:
                pass
            raise

    def _find_qml(self, page_number, template_key, scale):
        _debug(f'_find_qml: page={page_number} key={template_key} scale={scale}')
        directory = self.resource_root / 'QML' / page_number
        if not directory.is_dir():
            _debug(f'_find_qml: directory not found, creating: {directory}')
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                _debug(f'_find_qml: cannot create directory: {error}')
                return None
        if scale is None:
            _debug('_find_qml: scale is None, cannot determine template path')
            return None
        if (not template_key or Path(template_key).name != template_key
                or '/' in template_key or '\\' in template_key):
            _debug('_find_qml: invalid or empty template key')
            return None
        qml_path = directory / f'{scale}.{template_key}.qml'
        match = _QML_NAME_RE.match(qml_path.name)
        if match and match.group('scale') == str(scale) and qml_path.is_file():
            _debug(f'_find_qml: found template: {qml_path}')
            return qml_path
        _debug(f'_find_qml: no template found: {qml_path}')
        return None

    @staticmethod
    def _read_spec(path):
        if not path.is_file():
            QMessageBox.warning(
                None, 'topo_ua',
                f'Не знайдено специфікацію структури шару:\n{path.name}')
            return None
        try:
            with path.open(encoding='utf-8') as file:
                specification = json.load(file)
        except (OSError, ValueError) as error:
            QMessageBox.critical(
                None, 'topo_ua',
                f'Не вдалося прочитати специфікацію {path.name}:\n{error}')
            return None
        if not isinstance(specification, dict):
            QMessageBox.critical(
                None, 'topo_ua', f'Некоректна специфікація {path.name}.')
            return None
        required = ('name', 'geometry', 'fields')
        if any(key not in specification for key in required):
            QMessageBox.critical(
                None, 'topo_ua',
                f'У специфікації {path.name} відсутні обов’язкові поля.')
            return None
        return specification

    @staticmethod
    def _create_memory_layer(specification, crs, normative_id):
        geometry_str = specification['geometry']
        target_wkb = geometry_string_to_multi_zm_wkb(geometry_str)
        if target_wkb is None:
            QMessageBox.critical(
                None, 'topo_ua',
                f'Не вдалося визначити тип геометрії для normalizáції: '
                f'{geometry_str}.')
            return None
        geometry = QgsWkbTypes.displayString(target_wkb)
        layer = QgsVectorLayer(f'{geometry}?crs={crs.authid()}',
                               specification['name'], 'memory')
        if not layer.isValid():
            QMessageBox.critical(
                None, 'topo_ua',
                f'Непідтримуваний тип геометрії: {geometry}.')
            return None
        provider = layer.dataProvider()
        fields = []
        for field in specification['fields']:
            if field.get('name', '').lower() == 'fid':
                continue
            field_type = field.get('type', 'string').lower()
            qvariant_type = {
                'boolean': QVariant.Bool,
                'string': QVariant.String,
                'integer': QVariant.Int,
                'double': QVariant.Double,
                'date': QVariant.Date,
                'datetime': QVariant.DateTime,
            }.get(field_type)
            if qvariant_type is None or not field.get('name'):
                QMessageBox.critical(
                    None, 'topo_ua',
                    f'Некоректне поле у специфікації {normative_id}.')
                return None
            fields.append(QgsField(
                field['name'],
                qvariant_type,
                '',
                int(field.get('length', 0) or 0),
                int(field.get('precision', 0) or 0)))
        if fields and not provider.addAttributes(fields):
            QMessageBox.critical(
                None, 'topo_ua',
                f'Не вдалося створити атрибути для {normative_id}.')
            return None
        layer.updateFields()
        return layer

    @staticmethod
    def _connect_sqlite(gpkg_path):
        _debug(f'_connect_sqlite: gpkg_path={gpkg_path} exists={gpkg_path.is_file()}')
        connection = sqlite3.connect(str(gpkg_path), timeout=20.0)
        return connection

    @classmethod
    def _table_exists(cls, gpkg_path, table_name):
        _debug(f'_table_exists: gpkg_path={gpkg_path} exists={gpkg_path.is_file()} table={table_name}')
        if not gpkg_path.is_file():
            return False
        try:
            with cls._connect_sqlite(gpkg_path) as connection:
                row = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                    (table_name,)).fetchone()
                return row is not None
        except sqlite3.Error:
            return False

    @classmethod
    def _write_layer(cls, layer, gpkg_path, layer_name):
        _debug(
            f'_write_layer: gpkg_path={gpkg_path} '
            f'exists={gpkg_path.is_file()} '
            f'size={gpkg_path.stat().st_size if gpkg_path.exists() else "N/A"} '
            f'layer_name={layer_name}')
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = 'GPKG'
        options.layerName = layer_name
        if not gpkg_path.exists():
            options.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteFile
        else:
            if cls._table_exists(gpkg_path, layer_name):
                reply = QMessageBox.question(
                    None, 'Увага: таблиця вже існує',
                    f'У файлі GeoPackage вже існує шар «{layer_name}».\n'
                    'Бажаєте перезаписати його (наявні геодезичні дані буде замінено)?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if reply != QMessageBox.StandardButton.Yes:
                    return 'Користувач скасував перезапис існуючого шару.'
            options.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
        result = QgsVectorFileWriter.writeAsVectorFormatV3(
            layer, str(gpkg_path), QgsCoordinateTransformContext(), options)
        _debug(f'_write_layer: result_code={result[0]} error={result[1]}')
        return result[1] if result[0] != QgsVectorFileWriter.NoError else None

    @staticmethod
    def _load_style(layer, qml_path):
        result = layer.loadNamedStyle(str(qml_path))
        return result[1] if isinstance(result, tuple) else bool(result)

    @staticmethod
    def _embed_svg_markers(layer):
        """Вбудувати зовнішні SVG маркери у проєкт QGIS для переносимості."""
        try:
            from qgis.core import QgsSvgMarkerSymbolLayer
        except ImportError:
            return

        try:
            svg_registry = QgsProject.instance().svgRegistry()
        except AttributeError:
            svg_registry = None

        renderer = layer.renderer()
        if renderer is None:
            return

        symbol = renderer.symbol()
        if symbol is None:
            return

        plugin_root = Path(__file__).resolve().parent
        svg_dir = plugin_root / 'SVG'

        for sym_layer in symbol.symbolLayers():
            if not isinstance(sym_layer, QgsSvgMarkerSymbolLayer):
                continue

            try:
                svg_path = sym_layer.svgFile()
            except AttributeError:
                _debug('_embed_svg_markers: QgsSvgMarkerSymbolLayer has no svgFile() method, skipping symbol layer')
                continue

            if not svg_path or svg_path.startswith(('embedded://', 'data:')):
                continue

            path = Path(svg_path)
            if not path.is_file():
                candidates = [
                    svg_dir / Path(svg_path).name,
                    plugin_root / svg_path,
                    Path.cwd() / svg_path,
                ]
                for candidate in candidates:
                    if candidate.is_file():
                        path = candidate
                        break
                else:
                    continue

            if not path.is_file():
                continue

            svg_name = path.stem
            try:
                svg_content = path.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                continue

            if svg_registry is not None:
                try:
                    from qgis.PyQt.QtXml import QDomDocument
                    doc = QDomDocument()
                    if doc.setContent(svg_content):
                        svg_registry.addSvgDocument(svg_name, doc)
                except Exception as error:
                    _debug(f'_embed_svg_markers: не вдалося додати SVG {svg_name} '
                           f'до реєстру: {error}')
            else:
                QgsProject.instance().setCustomProperty(
                    f'topo_ua/embedded_svg/{svg_name}', svg_content)

            try:
                sym_layer.setSvgFile(f'embedded://{svg_name}')
            except Exception as error:
                _debug(f'_embed_svg_markers: не вдалося встановити SVG файл '
                       f'dля {svg_name}: {error}')

    def _embed_all_svg_markers(self):
        """Вбудувати всі SVG-маркери з усіх шарів проєкту для переносимості
        на інші комп'ютери без встановленого topo_ua."""
        if not self._is_active:
            return
        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if isinstance(layer, QgsVectorLayer) and layer.isValid():
                try:
                    TopoUaLayerManager._embed_svg_markers(layer)
                except Exception as error:
                    _debug(f'_embed_all_svg_markers: не вдалося вбудувати '
                           f'SVG маркери для шару {layer.id()}: {error}')

    def _connect_layer(self, layer):
        if not self._is_active or layer is None:
            return
        self._canonicalize_resource_qml(layer)
        layer_id = layer.id()
        if layer_id in self._connected_layers:
            return
        self._connected_layers.add(layer_id)

        # Connect using layer_id string to avoid retaining dead C++ pointer
        layer.styleChanged.connect(
            lambda lid=layer_id: self._on_layer_changed(lid))
        layer.afterCommitChanges.connect(
            lambda lid=layer_id: self._on_after_commit(lid))
        layer.editingStopped.connect(
            lambda lid=layer_id: self._on_after_commit(lid))
        provider = layer.dataProvider()
        if provider is not None:
            provider.dataChanged.connect(
                lambda lid=layer_id: self._on_after_commit(lid))
        for signal_name in (
                'updatedFields',
                'attributeAdded',
                'attributeDeleted',
                'committedGeometriesChanges',
                'committedAttributeValuesChanges',
                'committedFeaturesAdded',
                'committedFeaturesRemoved'):
            signal = getattr(layer, signal_name, None)
            if signal is not None:
                signal.connect(
                    lambda *args, lid=layer_id: self._on_after_commit(lid))

    def _canonicalize_resource_qml(self, layer):
        """Point project layers at the group-free template path when present."""
        value = layer.customProperty('topo_ua/resource_qml')
        if not value:
            return
        old_path = Path(str(value))
        match = _LEGACY_QML_NAME_RE.match(old_path.name)
        if not match:
            return
        try:
            old_path.relative_to(self.resource_root / 'QML')
        except ValueError:
            return
        new_path = old_path.with_name(
            f"{match.group('scale')}.{match.group('name')}.qml")
        if new_path.is_file():
            layer.setCustomProperty('topo_ua/resource_qml', str(new_path))

    def _on_layer_changed(self, layer_id):
        if not self._is_active:
            return
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if layer is None or not layer.isValid():
            self._connected_layers.discard(layer_id)
            self._pending_sync_layers.discard(layer_id)
            return
        self._queue_layer_sync(layer_id)

    def _on_after_commit(self, layer_id):
        if not self._is_active:
            return
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if layer is None or not layer.isValid():
            self._connected_layers.discard(layer_id)
            self._pending_sync_layers.discard(layer_id)
            return
        QTimer.singleShot(
            0, lambda lid=layer_id: self._sync_committed_layer(lid))

    def _sync_committed_layer(self, layer_id):
        if not self._is_active:
            return
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if layer is not None and layer.isValid():
            gpkg_path = self._layer_gpkg_path(layer, project)
            self._checkpoint_gpkg(gpkg_path)
            self._sync_layer(layer, report_errors=True)

    def _queue_layer_sync(self, layer_id):
        self._pending_sync_layers.add(layer_id)
        if hasattr(self, '_sync_timer'):
            self._sync_timer.start(250)

    def _process_pending_sync(self):
        if not self._is_active:
            return
        project = QgsProject.instance()
        pending_ids = list(self._pending_sync_layers)
        self._pending_sync_layers.clear()
        for layer_id in pending_ids:
            layer = project.mapLayer(layer_id)
            if layer is not None and layer.isValid():
                self._sync_layer(layer, report_errors=False)
            else:
                self._connected_layers.discard(layer_id)

    def _on_layers_removed(self, layer_ids):
        for layer_id in layer_ids:
            self._connected_layers.discard(layer_id)
            self._syncing_layers.discard(layer_id)
            self._pending_sync_layers.discard(layer_id)

    def _on_project_cleared(self):
        if hasattr(self, '_sync_timer'):
            self._sync_timer.stop()
        self._connected_layers.clear()
        self._syncing_layers.clear()
        self._pending_sync_layers.clear()

    def _layer_was_added(self, layer):
        if not self._is_active or layer is None:
            return
        layer_id = layer.id()
        QTimer.singleShot(
            0, lambda lid=layer_id: self._connect_managed_layer_by_id(lid))

    def _connect_managed_layer_by_id(self, layer_id):
        if not self._is_active:
            return
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if layer is not None and layer.isValid():
            if (layer.customProperty('topo_ua/normative_id')
                    or self._layer_gpkg_path(layer, project) is not None):
                self._connect_layer(layer)

    def _connect_project_layers(self):
        if not self._is_active:
            return
        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer)
                    and layer.isValid()
                    and self._layer_gpkg_path(layer, project) is not None):
                self._connect_layer(layer)

    def _sync_project_layers(self):
        if not self._is_active:
            return
        if hasattr(self, '_sync_timer') and self._sync_timer.isActive():
            self._sync_timer.stop()
            self._process_pending_sync()

        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer)
                    and layer.isValid()
                    and self._layer_gpkg_path(layer, project) is not None):
                self._connect_layer(layer)
                self._sync_layer(layer, report_errors=True)
        if project.fileName():
            gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
            self._checkpoint_gpkg(gpkg_path)

    def _sync_layer(self, layer, report_errors=False):
        if layer is None or layer.id() in self._syncing_layers:
            return True
        project = QgsProject.instance()
        normative_id = layer.customProperty('topo_ua/normative_id')
        gpkg_path = self._layer_gpkg_path(layer, project)
        qml_value = layer.customProperty('topo_ua/resource_qml')
        if gpkg_path is None:
            return True
        qml_path = Path(str(qml_value)) if qml_value else None
        self._syncing_layers.add(layer.id())
        try:
            if (normative_id and is_developer_mode()
                    and qml_path is not None):
                message, saved = self._save_library_style(layer, qml_path)
                if not saved:
                    raise OSError(
                        message or f'Не вдалося записати {qml_path.name}.')
                self._save_template_specification(
                    layer, qml_path.with_suffix('.json'))
            try:
                self._save_layer_style(layer)
            except sqlite3.Error as error:
                QgsMessageLog.logMessage(
                    f'Не вдалося зберегти стиль шару «{layer.name()}» '
                    f'у GeoPackage: {error}',
                    'topo_ua', Qgis.MessageLevel.Warning)
            if normative_id:
                self._upsert_resource(layer, gpkg_path, qml_path)
                self._upsert_metadata(
                    layer, gpkg_path, normative_id, qml_path)
            return True
        except (OSError, TypeError, ValueError, sqlite3.Error) as error:
            QgsMessageLog.logMessage(
                f'Не вдалося синхронізувати шар «{layer.name()}» з GeoPackage:\n{error}',
                'topo_ua',
                Qgis.MessageLevel.Warning)
            if report_errors:
                self._error(
                    f'Не вдалося синхронізувати шар «{layer.name()}» '
                    f'з GeoPackage:\n{error}')
            return False
        finally:
            self._syncing_layers.discard(layer.id())

    def save_layer_as_library_template(self, layer):
        """Explicitly save the layer's current style and schema as the reference library template."""
        if layer is None or not layer.isValid():
            self._error('Виберіть дійсний векторний шар.')
            return False
        normative_id = layer.customProperty('topo_ua/normative_id')
        qml_value = layer.customProperty('topo_ua/resource_qml')
        if not normative_id or not qml_value:
            self._error(
                f'Шар «{layer.name()}» не має прив’язки до нормативного знака topo_ua.')
            return False
        qml_path = Path(str(qml_value))
        try:
            message, saved = self._save_library_style(layer, qml_path)
            if not saved:
                raise OSError(
                    message or f'Не вдалося записати {qml_path.name}.')
            self._save_template_specification(
                layer, qml_path.with_suffix('.json'))
            QMessageBox.information(
                None, 'topo_ua',
                f'Еталонний стиль та специфікацію для {normative_id} успішно '
                f'збережено у бібліотеку плагіна:\n{qml_path.name}')
            return True
        except (OSError, TypeError, ValueError) as error:
            self._error(
                f'Не вдалося зберегти еталонний шаблон:\n{error}')
            return False

    @staticmethod
    def _save_library_style(layer, qml_path):
        property_names = (
            'topo_ua/normative_id',
            'topo_ua/scale_variant',
            'topo_ua/resource_qml',
            'topo_ua/gpkg_path',
        )
        properties = {
            name: layer.customProperty(name)
            for name in property_names
            if layer.customProperty(name, None) is not None
        }
        for name in property_names:
            layer.removeCustomProperty(name)
        try:
            return layer.saveNamedStyle(
                str(qml_path), QgsMapLayer.AllStyleCategories)
        finally:
            for name, value in properties.items():
                layer.setCustomProperty(name, value)

    @classmethod
    def _save_template_specification(
            cls, layer, specification_path, name=None):
        fields = []
        for field in layer.fields():
            if field.name().lower() == 'fid':
                continue
            field_type = cls._field_type_name(field)
            if field_type is None:
                raise ValueError(
                    f'Непідтримуваний тип поля «{field.name()}».')
            definition = {
                'name': field.name(),
                'type': field_type,
            }
            if field.length():
                definition['length'] = field.length()
            if field.precision():
                definition['precision'] = field.precision()
            constraints = field.constraints()
            if constraints.constraints() & constraints.ConstraintNotNull:
                definition['not_null'] = True
            if constraints.constraints() & constraints.ConstraintUnique:
                definition['unique'] = True
            fields.append(definition)

        target_wkb = geometry_string_to_multi_zm_wkb(
            QgsWkbTypes.displayString(layer.wkbType()))
        if target_wkb is None:
            target_wkb = layer.wkbType()
        specification = {
            'name': name or layer.name(),
            'geometry': QgsWkbTypes.displayString(target_wkb),
            'fields': fields,
        }
        specification_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = specification_path.with_name(
            specification_path.name + '.tmp')
        try:
            with temporary_path.open('w', encoding='utf-8',
                                     newline='\n') as file:
                json.dump(
                    specification, file, ensure_ascii=False, indent=2)
                file.write('\n')
            os.replace(temporary_path, specification_path)
        except (OSError, TypeError, ValueError):
            try:
                temporary_path.unlink()
            except OSError:
                pass
            raise

    @staticmethod
    def _field_type_name(field):
        type_names = {
            QVariant.Bool: 'boolean',
            QVariant.Int: 'integer',
            QVariant.LongLong: 'integer',
            QVariant.Double: 'double',
            QVariant.Date: 'date',
            QVariant.DateTime: 'datetime',
            QVariant.String: 'string',
        }
        return type_names.get(field.type())

    @staticmethod
    def _save_layer_style(layer):
        result, error = layer.saveStyleToDatabaseV2(
            layer.name(), 'topo_ua normative style', True, None,
            QgsMapLayer.AllStyleCategories)
        if result != QgsMapLayer.SaveStyleResult.Success:
            raise sqlite3.Error(error or 'QGIS не зберіг QML/SLD у GPKG.')

    def _save_metadata(
            self, gpkg_path, project, layer, normative_id, scale, qml_path,
            specification):
        with self._connect_sqlite(gpkg_path) as connection:
            connection.execute(
                'CREATE TABLE IF NOT EXISTS topo_ua_layers ('
                'normative_id TEXT PRIMARY KEY, table_name TEXT NOT NULL, '
                'scale_variant INTEGER NOT NULL, geometry TEXT NOT NULL, '
                'qml_name TEXT NOT NULL, spec_name TEXT NOT NULL)')
            connection.execute(
                'INSERT OR REPLACE INTO topo_ua_layers '
                '(normative_id, table_name, scale_variant, geometry, '
                'qml_name, spec_name) VALUES (?, ?, ?, ?, ?, ?)',
                (normative_id, layer.name(), int(scale),
                 specification['geometry'], qml_path.name,
                 qml_path.with_suffix('.json').name))
            connection.execute(
                'CREATE TABLE IF NOT EXISTS topo_ua_resources ('
                'resource_name TEXT PRIMARY KEY, mime_type TEXT NOT NULL, '
                'data BLOB NOT NULL)')
            connection.execute(
                'INSERT OR REPLACE INTO topo_ua_resources VALUES (?, ?, ?)',
                (qml_path.name, 'application/x-qgis-qml',
                 qml_path.read_bytes()))
            marker_path = qml_path.with_suffix('.svg')
            if marker_path.is_file():
                connection.execute(
                    'INSERT OR REPLACE INTO topo_ua_resources VALUES (?, ?, ?)',
                    (marker_path.name, 'image/svg+xml',
                     marker_path.read_bytes()))
            connection.commit()

    def _upsert_metadata(self, layer, gpkg_path, normative_id, qml_path):
        if not gpkg_path.is_file():
            raise OSError(f'Не знайдено GeoPackage: {gpkg_path}')
        with self._connect_sqlite(gpkg_path) as connection:
            row = connection.execute(
                'SELECT scale_variant, geometry, qml_name, spec_name '
                'FROM topo_ua_layers WHERE normative_id = ?',
                (normative_id,)).fetchone()
            if row is None:
                raise sqlite3.Error(
                    f'Не знайдено метадані шару {normative_id}.')
            connection.execute(
                'UPDATE topo_ua_layers SET table_name = ?, '
                'scale_variant = ?, qml_name = ?, spec_name = ? '
                'WHERE normative_id = ?',
                (layer.name(), int(layer.customProperty(
                    'topo_ua/scale_variant') or row[0]),
                 qml_path.name if qml_path else row[2],
                 qml_path.with_suffix('.json').name if qml_path else row[3],
                 normative_id))
            connection.commit()

    def _upsert_resource(self, layer, gpkg_path, qml_path):
        if qml_path is None:
            return
        if not qml_path.is_file():
            return
        marker_path = qml_path.with_suffix('.svg')
        with self._connect_sqlite(gpkg_path) as connection:
            connection.execute(
                'CREATE TABLE IF NOT EXISTS topo_ua_resources ('
                'resource_name TEXT PRIMARY KEY, mime_type TEXT NOT NULL, '
                'data BLOB NOT NULL)')
            connection.execute(
                'INSERT OR REPLACE INTO topo_ua_resources VALUES (?, ?, ?)',
                (qml_path.name, 'application/x-qgis-qml',
                 qml_path.read_bytes()))
            if marker_path.is_file():
                connection.execute(
                    'INSERT OR REPLACE INTO topo_ua_resources VALUES (?, ?, ?)',
                    (marker_path.name, 'image/svg+xml',
                     marker_path.read_bytes()))
            connection.commit()

    def _working_scale(self, project, force_prompt=False):
        if not force_prompt:
            # 1. Check persistent QgsProject entries
            scale, has_scale = project.readEntry('topo_ua', 'working_scale', '')
            fixed, has_fixed = project.readBoolEntry('topo_ua', 'working_scale_fixed', False)

            # 2. Check in-memory property fallback
            if not scale or not fixed:
                legacy_scale = project.property('topo_ua/working_scale')
                legacy_fixed = project.property('topo_ua/working_scale_fixed')
                if legacy_scale and str(legacy_fixed).lower() == 'true':
                    scale = str(legacy_scale)
                    fixed = True

            # 3. Check existing project GeoPackage metadata
            if not scale or not fixed:
                if project.fileName():
                    gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
                    if gpkg_path.is_file():
                        try:
                            with self._connect_sqlite(gpkg_path) as conn:
                                row = conn.execute(
                                    'SELECT scale_variant FROM topo_ua_layers '
                                    'WHERE scale_variant IS NOT NULL LIMIT 1').fetchone()
                                if row and str(row[0]) in _VALID_SCALES:
                                    scale = str(row[0])
                                    fixed = True
                        except sqlite3.Error:
                            pass

            # 4. If valid scale is already fixed, synchronize and return
            if scale in _VALID_SCALES and fixed:
                project.writeEntry('topo_ua', 'working_scale', scale)
                project.writeEntry('topo_ua', 'working_scale_fixed', True)
                project.setProperty('topo_ua/working_scale', scale)
                project.setProperty('topo_ua/working_scale_fixed', True)
                return scale

        # 5. Scale is not set or force_prompt requested:
        default_index = 0
        if self.iface and hasattr(self.iface, 'mapCanvas') and self.iface.mapCanvas():
            try:
                canvas_scale = round(self.iface.mapCanvas().scale())
                for idx, s in enumerate(_VALID_SCALES):
                    if abs(canvas_scale - int(s)) < int(s) * 0.35:
                        default_index = idx
                        break
            except Exception as error:
                _debug(f'_prompt_working_scale: не вдалося прочитати масштаб '
                       f'полотна: {error}')

        selected, accepted = QInputDialog.getItem(
            None, 'Робочий масштаб плану',
            'Відповідно до Порядку топографічного знімання,\n'
            'встановіть та закріпіть робочий масштаб плану:',
            [f'1:{s}' for s in _VALID_SCALES], default_index, False)
        if not accepted or not selected:
            self._error(
                'Для вибору відповідного умовного знака та створення шару '
                'необхідно встановити та закріпити один із допустимих масштабів '
                '(1:500, 1:1000, 1:2000, 1:5000).')
            return None

        clean_scale = selected.replace('1:', '').strip()
        if clean_scale not in _VALID_SCALES:
            return None

        project.writeEntry('topo_ua', 'working_scale', clean_scale)
        project.writeEntry('topo_ua', 'working_scale_fixed', True)
        project.setProperty('topo_ua/working_scale', clean_scale)
        project.setProperty('topo_ua/working_scale_fixed', True)

        if self.iface and hasattr(self.iface, 'mapCanvas') and self.iface.mapCanvas():
            try:
                self.iface.mapCanvas().zoomScale(float(clean_scale))
            except Exception as error:
                _debug(f'_prompt_working_scale: не вдалося встановити масштаб '
                       f'{clean_scale}: {error}')

        return clean_scale

    @classmethod
    def _find_existing(cls, gpkg_path, normative_id, project):
        _debug(f'_find_existing: gpkg_path={gpkg_path} exists={gpkg_path.is_file()} normative_id={normative_id}')
        if not gpkg_path.is_file():
            return None
        try:
            with cls._connect_sqlite(gpkg_path) as connection:
                row = connection.execute(
                    'SELECT table_name FROM topo_ua_layers '
                    'WHERE normative_id = ?', (normative_id,)).fetchone()
        except sqlite3.Error:
            return None
        if not row:
            return None
        layer_name = row[0]
        for layer in project.mapLayers().values():
            if layer.customProperty('topo_ua/normative_id') == normative_id:
                return layer
        layer = QgsVectorLayer(
            f'{gpkg_path}|layername={layer_name}', layer_name, 'ogr')
        return layer if layer.isValid() else None

    @staticmethod
    def _error(message):
        QMessageBox.critical(None, 'topo_ua', message)
