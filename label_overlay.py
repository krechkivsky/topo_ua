"""
Графічний оверлей для візуалізації рамок індивідуальних підписів на полотні.

Етап 1:
- Відображає орієнтовані рамки навколо індивідуальних підписів виділених об'єктів
  за фактичними результатами рендерингу (QgsLabelingResults) та записами у
  таблиці `topo_ua_individual_labels`.
- Не відкриває діалоги, не створює порожніх записів у GPKG та не змінює активний
  інструмент QGIS.
"""

import math

from qgis.PyQt.QtCore import QObject, QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QColor, QPainter, QPen, QPolygonF
from qgis.core import QgsPointXY, QgsProject, QgsVectorLayer
from qgis.gui import QgsMapCanvasItem

from .label_storage import LabelStorage, LabelStorageError


class LabelFrameCanvasItem(QgsMapCanvasItem):
    """Графічна рамка одного індивідуального підпису на полотні карти."""

    _BORDER_COLOR = QColor(0, 102, 230, 235)
    _FILL_COLOR = QColor(0, 114, 255, 24)
    _MARKER_FILL = QColor(255, 255, 255, 240)
    _MARKER_SIZE_PX = 5.0
    _BBOX_MARGIN_PX = 8.0

    def __init__(self, canvas, layer_id, feature_id, label_id, corners_map):
        super().__init__(canvas)
        self._canvas = canvas
        self.layer_id = layer_id
        self.feature_id = feature_id
        self.label_id = label_id
        self._corners_map = [QgsPointXY(pt) for pt in corners_map[:4]]
        self._corners_local = []
        self._bounding_rect = QRectF()
        self.setZValue(1000.0)
        self.updatePosition()

    def set_corners(self, corners_map):
        self._corners_map = [QgsPointXY(pt) for pt in corners_map[:4]]
        self.updatePosition()
        self.update()

    def updatePosition(self):
        if self._canvas is None or len(self._corners_map) < 4:
            self.prepareGeometryChange()
            self._corners_local = []
            self._bounding_rect = QRectF()
            return

        pts_scene = [self.toCanvasCoordinates(pt) for pt in self._corners_map]
        center_x = sum(pt.x() for pt in pts_scene) / len(pts_scene)
        center_y = sum(pt.y() for pt in pts_scene) / len(pts_scene)
        center = QPointF(center_x, center_y)

        self.prepareGeometryChange()
        self.setPos(center)
        self._corners_local = [pt - center for pt in pts_scene]
        margin = self._BBOX_MARGIN_PX
        self._bounding_rect = (
            QPolygonF(self._corners_local)
            .boundingRect()
            .adjusted(-margin, -margin, margin, margin)
        )

    def boundingRect(self):
        return self._bounding_rect

    def paint(self, painter, option=None, widget=None):
        if painter is None or len(self._corners_local) < 4:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pen = QPen(self._BORDER_COLOR, 1.5, Qt.PenStyle.SolidLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(self._FILL_COLOR)
        painter.drawPolygon(QPolygonF(self._corners_local))

        marker_pen = QPen(self._BORDER_COLOR, 1.2, Qt.PenStyle.SolidLine)
        marker_pen.setCosmetic(True)
        painter.setPen(marker_pen)
        painter.setBrush(self._MARKER_FILL)
        half = self._MARKER_SIZE_PX / 2.0
        for corner in self._corners_local:
            painter.drawRect(
                QRectF(
                    corner.x() - half,
                    corner.y() - half,
                    self._MARKER_SIZE_PX,
                    self._MARKER_SIZE_PX,
                )
            )

        painter.restore()


class LabelOverlayController(QObject):
    """Керує відображенням рамок індивідуальних підписів при зміні вибору."""

    def __init__(self, canvas, plugin):
        super().__init__(canvas)
        self._canvas = canvas
        self._plugin = plugin
        self._items = {}
        self._event_filter_installed = False

        if self._canvas is not None:
            viewport = (
                self._canvas.viewport()
                if hasattr(self._canvas, 'viewport')
                else None
            )
            if viewport is not None:
                viewport.installEventFilter(self)
                self._event_filter_installed = True

            self._canvas.selectionChanged.connect(self.sync_selection_frames)
            self._canvas.mapCanvasRefreshed.connect(self.sync_selection_frames)

        project = QgsProject.instance()
        project.layersWillBeRemoved.connect(self._on_layers_removed)
        project.cleared.connect(self.clear_frames)

        self.sync_selection_frames()

    def eventFilter(self, obj, event):
        # Етап 1: зарезервовано для взаємодії з рамками без підміни QgsMapTool.
        return False

    def sync_selection_frames(self, *args):
        if self._canvas is None:
            return

        selected_pairs = self._selected_vector_features()
        if not selected_pairs:
            self.clear_frames()
            return

        results = self._canvas.labelingResults(False)
        if results is None:
            return

        label_index = self._build_label_index(results)
        desired = {}

        for layer, features in selected_pairs:
            try:
                storage = LabelStorage(layer)
                if not storage.table_exists():
                    continue
            except LabelStorageError:
                continue

            for feature in features:
                try:
                    feature_pk = storage.feature_id_for_feature(feature)
                    records = storage.get_records_for_feature(feature_pk)
                except LabelStorageError:
                    continue

                if not records:
                    continue

                feature_fid = feature.id()
                for record in records:
                    label_id = str(record['label_id'])
                    positions = label_index.get(
                        (layer.id(), feature_fid, label_id)
                    )
                    if not positions:
                        continue

                    boxes = self._boxes_for_label_positions(positions)
                    for idx, corners in enumerate(boxes):
                        key = (layer.id(), feature_pk, label_id, idx)
                        desired[key] = corners

        for key in list(self._items.keys()):
            if key not in desired:
                self._remove_item(key)

        for key, corners in desired.items():
            item = self._items.get(key)
            if item is not None:
                item.set_corners(corners)
            else:
                layer_id, feature_pk, label_id, _ = key
                self._items[key] = LabelFrameCanvasItem(
                    self._canvas,
                    layer_id,
                    feature_pk,
                    label_id,
                    corners,
                )

    def _selected_vector_features(self):
        pairs = []
        for layer in QgsProject.instance().mapLayers().values():
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                continue
            if not layer.labelsEnabled():
                continue
            if layer.name() == LabelStorage.TABLE_NAME:
                continue
            selected = list(layer.selectedFeatures())
            if selected:
                pairs.append((layer, selected))
        return pairs

    @staticmethod
    def _build_label_index(results):
        index = {}
        for position in results.allLabels():
            if position.isUnplaced:
                continue
            provider_id = str(position.providerID or '').strip()
            label_id = provider_id or 'simple'
            key = (position.layerID, position.featureId, label_id)
            index.setdefault(key, []).append(position)
        return index

    @classmethod
    def _boxes_for_label_positions(cls, positions):
        grouped = {}
        standalone = []
        for pos in positions:
            gid = getattr(pos, 'groupedLabelId', 0) or 0
            if gid > 0:
                grouped.setdefault(gid, []).append(pos)
            else:
                standalone.append(pos)

        boxes = []
        for pos in standalone:
            corners = list(pos.cornerPoints or ())
            if len(corners) >= 4:
                boxes.append(corners[:4])

        for group_positions in grouped.values():
            if len(group_positions) == 1:
                corners = list(group_positions[0].cornerPoints or ())
                if len(corners) >= 4:
                    boxes.append(corners[:4])
            else:
                box = cls._oriented_box_for_group(group_positions)
                if box is not None:
                    boxes.append(box)
        return boxes

    @staticmethod
    def _oriented_box_for_group(group_positions):
        all_pts = []
        centers = []
        for pos in group_positions:
            corners = list(pos.cornerPoints or ())
            if len(corners) < 4:
                continue
            all_pts.extend(corners[:4])
            cx = sum(pt.x() for pt in corners[:4]) / 4.0
            cy = sum(pt.y() for pt in corners[:4]) / 4.0
            centers.append((cx, cy))

        if not all_pts:
            return None

        ux, uy = 1.0, 0.0
        if len(centers) >= 2:
            dx = centers[-1][0] - centers[0][0]
            dy = centers[-1][1] - centers[0][1]
            length = math.hypot(dx, dy)
            if length > 1e-9:
                ux = dx / length
                uy = dy / length
        vx, vy = -uy, ux

        s_vals = [pt.x() * ux + pt.y() * uy for pt in all_pts]
        t_vals = [pt.x() * vx + pt.y() * vy for pt in all_pts]
        s_min, s_max = min(s_vals), max(s_vals)
        t_min, t_max = min(t_vals), max(t_vals)

        return [
            QgsPointXY(s_min * ux + t_min * vx, s_min * uy + t_min * vy),
            QgsPointXY(s_max * ux + t_min * vx, s_max * uy + t_min * vy),
            QgsPointXY(s_max * ux + t_max * vx, s_max * uy + t_max * vy),
            QgsPointXY(s_min * ux + t_max * vx, s_min * uy + t_max * vy),
        ]

    def _on_layers_removed(self, layer_ids):
        removed = set(layer_ids)
        for key in list(self._items.keys()):
            if key[0] in removed:
                self._remove_item(key)

    def _remove_item(self, key):
        item = self._items.pop(key, None)
        if item is None:
            return
        try:
            item.hide()
            scene = item.scene()
            if scene is not None:
                scene.removeItem(item)
        except RuntimeError:
            pass

    def clear_frames(self):
        for key in list(self._items.keys()):
            self._remove_item(key)

    def cleanup(self):
        self.clear_frames()
        if self._canvas is not None:
            if self._event_filter_installed:
                viewport = (
                    self._canvas.viewport()
                    if hasattr(self._canvas, 'viewport')
                    else None
                )
                if viewport is not None:
                    try:
                        viewport.removeEventFilter(self)
                    except RuntimeError:
                        pass
                self._event_filter_installed = False
            try:
                self._canvas.selectionChanged.disconnect(
                    self.sync_selection_frames
                )
            except (TypeError, RuntimeError):
                pass
            try:
                self._canvas.mapCanvasRefreshed.disconnect(
                    self.sync_selection_frames
                )
            except (TypeError, RuntimeError):
                pass
            self._canvas = None

        project = QgsProject.instance()
        try:
            project.layersWillBeRemoved.disconnect(self._on_layers_removed)
        except (TypeError, RuntimeError):
            pass
        try:
            project.cleared.disconnect(self.clear_frames)
        except (TypeError, RuntimeError):
            pass
