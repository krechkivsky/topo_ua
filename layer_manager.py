import json
import re
import sqlite3
from pathlib import Path

from qgis.PyQt.QtCore import QVariant
from qgis.PyQt.QtWidgets import QInputDialog, QMessageBox
from qgis.core import (
    QgsCoordinateTransformContext,
    QgsField,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)


_QML_NAME_RE = re.compile(
    r'^g(?P<group>[^.]+)\.(?:(?P<scale>500|2000)\.)?(?P<name>.+)\.qml$')
_VALID_SCALES = ('500', '1000', '2000', '5000')


class TopoUaLayerManager:
    def __init__(self, iface, resource_root):
        self.iface = iface
        self.resource_root = Path(resource_root)

    def create_for_group(self, section_number, page_number, group_id):
        project = QgsProject.instance()
        project_path = Path(project.fileName())
        if not project.fileName():
            self._error('Збережіть проєкт QGIS перед створенням шару.')
            return None

        scale = self._working_scale(project)
        if scale is None:
            return None

        page_directory = str(page_number)
        page_code = page_directory.rsplit('.', 1)[-1]
        normative_id = (
            f'{section_number:02d}.{int(page_code):02d}.{group_id}')
        qml_path = self._find_qml(page_directory, group_id, scale)
        if qml_path is None:
            self._error(
                f'Не знайдено QML для нормативного знака {normative_id} '
                f'у масштабі 1:{scale}.')
            return None

        spec_path = qml_path.with_suffix('.json')
        specification = self._read_spec(spec_path)
        if specification is None:
            return None

        gpkg_path = project_path.with_suffix('.gpkg')
        existing = self._find_existing(gpkg_path, normative_id, project)
        if existing is not None:
            if existing.id() not in project.mapLayers():
                project.addMapLayer(existing)
            existing.setCustomProperty('topo_ua/normative_id', normative_id)
            return existing

        layer = self._create_memory_layer(
            specification, project.crs(), normative_id)
        if layer is None:
            return None
        if not self._load_style(layer, qml_path):
            self._error(f'Не вдалося застосувати стиль {qml_path.name}.')
            return None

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
        stored_layer.setCustomProperty('topo_ua/normative_id', normative_id)
        stored_layer.setCustomProperty('topo_ua/scale_variant', scale)
        project.addMapLayer(stored_layer)
        try:
            self._save_metadata(
                gpkg_path, project, stored_layer, normative_id, scale,
                qml_path, specification)
        except sqlite3.Error as error:
            self._error(f'Не вдалося записати метадані GeoPackage: {error}')
            project.removeMapLayer(stored_layer.id())
            return None
        return stored_layer

    def _find_qml(self, page_number, group_id, scale):
        directory = self.resource_root / 'QML' / page_number
        if not directory.is_dir():
            return None
        selected_variant = '2000' if scale in ('2000', '5000') else '500'
        candidates = []
        for path in directory.glob(f'{group_id}.*.qml'):
            match = _QML_NAME_RE.match(path.name)
            if match and match.group('group') == group_id[1:]:
                candidates.append((match.group('scale'), path))
        for variant in (selected_variant, None):
            matches = [path for scale_name, path in candidates
                       if scale_name == variant]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                return None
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
        geometry = specification['geometry']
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
            field_type = field.get('type', 'string').lower()
            qvariant_type = {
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
            fields.append(QgsField(field['name'], qvariant_type))
        if not provider.addAttributes(fields):
            QMessageBox.critical(
                None, 'topo_ua',
                f'Не вдалося створити атрибути для {normative_id}.')
            return None
        layer.updateFields()
        return layer

    @staticmethod
    def _write_layer(layer, gpkg_path, layer_name):
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = 'GPKG'
        options.layerName = layer_name
        options.actionOnExistingFile = (
            QgsVectorFileWriter.CreateOrOverwriteFile
            if not gpkg_path.exists()
            else QgsVectorFileWriter.CreateOrOverwriteLayer)
        result = QgsVectorFileWriter.writeAsVectorFormatV3(
            layer, str(gpkg_path), QgsCoordinateTransformContext(), options)
        return result[1] if result[0] != QgsVectorFileWriter.NoError else None

    @staticmethod
    def _load_style(layer, qml_path):
        result = layer.loadNamedStyle(str(qml_path))
        return result[1] if isinstance(result, tuple) else bool(result)

    def _save_metadata(
            self, gpkg_path, project, layer, normative_id, scale, qml_path,
            specification):
        with sqlite3.connect(str(gpkg_path)) as connection:
            connection.execute(
                'CREATE TABLE IF NOT EXISTS topo_ua_layers ('
                'normative_id TEXT PRIMARY KEY, table_name TEXT NOT NULL, '
                'scale_variant INTEGER NOT NULL, geometry TEXT NOT NULL, '
                'qml_name TEXT NOT NULL, spec_name TEXT NOT NULL)')
            connection.execute(
                'INSERT OR IGNORE INTO topo_ua_layers VALUES (?, ?, ?, ?, ?, ?)',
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
        _, error = layer.saveStyleToDatabaseV2(
            layer.name(), 'topo_ua normative style', True, None)
        if error:
            raise sqlite3.Error(error)

    def _working_scale(self, project):
        scale_value = project.property('topo_ua/working_scale')
        fixed = project.property('topo_ua/working_scale_fixed')
        scale = '' if scale_value is None else str(scale_value)
        if scale in _VALID_SCALES and str(fixed).lower() == 'true':
            return scale
        answer = QMessageBox.question(
            None, 'Робочий масштаб',
            'Робочий масштаб проєкту не зафіксований. Встановити його зараз?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return None
        selected, accepted = QInputDialog.getItem(
            None, 'Робочий масштаб', 'Масштаб 1:',
            list(_VALID_SCALES), 0, False)
        if not accepted:
            return None
        project.setProperty('topo_ua/working_scale', selected)
        project.setProperty('topo_ua/working_scale_fixed', True)
        project.write()
        return selected

    @staticmethod
    def _find_existing(gpkg_path, normative_id, project):
        if not gpkg_path.is_file():
            return None
        try:
            with sqlite3.connect(str(gpkg_path)) as connection:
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
