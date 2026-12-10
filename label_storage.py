import re
import sqlite3
import uuid
from pathlib import Path

from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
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
    REQUIRED_FIELDS = (
        'id',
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
        self.table_name = f'{self.main_table_name}_labels'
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
        if self.table_exists():
            return self.load_labels_layer()

        crs = self.main_layer.crs()
        if not crs or not crs.isValid():
            raise LabelStorageError(
                'Основний шар не має дійсної CRS для таблиці підписів.')

        fields = QgsFields()
        fields.append(QgsField('id', QVariant.String))
        fields.append(QgsField('feature_id', QVariant.LongLong))
        fields.append(QgsField('label_id', QVariant.String))
        fields.append(QgsField('rotation_deg', QVariant.Double))
        fields.append(QgsField('font_size_mm', QVariant.Double))

        source = QgsVectorLayer(
            f'Point?crs={crs.authid()}',
            'topo_ua_labels_source',
            'memory',
        )
        if not source.isValid():
            raise LabelStorageError(
                'Не вдалося створити тимчасову Point-структуру підписів.')
        source.dataProvider().addAttributes(fields)
        source.updateFields()

        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = 'GPKG'
        options.layerName = self.table_name
        if self.gpkg_path.exists():
            options.actionOnExistingFile = (
                QgsVectorFileWriter.CreateOrOverwriteLayer)
        else:
            options.actionOnExistingFile = (
                QgsVectorFileWriter.CreateOrOverwriteFile)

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

        self._create_validation_indexes()
        return self.load_labels_layer()

    def _create_validation_indexes(self):
        safe_name = re.sub(r'[^A-Za-z0-9_]', '_', self.table_name)
        try:
            with self._connect_sqlite(self.gpkg_path) as connection:
                connection.execute(
                    f'CREATE UNIQUE INDEX IF NOT EXISTS '
                    f'"ux_{safe_name}_id" '
                    f'ON "{self.table_name}" ("id")')
                connection.execute(
                    f'CREATE UNIQUE INDEX IF NOT EXISTS '
                    f'"ux_{safe_name}_feature_label" '
                    f'ON "{self.table_name}" ("feature_id", "label_id")')
        except sqlite3.Error as error:
            raise LabelStorageError(
                f'Таблицю створено, але не вдалося перевірити індекси '
                f'{self.table_name}: {error}')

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
            problems.append(
                'відсутні поля: ' + ', '.join(missing))

        flat_type = QgsWkbTypes.flatType(layer.wkbType())
        if flat_type != QgsWkbTypes.Point:
            problems.append('геометрія має бути Point')

        if not layer.crs().isValid():
            problems.append('CRS таблиці не визначена')
        elif (self.main_layer.crs().isValid()
              and layer.crs() != self.main_layer.crs()):
            problems.append(
                f'CRS таблиці {layer.crs().authid()} відрізняється '
                f'від CRS основного шару '
                f'{self.main_layer.crs().authid()}')

        return problems

    def record_count(self):
        layer = self.labels_layer or self.load_labels_layer()
        return layer.featureCount()

    def list_records(self):
        layer = self.labels_layer or self.load_labels_layer()
        records = []
        for feature in layer.getFeatures():
            records.append(self.feature_to_record(feature))
        return records

    def get_records_for_feature(self, feature_id):
        return [
            record for record in self.list_records()
            if record['feature_id'] == feature_id
        ]

    def get_record(self, feature_id, label_id):
        layer = self.labels_layer or self.load_labels_layer()
        for feature in layer.getFeatures():
            if (feature['feature_id'] == feature_id
                    and feature['label_id'] == label_id):
                return self.feature_to_record(feature)
        return None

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
            'feature_id': self._field_value(
                feature, fields, 'feature_id'),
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
        if value is None:
            return None
        return value

    def create_record(
            self,
            feature_id,
            label_id=None,
            point=None,
            rotation_deg=None,
            font_size_mm=None,
    ):
        layer = self.labels_layer or self.ensure_table()
        if label_id is None or str(label_id).strip() == '':
            label_id = str(uuid.uuid4())

        existing = self.get_record(feature_id, label_id)
        if existing is not None:
            raise LabelStorageError(
                f'Запис підпису вже існує: feature_id={feature_id}, '
                f'label_id={label_id}')

        fields = layer.fields()
        feature = QgsFeature(fields)
        feature.setAttribute('id', str(uuid.uuid4()))
        feature.setAttribute('feature_id', int(feature_id))
        feature.setAttribute('label_id', str(label_id))

        if rotation_deg is not None:
            feature.setAttribute('rotation_deg', float(rotation_deg))
        if font_size_mm is not None:
            feature.setAttribute('font_size_mm', float(font_size_mm))
        if point is not None:
            if not isinstance(point, QgsPointXY):
                point = QgsPointXY(point)
            feature.setGeometry(QgsGeometry.fromPointXY(point))

        if not layer.startEditing():
            raise LabelStorageError(
                'Не вдалося увімкнути редагування таблиці підписів.')
        layer.beginEditCommand('topo_ua: створення запису підпису')
        if not layer.addFeature(feature):
            layer.destroyEditCommand()
            layer.rollBack()
            raise LabelStorageError(
                'Не вдалося додати запис до таблиці підписів.')
        layer.endEditCommand()
        if not layer.commitChanges(False):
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
                f'Запис підпису не знайдено: feature_id={feature_id}, '
                f'label_id={label_id}')

        layer = self.labels_layer or self.load_labels_layer()
        fid = record['fid']
        if not layer.startEditing():
            raise LabelStorageError(
                'Не вдалося увімкнути редагування таблиці підписів.')

        layer.beginEditCommand('topo_ua: оновлення запису підпису')
        try:
            if point is not Ellipsis:
                geometry = (QgsGeometry()
                            if point is None
                            else QgsGeometry.fromPointXY(
                                point if isinstance(point, QgsPointXY)
                                else QgsPointXY(point)))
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
                            fid, index, value,
                            record[field_name]):
                        raise LabelStorageError(
                            f'Не вдалося змінити поле {field_name}.')

            layer.endEditCommand()
        except Exception:
            layer.destroyEditCommand()
            layer.rollBack()
            raise

        if not layer.commitChanges(False):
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
                'Не вдалося увімкнути редагування таблиці підписів.')

        layer.beginEditCommand('topo_ua: видалення запису підпису')
        if not layer.deleteFeature(record['fid']):
            layer.destroyEditCommand()
            layer.rollBack()
            raise LabelStorageError(
                'Не вдалося видалити запис підпису.')
        layer.endEditCommand()

        if not layer.commitChanges(False):
            errors = '; '.join(layer.commitErrors())
            layer.rollBack()
            raise LabelStorageError(
                f'Не вдалося видалити запис підпису: {errors}')
        self.labels_layer = None
        return True

    def transform_point(self, point, source_crs, dest_crs):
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
