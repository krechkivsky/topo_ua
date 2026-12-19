from qgis.core import (
    QgsExpression,
    QgsExpressionFunction,
    QgsPalLayerSettings,
    QgsProperty,
    QgsProject,
    QgsRuleBasedLabeling,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QTimer

from .label_storage import LabelStorage, LabelStorageError


_FUNCTION_NAME = 'topo_ua_label_override'


def _quoted(value):
    return "'" + str(value).replace("'", "''") + "'"


class _LabelOverrideFunction(QgsExpressionFunction):
    def __init__(self, manager):
        super().__init__(
            _FUNCTION_NAME,
            4,
            'topo_ua',
            'Returns an individual label override.',
            False,
            True,
            True,
        )
        self.manager = manager

    def func(self, values, context, parent, node):
        if len(values) != 4:
            return None
        property_name, label_id, feature_id, layer_id = values
        if context is None:
            return None
        try:
            feature_id = int(feature_id)
        except (TypeError, ValueError):
            return None
        return self.manager.get_override(
            str(layer_id),
            feature_id,
            str(label_id),
            str(property_name),
        )


class LabelOverrideManager:
    def __init__(self):
        self._function = _LabelOverrideFunction(self)
        self._states = {}
        self._connected_layers = set()
        self._applying_layers = set()
        self._style_slots = {}
        self._style_change_suppress_count = {}
        self._registered = False

    def register(self):
        if not self._registered:
            self._registered = QgsExpression.registerFunction(
                self._function, False)

    def unregister(self):
        for layer_id in list(self._states):
            self.remove_layer(layer_id)
        if self._registered:
            QgsExpression.unregisterFunction(_FUNCTION_NAME)
            self._registered = False

    def apply_to_layer(self, layer):
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return
        if not layer.labelsEnabled() or layer.labeling() is None:
            return
        if layer.id() in self._applying_layers:
            return

        try:
            storage = LabelStorage(layer)
            feature_field = self._feature_field(layer)
            if not storage.table_exists():
                self.remove_layer(layer.id())
                return
            records = self._load_records(storage)
            if not records:
                self.remove_layer(layer.id())
                return
        except LabelStorageError:
            return

        self._applying_layers.add(layer.id())
        try:
            labeling = layer.labeling().clone()
            if isinstance(labeling, QgsRuleBasedLabeling):
                self._apply_to_rules(
                    labeling.rootRule(), layer.id(), feature_field)
            else:
                settings = labeling.settings()
                if settings is not None:
                    self._apply_to_settings(
                        settings, layer.id(), feature_field)
                    labeling.setSettings(settings)

            layer.setLabeling(labeling)
            self._style_change_suppress_count[layer.id()] = (
                self._style_change_suppress_count.get(layer.id(), 0) + 1)
            QTimer.singleShot(
                0,
                lambda lid=layer.id(): self._decrement_style_suppress(lid),
            )
            self._states[layer.id()] = {
                'layer': layer,
                'storage': storage,
                'records': records,
            }
            if layer.id() not in self._connected_layers:
                slot = lambda lid=layer.id(): self._on_style_changed(lid)
                layer.styleChanged.connect(slot)
                self._style_slots[layer.id()] = slot
                self._connected_layers.add(layer.id())
        finally:
            self._applying_layers.discard(layer.id())

    def remove_layer(self, layer_id):
        layer = self._states.get(layer_id, {}).get('layer')
        slot = self._style_slots.pop(layer_id, None)
        if layer is not None and slot is not None:
            try:
                layer.styleChanged.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
            self._connected_layers.discard(layer_id)
        self._states.pop(layer_id, None)

    def _on_style_changed(self, layer_id):
        if layer_id in self._applying_layers:
            return
        if self._style_change_suppress_count.get(layer_id, 0) > 0:
            return
        state = self._states.get(layer_id)
        if state is None:
            return
        self.apply_to_layer(state['layer'])

    def _decrement_style_suppress(self, layer_id):
        count = self._style_change_suppress_count.get(layer_id, 0)
        if count > 0:
            self._style_change_suppress_count[layer_id] = count - 1

    def record_changed(self, layer, feature_id, label_id, record):
        state = self._states.get(layer.id())
        if state is None:
            self.apply_to_layer(layer)
            state = self._states.get(layer.id())
        if state is not None:
            state['records'][(int(feature_id), str(label_id))] = record

    def record_deleted(self, layer, feature_id, label_id):
        state = self._states.get(layer.id())
        if state is not None:
            state['records'].pop((int(feature_id), str(label_id)), None)

    def refresh_layer(self, layer):
        state = self._states.get(layer.id())
        if state is not None:
            state['records'] = self._load_records(state['storage'])

    def get_override(
            self, layer_id, feature_id, label_id, property_name):
        state = self._states.get(layer_id)
        if state is None:
            return None
        record = state['records'].get((int(feature_id), str(label_id)))
        if record is None:
            return None

        if property_name == 'position_x':
            point = record['point']
            if point is None:
                return None
            point = self._to_layer_point(state['layer'], point)
            return point.x()
        if property_name == 'position_y':
            point = record['point']
            if point is None:
                return None
            point = self._to_layer_point(state['layer'], point)
            return point.y()
        if property_name == 'rotation':
            return record['rotation_deg']
        if property_name == 'size':
            return record['font_size_mm']
        return None

    @staticmethod
    def _to_layer_point(layer, point):
        storage_crs = QgsProject.instance().crs()
        return LabelStorage.transform_point(
            point, storage_crs, layer.crs())

    @staticmethod
    def _feature_field(layer):
        indexes = layer.dataProvider().pkAttributeIndexes()
        if len(indexes) != 1:
            raise LabelStorageError(
                'Основний шар має не один стабільний первинний ключ.')
        return layer.fields().field(indexes[0]).name()

    @staticmethod
    def _load_records(storage):
        if not storage.table_exists():
            return {}
        records = {}
        for record in storage.list_records():
            feature_id = str(record.get('feature_id') or '').strip()
            label_id = str(record.get('label_id') or '').strip()
            if not feature_id or not label_id:
                continue
            try:
                feature_id = int(feature_id)
            except (TypeError, ValueError):
                continue
            records[(feature_id, label_id)] = record
        return records

    def _apply_to_rules(self, rule, layer_id, feature_field):
        settings = rule.settings()
        if settings is not None:
            self._apply_to_settings(
                settings, layer_id, feature_field, rule.ruleKey())
            rule.setSettings(settings)
        for child in rule.children():
            self._apply_to_rules(child, layer_id, feature_field)

    def _apply_to_settings(
            self, settings, layer_id, feature_field, label_id=None):
        label_id = label_id or 'simple'
        properties = settings.dataDefinedProperties()
        for property_name, enum_value in (
                ('position_x', QgsPalLayerSettings.Property.PositionX),
                ('position_y', QgsPalLayerSettings.Property.PositionY),
                ('rotation', QgsPalLayerSettings.Property.LabelRotation),
                ('size', QgsPalLayerSettings.Property.Size)):
            expression = (
                f'{_FUNCTION_NAME}('
                f'{_quoted(property_name)}, {_quoted(label_id)}, '
                f'attribute({_quoted(feature_field)}), '
                f'{_quoted(layer_id)})'
            )
            properties.setProperty(
                enum_value,
                QgsProperty.fromExpression(expression),
            )

