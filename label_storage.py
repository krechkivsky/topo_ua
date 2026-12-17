import re
import sqlite3
import uuid
from pathlib import Path

from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)


class LabelStorageError(Exception):
    pass


class LabelStorage:
    TABLE_NAME = 'topo_ua_individual_labels'
    REQUIRED_FIELDS = (
        'id',
        'layer_key',
        'feature_id',
        'label_id',
        'rotation_deg',
        'font_size_mm',
    )

    def __init__(self, main_layer):
        if not isinstance(main_layer, QgsVectorLayer):
            raise LabelStorageError('Основний шар не є vector layer.')
        if not main_layer.isValid():
            raise LabelStorageError('Основний шар недоступний.')

        self.main_layer = main_layer
        self.gpkg_path = self._find_gpkg_path(main_layer)
        if self.gpkg_path is None:
            raise LabelStorageError(
                'Основний шар не належить до GeoPackage поточного проєкту.')

        self.main_table_name = self._main_table_name(main_layer)
        if not self.main_table_name:
            raise LabelStorageError(
                'Не вдалося визначити назву таблиці основного шару.')
        self.layer_key = self._layer_key(main_layer, self.main_table_name)
        self.table_name = self.TABLE_NAME
        self.labels_layer = None

    @staticmethod
    def _find_gpkg_path(layer):
        gpkg_value = layer.customProperty('topo_ua/gpkg_path')
        if gpkg_value:
            gpkg_path = Path(str(gpkg_value))
            if gpkg_path.is_file():
                return gpkg_path

        project = QgsProject.instance()
        if not project.fileName():
            return None
        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        if not gpkg_path.is_file():
            return None

        source = str(layer.dataProvider().dataSourceUri())
        source += '\n' + str(layer.source())
        if str(gpkg_path).casefold() in source.casefold():
            return gpkg_path
        return None

    @staticmethod
    def _main_table_name(layer):
        if layer is None or layer.dataProvider() is None:
            return None
        source = str(layer.dataProvider().dataSourceUri())
        match = re.search(r'(?:^|[|&])layername=([^|&]+)', source)
        if match:
            return match.group(1)

        source = str(layer.source())
        match = re.search(r'(?:^|[|&])layername=([^|&]+)', source)
        if match:
            return match.group(1)
        return layer.name()

    @staticmethod
    def _layer_key(layer, main_table_name):
        normative_id = layer.customProperty('topo_ua/normative_id')
        if normative_id:
            return f'normative:{normative_id}'
        return f'table:{main_table_name}'

    @staticmethod
    def _connect_sqlite(gpkg_path):
        return sqlite3.connect(str(gpkg_path), timeout=20.0)

    def table_exists(self):
        if not self.gpkg_path.is_file():
            return False
        try:
            with self._connect_sqlite(self.gpkg_path) as connection:
                row = connection.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type = 'table' AND name = ?",
                    (self.table_name,),
                ).fetchone()
                return row is not None
        except sqlite3.Error as error:
            raise LabelStorageError(
                f'Не вдалося перевірити таблицю {self.table_name}: {error}')

    def ensure_table(self):
        if not self.table_exists():
            self._create_table()
        layer = self.load_labels_layer()
        problems = self.validate_structure()
        if problems:
            raise LabelStorageError(
                f'Некоректна таблиця {self.table_name}: '
                + '; '.join(problems))
        self._migrate_legacy_table()
        return layer

    def _create_table(self):
        crs = QgsProject.instance().crs()
        if not crs or not crs.isValid():
            raise LabelStorageError(
                'Проєкт не має дійсної CRS для центральної таблиці.')

        fields = QgsFields()
        fields.append(QgsField('id', QVariant.String))
        fields.append(QgsField('layer_key', QVariant.String))
        fields.append(QgsField('feature_id', QVariant.String))
        fields.append(QgsField('label_id', QVariant.String))
        fields.append(QgsField('rotation_deg', QVariant.Double))
        fields.append(QgsField('font_size_mm', QVariant.Double))

        source = QgsVectorLayer(
            f'Point?crs={crs.authid()}',
            'topo_ua_individual_labels_source',
            'memory',
        )
        if not source.isValid():
            raise LabelStorageError(
                'Не вдалося створити тимчасову структуру центральної '
                'таблиці підписів.')
        source.dataProvider().addAttributes(fields)
        source.updateFields()
        source.setExtent(QgsProject.instance().extent())

        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = 'GPKG'
        options.layerName = self.table_name
        options.actionOnExistingFile = (
            QgsVectorFileWriter.CreateOrOverwriteLayer
            if self.gpkg_path.exists()
            else QgsVectorFileWriter.CreateOrOverwriteFile
        )

        result = QgsVectorFileWriter.writeAsVectorFormatV3(
            source,
            str(self.gpkg_path),
            QgsProject.instance().transformContext(),
            options,
        )
        if result[0] != QgsVectorFileWriter.NoError:
            raise LabelStorageError(
                f'Не вдалося створити таблицю {self.table_name}: '
                f'{result[1]}')
        self._create_indexes()

    def _create_indexes(self):
        try:
            with self._connect_sqlite(self.gpkg_path) as connection:
                connection.execute(
                    f'CREATE UNIQUE INDEX IF NOT EXISTS '
                    f'ux_{self.table_name}_id '
                    f'ON "{self.table_name}" ("id")')
                connection.execute(
                    f'CREATE UNIQUE INDEX IF NOT EXISTS '
                    f'ux_{self.table_name}_identity '
                    f'ON "{self.table_name}" '
                    f'("layer_key", "feature_id", "label_id")')
        except sqlite3.Error as error:
            raise LabelStorageError(
                f'Не вдалося створити індекси {self.table_name}: {error}')

    def load_labels_layer(self):
        if not self.table_exists():
            raise LabelStorageError(
                f'Таблиця підписів {self.table_name} не існує.')

        source = f'{self.gpkg_path}|layername={self.table_name}'
        layer = QgsVectorLayer(source, self.table_name, 'ogr')
        if not layer.isValid():
            raise LabelStorageError(
                f'Не вдалося завантажити таблицю підписів '
                f'{self.table_name}.')

        self.labels_layer = layer
        return layer

    def validate_structure(self):
        layer = self.labels_layer or self.load_labels_layer()
        problems = []
        fields = layer.fields()
        missing = [
            name for name in self.REQUIRED_FIELDS
            if fields.indexFromName(name) < 0
        ]
        if missing:
            problems.append('відсутні поля: ' + ', '.join(missing))

        if QgsWkbTypes.flatType(layer.wkbType()) != QgsWkbTypes.Point:
            problems.append('геометрія має бути Point')

        project_crs = QgsProject.instance().crs()
        if not layer.crs().isValid():
            problems.append('CRS таблиці не визначена')
        elif project_crs.isValid() and layer.crs() != project_crs:
            problems.append(
                f'CRS таблиці {layer.crs().authid()} відрізняється '
                f'від CRS проєкту {project_crs.authid()}')
        return problems

    def record_count(self):
        return len(self.list_records())

    def list_records(self):
        layer = self.labels_layer or self.load_labels_layer()
        records = []
        request = QgsFeatureRequest().setFilterExpression(
            f'"layer_key" = {_quote_sql(self.layer_key)}')
        for feature in layer.getFeatures(request):
            records.append(self.feature_to_record(feature))
        return records

    def get_records_for_feature(self, feature_id):
        feature_id = str(feature_id)
        return [
            record for record in self.list_records()
            if record['feature_id'] == feature_id
        ]

    def feature_id_for_feature(self, feature):
        indexes = self.main_layer.dataProvider().pkAttributeIndexes()
        if len(indexes) != 1:
            raise LabelStorageError(
                'Основний шар має не один стабільний первинний ключ.')

        value = feature[indexes[0]]
        if value is None:
            raise LabelStorageError(
                'Первинний ключ feature має бути заданий.')
        return str(value)

    def get_record(self, feature_id, label_id):
        feature_id = str(feature_id)
        label_id = str(label_id)
        layer = self.labels_layer or self.load_labels_layer()
        expression = (
            f'"layer_key" = {_quote_sql(self.layer_key)} AND '
            f'"feature_id" = {_quote_sql(feature_id)} AND '
            f'"label_id" = {_quote_sql(label_id)}')
        request = QgsFeatureRequest().setFilterExpression(expression)
        feature = next(layer.getFeatures(request), None)
        return self.feature_to_record(feature) if feature is not None else None

    def feature_to_record(self, feature):
        point = None
        if feature.hasGeometry() and not feature.geometry().isNull():
            geometry = feature.geometry()
            if QgsWkbTypes.flatType(geometry.wkbType()) == QgsWkbTypes.Point:
                point = geometry.asPoint()

        fields = feature.fields()
        return {
            'fid': feature.id(),
            'id': self._field_value(feature, fields, 'id'),
            'layer_key': self._field_value(feature, fields, 'layer_key'),
            'feature_id': self._field_value(feature, fields, 'feature_id'),
            'label_id': self._field_value(feature, fields, 'label_id'),
            'point': point,
            'rotation_deg': self._field_value(
                feature, fields, 'rotation_deg'),
            'font_size_mm': self._field_value(
                feature, fields, 'font_size_mm'),
        }

    @staticmethod
    def _field_value(feature, fields, name):
        index = fields.indexFromName(name)
        if index < 0:
            return None
        value = feature[index]
        return None if value is None else value

    def create_record(
            self,
            feature_id,
            label_id,
            point=None,
            rotation_deg=None,
            font_size_mm=None,
    ):
        layer = self.labels_layer or self.ensure_table()
        feature_id = str(feature_id)
        label_id = str(label_id or '').strip()
        if not label_id:
            raise LabelStorageError(
                'label_id має бути заданий нормативним підписом.')

        if self.get_record(feature_id, label_id) is not None:
            raise LabelStorageError(
                f'Запис підпису вже існує: layer_key={self.layer_key}, '
                f'feature_id={feature_id}, label_id={label_id}')

        feature = QgsFeature(layer.fields())
        feature.setAttribute('id', str(uuid.uuid4()))
        feature.setAttribute('layer_key', self.layer_key)
        feature.setAttribute('feature_id', feature_id)
        feature.setAttribute('label_id', label_id)

        if rotation_deg is not None:
            feature.setAttribute('rotation_deg', float(rotation_deg))
        if font_size_mm is not None:
            feature.setAttribute('font_size_mm', float(font_size_mm))
        if point is not None:
            point = self._to_storage_point(point)
            feature.setGeometry(QgsGeometry.fromPointXY(point))

        if not layer.startEditing():
            raise LabelStorageError(
                'Не вдалося увімкнути редагування центральної таблиці.')
        layer.beginEditCommand('topo_ua: створення запису підпису')
        if not layer.addFeature(feature):
            layer.destroyEditCommand()
            layer.rollBack()
            raise LabelStorageError(
                'Не вдалося додати запис до центральної таблиці.')
        layer.endEditCommand()
        if not layer.commitChanges(True):
            errors = '; '.join(layer.commitErrors())
            layer.rollBack()
            raise LabelStorageError(
                f'Не вдалося зберегти запис підпису: {errors}')

        self.labels_layer = None
        return self.get_record(feature_id, label_id)

    def update_record(
            self,
            feature_id,
            label_id,
            point=Ellipsis,
            rotation_deg=Ellipsis,
            font_size_mm=Ellipsis,
    ):
        record = self.get_record(feature_id, label_id)
        if record is None:
            raise LabelStorageError(
                f'Запис підпису не знайдено: layer_key={self.layer_key}, '
                f'feature_id={feature_id}, label_id={label_id}')

        layer = self.labels_layer or self.load_labels_layer()
        fid = record['fid']
        if not layer.startEditing():
            raise LabelStorageError(
                'Не вдалося увімкнути редагування центральної таблиці.')

        layer.beginEditCommand('topo_ua: оновлення запису підпису')
        try:
            if point is not Ellipsis:
                geometry = (
                    QgsGeometry()
                    if point is None
                    else QgsGeometry.fromPointXY(
                        self._to_storage_point(point)))
                if not layer.changeGeometry(fid, geometry):
                    raise LabelStorageError(
                        'Не вдалося змінити положення запису підпису.')

            for field_name, value in (
                    ('rotation_deg', rotation_deg),
                    ('font_size_mm', font_size_mm)):
                if value is not Ellipsis:
                    index = layer.fields().indexFromName(field_name)
                    if index < 0:
                        raise LabelStorageError(
                            f'У таблиці підписів відсутнє поле {field_name}.')
                    if value is None:
                        value = None
                    elif field_name == 'rotation_deg':
                        value = float(value) % 360.0
                    else:
                        value = float(value)
                        if value <= 0:
                            raise LabelStorageError(
                                'Кегль підпису має бути більше нуля.')
                    if not layer.changeAttributeValue(
                            fid, index, value, record[field_name]):
                        raise LabelStorageError(
                            f'Не вдалося змінити поле {field_name}.')

            layer.endEditCommand()
        except Exception:
            layer.destroyEditCommand()
            layer.rollBack()
            raise

        if not layer.commitChanges(True):
            errors = '; '.join(layer.commitErrors())
            layer.rollBack()
            raise LabelStorageError(
                f'Не вдалося зберегти запис підпису: {errors}')

        self.labels_layer = None
        return self.get_record(feature_id, label_id)

    def delete_record(self, feature_id, label_id):
        record = self.get_record(feature_id, label_id)
        if record is None:
            return False

        layer = self.labels_layer or self.load_labels_layer()
        if not layer.startEditing():
            raise LabelStorageError(
                'Не вдалося увімкнути редагування центральної таблиці.')

        layer.beginEditCommand('topo_ua: видалення запису підпису')
        if not layer.deleteFeature(record['fid']):
            layer.destroyEditCommand()
            layer.rollBack()
            raise LabelStorageError(
                'Не вдалося видалити запис підпису.')
        layer.endEditCommand()

        if not layer.commitChanges(True):
            errors = '; '.join(layer.commitErrors())
            layer.rollBack()
            raise LabelStorageError(
                f'Не вдалося видалити запис підпису: {errors}')
        self.labels_layer = None
        return True

    def cleanup_orphans(self):
        existing_feature_ids = {
            self.feature_id_for_feature(feature)
            for feature in self.main_layer.getFeatures()
        }
        orphan_records = [
            record for record in self.list_records()
            if record['feature_id'] not in existing_feature_ids
        ]
        deleted = 0
        for record in orphan_records:
            if self.delete_record(
                    record['feature_id'], record['label_id']):
                deleted += 1
        return deleted

    def _to_storage_point(self, point):
        if not isinstance(point, QgsPointXY):
            point = QgsPointXY(point)
        source_crs = self.main_layer.crs()
        storage_crs = QgsProject.instance().crs()
        return self.transform_point(point, source_crs, storage_crs)

    @staticmethod
    def transform_point(point, source_crs, dest_crs):
        if not isinstance(point, QgsPointXY):
            point = QgsPointXY(point)
        if source_crs == dest_crs:
            return QgsPointXY(point)
        transform = QgsCoordinateTransform(
            source_crs,
            dest_crs,
            QgsProject.instance(),
        )
        return transform.transform(point)

    def _migrate_legacy_table(self):
        legacy_name = f'{self.main_table_name}_labels'
        try:
            with self._connect_sqlite(self.gpkg_path) as connection:
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type = 'table' AND name = ?",
                    (legacy_name,),
                ).fetchone()
        except sqlite3.Error as error:
            raise LabelStorageError(
                f'Не вдалося перевірити стару таблицю {legacy_name}: '
                f'{error}')
        if exists is None:
            return

        legacy = QgsVectorLayer(
            f'{self.gpkg_path}|layername={legacy_name}',
            legacy_name,
            'ogr',
        )
        if not legacy.isValid():
            raise LabelStorageError(
                f'Не вдалося завантажити стару таблицю {legacy_name}.')

        migrated = 0
        for feature in legacy.getFeatures():
            feature_id = str(feature['feature_id'])
            label_id = str(feature['label_id'] or '').strip()
            if not label_id or self.get_record(feature_id, label_id):
                continue
            point = None
            if feature.hasGeometry() and not feature.geometry().isNull():
                point = self.transform_point(
                    feature.geometry().asPoint(),
                    legacy.crs(),
                    QgsProject.instance().crs(),
                )
            self.create_record(
                feature_id,
                label_id,
                point=point,
                rotation_deg=self._field_value(
                    feature, legacy.fields(), 'rotation_deg'),
                font_size_mm=self._field_value(
                    feature, legacy.fields(), 'font_size_mm'),
            )
            migrated += 1

        if migrated:
            QgsProject.instance().writeEntry(
                'topo_ua', 'label_migration_count',
                str(migrated))


def _quote_sql(value):
    return "'" + str(value).replace("'", "''") + "'"
