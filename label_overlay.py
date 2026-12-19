"""
Графічний оверлей для візуалізації та переміщення індивідуальних підписів на полотні.

Етап 1:
- Відображає орієнтовані рамки навколо індивідуальних підписів виділених об'єктів
  за фактичними результатами рендерингу (QgsLabelingResults) та записами у
  таблиці `topo_ua_individual_labels`.
Етап 2:
- Переміщення індивідуалізованого підпису шляхом перетягування його рамки мишею
  з прев'ю в реальному часі та збереженням лише координат у `topo_ua_individual_labels`.
Етап 3:
- Масштабування індивідуалізованого підпису коліщатком миші над його рамкою
  зі збереженням лише розміру шрифту у `topo_ua_individual_labels`.
Етап 4:
- Поворот індивідуалізованого підпису перетягуванням будь-якого з чотирьох
  вершинних квадратиків рамки навколо її центра зі збереженням лише кута
  повороту у `topo_ua_individual_labels`.
- Не відкриває діалоги, не створює порожніх записів у GPKG та не змінює активний
  інструмент QGIS.
"""

import math

from qgis.PyQt.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
from qgis.PyQt.QtGui import (
    QColor,
    QCursor,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.core import (
    Qgis,
    QgsMessageLog,
    QgsPointXY,
    QgsProject,
    QgsRuleBasedLabeling,
    QgsVectorLayer,
)
from qgis.gui import QgsMapCanvasItem, QgsMapTool

from .label_storage import LabelStorage, LabelStorageError


class LabelFrameCanvasItem(QgsMapCanvasItem):
    """Графічна рамка одного індивідуального підпису на полотні карти."""

    _BORDER_COLOR = QColor(0, 102, 230, 235)
    _FILL_COLOR = QColor(0, 114, 255, 24)
    _MARKER_FILL = QColor(255, 255, 255, 240)
    _MARKER_SIZE_PX = 5.0
    _CORNER_HIT_RADIUS_PX = 6.0
    _BBOX_MARGIN_PX = 8.0

    def __init__(
        self,
        canvas,
        layer_id,
        feature_id,
        label_id,
        corners_map,
        rotation_deg=0.0,
    ):
        super().__init__(canvas)
        self._canvas = canvas
        self.layer_id = layer_id
        self.feature_id = feature_id
        self.label_id = label_id
        self._corners_map = [QgsPointXY(pt) for pt in corners_map[:4]]
        self._rotation_deg = float(rotation_deg) % 360.0
        self._corners_local = []
        self._bounding_rect = QRectF()
        self.setZValue(1000.0)
        self.updatePosition()

    def corners_map(self):
        return [QgsPointXY(pt) for pt in self._corners_map]

    def rotation_deg(self):
        return self._rotation_deg

    def set_geometry(self, corners_map, rotation_deg=None):
        self._corners_map = [QgsPointXY(pt) for pt in corners_map[:4]]
        if rotation_deg is not None:
            self._rotation_deg = float(rotation_deg) % 360.0
        self.updatePosition()
        self.update()

    def set_corners(self, corners_map):
        self.set_geometry(corners_map)

    def corner_at_scene_point(self, scene_point):
        if len(self._corners_local) < 4:
            return None
        local_pt = self.mapFromScene(scene_point)
        best_idx = None
        best_dist = self._CORNER_HIT_RADIUS_PX
        for idx, corner in enumerate(self._corners_local):
            dist = math.hypot(
                local_pt.x() - corner.x(),
                local_pt.y() - corner.y(),
            )
            if dist <= best_dist:
                best_dist = dist
                best_idx = idx
        return best_idx

    def contains_scene_point(self, scene_point):
        if len(self._corners_local) < 4:
            return False
        local_pt = self.mapFromScene(scene_point)
        return QPolygonF(self._corners_local).containsPoint(
            local_pt, Qt.FillRule.OddEvenFill
        )

    def anchor_map(self, rotation_deg_override=None):
        """Обчислює якірну точку PositionX/Y (нижній лівий кут до повороту)."""
        if len(self._corners_map) < 4:
            return None
        cx = sum(pt.x() for pt in self._corners_map) / 4.0
        cy = sum(pt.y() for pt in self._corners_map) / 4.0
        width = math.hypot(
            self._corners_map[1].x() - self._corners_map[0].x(),
            self._corners_map[1].y() - self._corners_map[0].y(),
        )
        height = math.hypot(
            self._corners_map[3].x() - self._corners_map[0].x(),
            self._corners_map[3].y() - self._corners_map[0].y(),
        )
        angle_deg = (
            float(rotation_deg_override)
            if rotation_deg_override is not None
            else self._rotation_deg
        )
        rad = math.radians(angle_deg)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        # Поворот за годинниковою стрілкою у площині карти (+Y вгору):
        # u = (cos_a, -sin_a), v = (sin_a, cos_a)
        ax = cx - 0.5 * width * cos_a - 0.5 * height * sin_a
        ay = cy + 0.5 * width * sin_a - 0.5 * height * cos_a
        return QgsPointXY(ax, ay)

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
    """Керує відображенням та переміщенням рамок індивідуальних підписів."""

    _DRAG_THRESHOLD_PX = 2.0
    _PREVIEW_INTERVAL_MS = 45
    _WHEEL_COMMIT_DELAY_MS = 220
    _WHEEL_STEP_MM = 0.10
    _WHEEL_FINE_STEP_MM = 0.05
    _MIN_FONT_SIZE_MM = 0.2
    _MAX_FONT_SIZE_MM = 100.0

    def __init__(self, canvas, plugin):
        super().__init__(canvas)
        self._canvas = canvas
        self._plugin = plugin
        self._items = {}
        self._drag_state = None
        self._pending_wheel = None
        self._hover_cursor_active = False
        self._rotate_cursor = self._create_rotate_cursor()
        self._viewport_filter_installed = False
        self._canvas_filter_installed = False
        self._mouse_tracking_was_enabled = False
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._request_sync_render)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(self._PREVIEW_INTERVAL_MS)
        self._preview_timer.timeout.connect(self._flush_preview_repaint)

        self._wheel_commit_timer = QTimer(self)
        self._wheel_commit_timer.setSingleShot(True)
        self._wheel_commit_timer.setInterval(self._WHEEL_COMMIT_DELAY_MS)
        self._wheel_commit_timer.timeout.connect(self._commit_pending_wheel)

        if self._canvas is not None:
            self._canvas.installEventFilter(self)
            self._canvas_filter_installed = True

            viewport = (
                self._canvas.viewport()
                if hasattr(self._canvas, 'viewport')
                else None
            )
            if viewport is not None:
                self._mouse_tracking_was_enabled = viewport.hasMouseTracking()
                viewport.setMouseTracking(True)
                viewport.installEventFilter(self)
                self._viewport_filter_installed = True

            self._canvas.selectionChanged.connect(self._schedule_sync_render)
            self._canvas.mapCanvasRefreshed.connect(self.sync_selection_frames)

        project = QgsProject.instance()
        project.layersWillBeRemoved.connect(self._on_layers_removed)
        project.cleared.connect(self.clear_frames)
        project.layerWasAdded.connect(self._schedule_sync_render)
        project.readProject.connect(self._schedule_sync_render)

        self._schedule_sync_render()

    def _schedule_sync_render(self, *args):
        """Coalesce startup, selection, and layer changes into one render."""
        if self._canvas is None or self._sync_timer.isActive():
            return
        self._sync_timer.start(0)

    def _request_sync_render(self):
        """Request one render; mapCanvasRefreshed performs the synchronization."""
        if self._canvas is not None:
            self._canvas.refresh()

    def eventFilter(self, obj, event):
        if self._canvas is None:
            return False

        etype = event.type()
        if obj is self._canvas:
            if (
                etype == QEvent.Type.KeyPress
                and self._drag_state is not None
                and event.key() == Qt.Key.Key_Escape
            ):
                self._cancel_drag()
                return True
            return False

        viewport = (
            self._canvas.viewport()
            if hasattr(self._canvas, 'viewport')
            else None
        )
        if obj is not viewport:
            return False

        if (
            etype == QEvent.Type.MouseButtonDblClick
            and event.button() == Qt.MouseButton.LeftButton
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not self._is_edit_map_tool_active()
        ):
            if self._initialize_label_at_viewport_pos(event.position()):
                event.accept()
                return True

        if self._drag_state is not None:
            if etype == QEvent.Type.MouseMove:
                self._on_drag_move(event.position())
                return True
            if (
                etype == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._finish_drag(event.position())
                return True
            if (
                etype == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape
            ):
                self._cancel_drag()
                return True
            return False

        if not self._items or self._is_edit_map_tool_active():
            self._clear_hover_cursor()
            return False

        if etype == QEvent.Type.MouseMove:
            hit = self._item_entry_at_viewport_pos(event.position())
            if hit is not None:
                _, _, hit_part = hit
                if hit_part == 'corner':
                    self._set_hover_cursor(self._rotate_cursor)
                else:
                    self._set_hover_cursor(Qt.CursorShape.OpenHandCursor)
                return True
            self._clear_hover_cursor()
            return False

        if etype == QEvent.Type.Leave:
            self._clear_hover_cursor()
            return False

        if (
            etype == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
        ):
            hit = self._item_entry_at_viewport_pos(event.position())
            if hit is not None:
                key, item, hit_part = hit
                if hit_part == 'corner':
                    if self._begin_rotate(key, item, event.position()):
                        return True
                elif self._begin_drag(key, item, event.position()):
                    return True

        if etype == QEvent.Type.Wheel:
            hit = self._item_entry_at_viewport_pos(event.position())
            if hit is not None:
                key, item, _ = hit
                self._handle_wheel_over_item(key, item, event)
                event.accept()
                return True

        return False

    def _initialize_label_at_viewport_pos(self, viewport_pos):
        if self._canvas is None or self._plugin is None:
            return False
        results = self._canvas.labelingResults(False)
        if results is None:
            return False
        map_point = self._viewport_to_map(viewport_pos)
        for position in results.labelsAtPosition(map_point):
            if position.isUnplaced:
                continue
            initialize = getattr(
                self._plugin, '_initialize_individual_label', None)
            if initialize is not None and initialize(position):
                return True
        return False

    @staticmethod
    def _create_rotate_cursor():
        size = 24
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        arc_rect = QRectF(4.5, 4.5, 15.0, 15.0)
        path = QPainterPath()
        path.arcMoveTo(arc_rect, 45.0)
        path.arcTo(arc_rect, 45.0, -270.0)

        end_pt = path.currentPosition()
        ux = math.cos(math.radians(45.0))
        uy = -math.sin(math.radians(45.0))
        nx, ny = -uy, ux
        arrow = QPolygonF([
            QPointF(end_pt.x() + 4.0 * ux, end_pt.y() + 4.0 * uy),
            QPointF(
                end_pt.x() - 1.2 * ux + 2.8 * nx,
                end_pt.y() - 1.2 * uy + 2.8 * ny,
            ),
            QPointF(
                end_pt.x() - 1.2 * ux - 2.8 * nx,
                end_pt.y() - 1.2 * uy - 2.8 * ny,
            ),
        ])

        halo_pen = QPen(
            QColor(255, 255, 255, 235), 3.4, Qt.PenStyle.SolidLine
        )
        halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(halo_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawPolygon(arrow)

        fg_pen = QPen(QColor(20, 20, 20, 245), 1.7, Qt.PenStyle.SolidLine)
        fg_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(fg_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.setBrush(QColor(20, 20, 20, 245))
        painter.drawPolygon(arrow)

        painter.end()
        return QCursor(pixmap, size // 2, size // 2)

    def _is_edit_map_tool_active(self):
        if self._canvas is None:
            return False
        tool = self._canvas.mapTool()
        if tool is None:
            return False
        return bool(tool.flags() & QgsMapTool.Flag.EditTool)

    def _item_entry_at_viewport_pos(self, viewport_pos):
        if self._canvas is None:
            return None
        scene_pos = self._canvas.mapToScene(viewport_pos.toPoint())
        for key, item in reversed(list(self._items.items())):
            if item.corner_at_scene_point(scene_pos) is not None:
                return key, item, 'corner'
            if item.contains_scene_point(scene_pos):
                return key, item, 'body'
        return None

    def _viewport_to_map(self, viewport_pos):
        transform = self._canvas.getCoordinateTransform()
        pt = viewport_pos.toPoint()
        return transform.toMapCoordinates(pt.x(), pt.y())

    def _set_hover_cursor(self, shape):
        viewport = (
            self._canvas.viewport()
            if self._canvas is not None and hasattr(self._canvas, 'viewport')
            else None
        )
        if viewport is not None:
            viewport.setCursor(shape)
            self._hover_cursor_active = True

    def _clear_hover_cursor(self):
        if not self._hover_cursor_active:
            return
        viewport = (
            self._canvas.viewport()
            if self._canvas is not None and hasattr(self._canvas, 'viewport')
            else None
        )
        if viewport is not None:
            viewport.unsetCursor()
        self._hover_cursor_active = False

    def _begin_drag(self, key, item, viewport_pos):
        self._commit_pending_wheel()
        layer_id, feature_pk, label_id, _ = key
        layer = QgsProject.instance().mapLayer(layer_id)
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return False

        try:
            storage = LabelStorage(layer)
            record = (
                storage.get_record(feature_pk, label_id)
                if storage.table_exists()
                else None
            )
        except LabelStorageError:
            return False

        if record is None:
            return False

        start_corners = item.corners_map()
        if len(start_corners) < 4:
            return False

        canvas_crs = self._canvas.mapSettings().destinationCrs()
        storage_crs = QgsProject.instance().crs()

        if record['point'] is not None:
            start_anchor_map = LabelStorage.transform_point(
                record['point'], storage_crs, canvas_crs
            )
        else:
            start_anchor_map = item.anchor_map(record['rotation_deg'])
            if start_anchor_map is None:
                return False

        start_record = {
            'fid': record['fid'],
            'id': record['id'],
            'layer_key': record['layer_key'],
            'feature_id': record['feature_id'],
            'label_id': record['label_id'],
            'point': (
                QgsPointXY(record['point'])
                if record['point'] is not None
                else None
            ),
            'rotation_deg': record['rotation_deg'],
            'font_size_mm': record['font_size_mm'],
        }

        self._drag_state = {
            'mode': 'move',
            'key': key,
            'item': item,
            'layer': layer,
            'feature_pk': feature_pk,
            'label_id': label_id,
            'start_corners': start_corners,
            'start_rotation_deg': item.rotation_deg(),
            'start_mouse_px': QPointF(viewport_pos),
            'start_mouse_map': self._viewport_to_map(viewport_pos),
            'start_anchor_map': start_anchor_map,
            'start_record': start_record,
            'moved': False,
        }
        self._set_hover_cursor(Qt.CursorShape.ClosedHandCursor)
        return True

    def _begin_rotate(self, key, item, viewport_pos):
        self._commit_pending_wheel()
        layer_id, feature_pk, label_id, _ = key
        layer = QgsProject.instance().mapLayer(layer_id)
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return False

        try:
            storage = LabelStorage(layer)
            record = (
                storage.get_record(feature_pk, label_id)
                if storage.table_exists()
                else None
            )
        except LabelStorageError:
            return False

        if record is None:
            return False

        start_corners = item.corners_map()
        if len(start_corners) < 4:
            return False

        start_center_map = QgsPointXY(
            sum(pt.x() for pt in start_corners) / 4.0,
            sum(pt.y() for pt in start_corners) / 4.0,
        )
        scene_center = item.toCanvasCoordinates(start_center_map)
        scene_mouse = self._canvas.mapToScene(viewport_pos.toPoint())
        start_angle_deg = math.degrees(
            math.atan2(
                scene_mouse.y() - scene_center.y(),
                scene_mouse.x() - scene_center.x(),
            )
        )
        start_rotation_deg = (
            float(record['rotation_deg']) % 360.0
            if record['rotation_deg'] is not None
            else item.rotation_deg()
        )
        canvas_crs = self._canvas.mapSettings().destinationCrs()
        storage_crs = QgsProject.instance().crs()
        if record['point'] is not None:
            start_anchor_map = LabelStorage.transform_point(
                record['point'], storage_crs, canvas_crs
            )
        else:
            start_anchor_map = item.anchor_map(start_rotation_deg)
            if start_anchor_map is None:
                return False

        start_record = {
            'fid': record['fid'],
            'id': record['id'],
            'layer_key': record['layer_key'],
            'feature_id': record['feature_id'],
            'label_id': record['label_id'],
            'point': (
                QgsPointXY(record['point'])
                if record['point'] is not None
                else None
            ),
            'rotation_deg': record['rotation_deg'],
            'font_size_mm': record['font_size_mm'],
        }

        self._drag_state = {
            'mode': 'rotate',
            'key': key,
            'item': item,
            'layer': layer,
            'feature_pk': feature_pk,
            'label_id': label_id,
            'start_corners': start_corners,
            'start_center_map': start_center_map,
            'start_angle_deg': start_angle_deg,
            'start_rotation_deg': start_rotation_deg,
            'start_anchor_map': start_anchor_map,
            'start_mouse_px': QPointF(viewport_pos),
            'start_record': start_record,
            'moved': False,
        }
        self._set_hover_cursor(self._rotate_cursor)
        return True

    def _on_drag_move(self, viewport_pos):
        state = self._drag_state
        if state is None:
            return

        if not state['moved']:
            dx_px = viewport_pos.x() - state['start_mouse_px'].x()
            dy_px = viewport_pos.y() - state['start_mouse_px'].y()
            if math.hypot(dx_px, dy_px) < self._DRAG_THRESHOLD_PX:
                return
            state['moved'] = True

        if state.get('mode') == 'rotate':
            self._on_rotate_move(state, viewport_pos)
            return

        cur_map = self._viewport_to_map(viewport_pos)
        dx = cur_map.x() - state['start_mouse_map'].x()
        dy = cur_map.y() - state['start_mouse_map'].y()

        moved_corners = [
            QgsPointXY(pt.x() + dx, pt.y() + dy)
            for pt in state['start_corners']
        ]
        state['item'].set_corners(moved_corners)

        new_anchor_map = QgsPointXY(
            state['start_anchor_map'].x() + dx,
            state['start_anchor_map'].y() + dy,
        )
        self._apply_preview_point(state, new_anchor_map)

    def _on_rotate_move(self, state, viewport_pos):
        delta_deg = self._rotation_delta_deg(state, viewport_pos)
        new_rotation_deg = (state['start_rotation_deg'] + delta_deg) % 360.0
        rotated_corners = self._rotate_corners_cw(
            state['start_corners'], state['start_center_map'], delta_deg
        )
        state['item'].set_geometry(rotated_corners, new_rotation_deg)
        new_anchor_map = self._rotate_corners_cw(
            [state['start_anchor_map']], state['start_center_map'], delta_deg
        )[0]
        self._apply_preview_rotation(state, new_rotation_deg, new_anchor_map)

    def _rotation_delta_deg(self, state, viewport_pos):
        scene_center = state['item'].toCanvasCoordinates(
            state['start_center_map']
        )
        scene_mouse = self._canvas.mapToScene(viewport_pos.toPoint())
        cur_angle = math.degrees(
            math.atan2(
                scene_mouse.y() - scene_center.y(),
                scene_mouse.x() - scene_center.x(),
            )
        )
        return cur_angle - state['start_angle_deg']

    @staticmethod
    def _rotate_corners_cw(corners, center_map, delta_cw_deg):
        rad = math.radians(-delta_cw_deg)
        cos_r = math.cos(rad)
        sin_r = math.sin(rad)
        cx = center_map.x()
        cy = center_map.y()
        rotated = []
        for pt in corners:
            dx = pt.x() - cx
            dy = pt.y() - cy
            rotated.append(
                QgsPointXY(
                    cx + dx * cos_r - dy * sin_r,
                    cy + dx * sin_r + dy * cos_r,
                )
            )
        return rotated

    def _apply_preview_rotation(self, state, rotation_deg, anchor_map):
        manager = getattr(self._plugin, 'label_override_manager', None)
        if manager is None:
            return

        canvas_crs = self._canvas.mapSettings().destinationCrs()
        storage_crs = QgsProject.instance().crs()
        preview_point = LabelStorage.transform_point(
            anchor_map, canvas_crs, storage_crs
        )

        preview_record = dict(state['start_record'])
        preview_record['rotation_deg'] = rotation_deg
        preview_record['point'] = preview_point
        try:
            manager.record_changed(
                state['layer'],
                state['feature_pk'],
                state['label_id'],
                preview_record,
            )
        except (TypeError, ValueError):
            return

        if not self._canvas.isDrawing():
            self._preview_timer.stop()
            state['layer'].triggerRepaint()
        elif not self._preview_timer.isActive():
            self._preview_timer.start()

    def _apply_preview_point(self, state, anchor_map):
        manager = getattr(self._plugin, 'label_override_manager', None)
        if manager is None:
            return

        canvas_crs = self._canvas.mapSettings().destinationCrs()
        storage_crs = QgsProject.instance().crs()
        preview_point = LabelStorage.transform_point(
            anchor_map, canvas_crs, storage_crs
        )

        preview_record = dict(state['start_record'])
        preview_record['point'] = preview_point
        try:
            manager.record_changed(
                state['layer'],
                state['feature_pk'],
                state['label_id'],
                preview_record,
            )
        except (TypeError, ValueError):
            return

        if not self._canvas.isDrawing():
            self._preview_timer.stop()
            state['layer'].triggerRepaint()
        elif not self._preview_timer.isActive():
            self._preview_timer.start()

    def _flush_preview_repaint(self):
        if self._canvas is None:
            return
        state = self._drag_state
        if state is not None:
            layer = state['layer']
        elif self._pending_wheel is not None:
            layer = self._pending_wheel['layer']
        else:
            return
        if isinstance(layer, QgsVectorLayer) and layer.isValid():
            layer.triggerRepaint()

    def _handle_wheel_over_item(self, key, item, event):
        delta = event.angleDelta().y()
        modifiers = event.modifiers()
        if delta == 0 and (modifiers & Qt.KeyboardModifier.ShiftModifier):
            delta = event.angleDelta().x()
        if delta == 0:
            return

        if (
            self._pending_wheel is not None
            and self._pending_wheel['key'] != key
        ):
            self._commit_pending_wheel()

        state = self._pending_wheel
        if state is None:
            state = self._start_wheel_state(key, item)
            if state is None:
                return
            self._pending_wheel = state

        steps = delta / 120.0
        step_mm = (
            self._WHEEL_FINE_STEP_MM
            if (modifiers & Qt.KeyboardModifier.ShiftModifier)
            else self._WHEEL_STEP_MM
        )
        old_size = state['current_size_mm']
        new_size = max(
            self._MIN_FONT_SIZE_MM,
            min(
                self._MAX_FONT_SIZE_MM,
                round(old_size + steps * step_mm, 2),
            ),
        )
        if new_size == old_size:
            return

        state['current_size_mm'] = new_size
        self._scale_item_corners(item, old_size, new_size, state['origin_map'])
        self._apply_preview_font_size(state, new_size)
        self._wheel_commit_timer.start()

    def _start_wheel_state(self, key, item):
        layer_id, feature_pk, label_id, _ = key
        layer = QgsProject.instance().mapLayer(layer_id)
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return None

        try:
            storage = LabelStorage(layer)
            record = (
                storage.get_record(feature_pk, label_id)
                if storage.table_exists()
                else None
            )
        except LabelStorageError:
            return None

        if record is None:
            return None

        start_size = (
            float(record['font_size_mm'])
            if record['font_size_mm'] is not None
            else self._resolve_normative_font_size_mm(layer, label_id)
        )
        if start_size is None or start_size <= 0:
            return None

        corners = item.corners_map()
        if len(corners) < 4:
            return None

        canvas_crs = self._canvas.mapSettings().destinationCrs()
        storage_crs = QgsProject.instance().crs()
        if record['point'] is not None:
            origin_map = LabelStorage.transform_point(
                record['point'], storage_crs, canvas_crs
            )
        else:
            origin_map = QgsPointXY(
                sum(pt.x() for pt in corners) / 4.0,
                sum(pt.y() for pt in corners) / 4.0,
            )

        start_record = {
            'fid': record['fid'],
            'id': record['id'],
            'layer_key': record['layer_key'],
            'feature_id': record['feature_id'],
            'label_id': record['label_id'],
            'point': (
                QgsPointXY(record['point'])
                if record['point'] is not None
                else None
            ),
            'rotation_deg': record['rotation_deg'],
            'font_size_mm': record['font_size_mm'],
        }

        return {
            'key': key,
            'item': item,
            'layer': layer,
            'feature_pk': feature_pk,
            'label_id': label_id,
            'origin_map': origin_map,
            'start_size_mm': start_size,
            'current_size_mm': start_size,
            'start_corners': corners,
            'start_rotation_deg': item.rotation_deg(),
            'start_record': start_record,
        }

    def _resolve_normative_font_size_mm(self, layer, label_id):
        labeling = layer.labeling()
        settings = None
        if labeling is not None:
            if isinstance(labeling, QgsRuleBasedLabeling):
                settings = self._find_rule_settings(
                    labeling.rootRule(), label_id
                )
            else:
                settings = labeling.settings()
        if settings is not None:
            fmt = settings.format()
            if (
                fmt.sizeUnit() == Qgis.RenderUnit.Millimeters
                and fmt.size() > 0
            ):
                return float(fmt.size())
        return 3.0

    @classmethod
    def _find_rule_settings(cls, rule, label_id):
        if rule is None:
            return None
        if rule.ruleKey() == label_id and rule.settings() is not None:
            return rule.settings()
        for child in rule.children():
            found = cls._find_rule_settings(child, label_id)
            if found is not None:
                return found
        return None

    @staticmethod
    def _scale_item_corners(item, old_size, new_size, origin_map):
        if old_size <= 0 or origin_map is None:
            return
        factor = new_size / old_size
        corners = item.corners_map()
        if len(corners) < 4:
            return
        ox = origin_map.x()
        oy = origin_map.y()
        scaled = [
            QgsPointXY(ox + (pt.x() - ox) * factor, oy + (pt.y() - oy) * factor)
            for pt in corners
        ]
        item.set_corners(scaled)

    def _apply_preview_font_size(self, state, font_size_mm):
        manager = getattr(self._plugin, 'label_override_manager', None)
        if manager is None:
            return

        preview_record = dict(state['start_record'])
        preview_record['font_size_mm'] = font_size_mm
        try:
            manager.record_changed(
                state['layer'],
                state['feature_pk'],
                state['label_id'],
                preview_record,
            )
        except (TypeError, ValueError):
            return

        if not self._canvas.isDrawing():
            self._preview_timer.stop()
            state['layer'].triggerRepaint()
        elif not self._preview_timer.isActive():
            self._preview_timer.start()

    def _commit_pending_wheel(self):
        self._wheel_commit_timer.stop()
        state = self._pending_wheel
        self._pending_wheel = None
        if state is None:
            return

        new_size = state['current_size_mm']
        if (
            state['start_record']['font_size_mm'] is not None
            and new_size == float(state['start_record']['font_size_mm'])
        ) or (
            state['start_record']['font_size_mm'] is None
            and new_size == state['start_size_mm']
        ):
            return

        layer = state['layer']
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return

        try:
            storage = LabelStorage(layer)
            saved_record = storage.update_record(
                state['feature_pk'],
                state['label_id'],
                font_size_mm=new_size,
            )
        except Exception as error:
            QgsMessageLog.logMessage(
                f'Не вдалося зберегти розмір шрифту підпису: {error}',
                'topo_ua',
                Qgis.MessageLevel.Warning,
            )
            self._rollback_drag_state(state)
            QMessageBox.warning(
                self._plugin.iface.mainWindow()
                if self._plugin is not None and hasattr(self._plugin, 'iface')
                else None,
                'Індивідуальний підпис',
                f'Не вдалося зберегти розмір шрифту підпису:\n{error}',
            )
            return

        manager = getattr(self._plugin, 'label_override_manager', None)
        if manager is not None and saved_record is not None:
            try:
                manager.record_changed(
                    layer,
                    state['feature_pk'],
                    state['label_id'],
                    saved_record,
                )
            except (TypeError, ValueError):
                pass

        layer.triggerRepaint()
        if self._canvas is not None:
            self._canvas.refresh()

    def _finish_rotate(self, state, viewport_pos):
        delta_deg = self._rotation_delta_deg(state, viewport_pos)
        new_rotation_deg = round(
            (state['start_rotation_deg'] + delta_deg) % 360.0, 2
        )
        applied_delta_deg = (
            (new_rotation_deg - state['start_rotation_deg'] + 180.0) % 360.0
            - 180.0
        )
        if (
            state['start_record']['rotation_deg'] is not None
            and state['start_record']['point'] is not None
        ):
            orig = float(state['start_record']['rotation_deg']) % 360.0
            diff = abs((new_rotation_deg - orig + 180.0) % 360.0 - 180.0)
            if diff < 1e-4:
                self._rollback_drag_state(state)
                return

        layer = state['layer']
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return

        new_anchor_map = self._rotate_corners_cw(
            [state['start_anchor_map']],
            state['start_center_map'],
            applied_delta_deg,
        )[0]
        canvas_crs = self._canvas.mapSettings().destinationCrs()
        point_for_storage = LabelStorage.transform_point(
            new_anchor_map, canvas_crs, layer.crs()
        )

        try:
            storage = LabelStorage(layer)
            saved_record = storage.update_record(
                state['feature_pk'],
                state['label_id'],
                point=point_for_storage,
                rotation_deg=new_rotation_deg,
            )
        except Exception as error:
            QgsMessageLog.logMessage(
                f'Не вдалося зберегти кут повороту підпису: {error}',
                'topo_ua',
                Qgis.MessageLevel.Warning,
            )
            self._rollback_drag_state(state)
            QMessageBox.warning(
                self._plugin.iface.mainWindow()
                if self._plugin is not None and hasattr(self._plugin, 'iface')
                else None,
                'Індивідуальний підпис',
                f'Не вдалося зберегти кут повороту підпису:\n{error}',
            )
            return

        rotated_corners = self._rotate_corners_cw(
            state['start_corners'],
            state['start_center_map'],
            applied_delta_deg,
        )
        state['item'].set_geometry(rotated_corners, new_rotation_deg)

        manager = getattr(self._plugin, 'label_override_manager', None)
        if manager is not None and saved_record is not None:
            try:
                manager.record_changed(
                    layer,
                    state['feature_pk'],
                    state['label_id'],
                    saved_record,
                )
            except (TypeError, ValueError):
                pass

        layer.triggerRepaint()
        if self._canvas is not None:
            self._canvas.refresh()

    def _finish_drag(self, viewport_pos):
        self._preview_timer.stop()
        state = self._drag_state
        self._drag_state = None

        if state is None:
            self._clear_hover_cursor()
            return

        item = self._items.get(state['key'])
        if item is not None:
            scene_pos = self._canvas.mapToScene(viewport_pos.toPoint())
            if item.corner_at_scene_point(scene_pos) is not None:
                self._set_hover_cursor(self._rotate_cursor)
            elif item.contains_scene_point(scene_pos):
                self._set_hover_cursor(Qt.CursorShape.OpenHandCursor)
            else:
                self._clear_hover_cursor()
        else:
            self._clear_hover_cursor()

        if not state['moved']:
            return

        if state.get('mode') == 'rotate':
            self._finish_rotate(state, viewport_pos)
            return

        cur_map = self._viewport_to_map(viewport_pos)
        dx = cur_map.x() - state['start_mouse_map'].x()
        dy = cur_map.y() - state['start_mouse_map'].y()
        if dx == 0.0 and dy == 0.0:
            self._rollback_drag_state(state)
            return

        new_anchor_map = QgsPointXY(
            state['start_anchor_map'].x() + dx,
            state['start_anchor_map'].y() + dy,
        )
        layer = state['layer']
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return

        canvas_crs = self._canvas.mapSettings().destinationCrs()
        point_for_storage = LabelStorage.transform_point(
            new_anchor_map, canvas_crs, layer.crs()
        )

        try:
            storage = LabelStorage(layer)
            saved_record = storage.update_record(
                state['feature_pk'],
                state['label_id'],
                point=point_for_storage,
            )
        except Exception as error:
            QgsMessageLog.logMessage(
                f'Не вдалося зберегти нове положення підпису: {error}',
                'topo_ua',
                Qgis.MessageLevel.Warning,
            )
            self._rollback_drag_state(state)
            QMessageBox.warning(
                self._plugin.iface.mainWindow()
                if self._plugin is not None and hasattr(self._plugin, 'iface')
                else None,
                'Індивідуальний підпис',
                f'Не вдалося зберегти положення підпису:\n{error}',
            )
            return

        moved_corners = [
            QgsPointXY(pt.x() + dx, pt.y() + dy)
            for pt in state['start_corners']
        ]
        state['item'].set_corners(moved_corners)

        manager = getattr(self._plugin, 'label_override_manager', None)
        if manager is not None and saved_record is not None:
            try:
                manager.record_changed(
                    layer,
                    state['feature_pk'],
                    state['label_id'],
                    saved_record,
                )
            except (TypeError, ValueError):
                pass

        layer.triggerRepaint()
        if self._canvas is not None:
            self._canvas.refresh()

    def _cancel_drag(self):
        self._preview_timer.stop()
        state = self._drag_state
        self._drag_state = None
        self._clear_hover_cursor()
        if state is not None:
            self._rollback_drag_state(state)

    def _rollback_drag_state(self, state):
        item = state['item']
        if state['key'] in self._items:
            item.set_geometry(
                state['start_corners'],
                state['start_rotation_deg'],
            )
        layer = state['layer']
        manager = getattr(self._plugin, 'label_override_manager', None)
        if (
            manager is not None
            and isinstance(layer, QgsVectorLayer)
            and layer.isValid()
        ):
            try:
                manager.record_changed(
                    layer,
                    state['feature_pk'],
                    state['label_id'],
                    state['start_record'],
                )
            except (TypeError, ValueError):
                pass
            layer.triggerRepaint()
        if self._canvas is not None:
            self._canvas.refresh()

    def sync_selection_frames(self, *args):
        if self._canvas is None:
            return
        if self._drag_state is not None:
            return

        selected_pairs = self._selected_vector_features()
        if not selected_pairs:
            self._commit_pending_wheel()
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
                    for idx, (corners, rot_deg) in enumerate(boxes):
                        key = (layer.id(), feature_pk, label_id, idx)
                        desired[key] = (corners, rot_deg)

        for key in list(self._items.keys()):
            if key not in desired:
                if (
                    self._pending_wheel is not None
                    and self._pending_wheel['key'] == key
                ):
                    self._commit_pending_wheel()
                self._remove_item(key)

        for key, (corners, rot_deg) in desired.items():
            item = self._items.get(key)
            if item is not None:
                item.set_geometry(corners, rot_deg)
            else:
                layer_id, feature_pk, label_id, _ = key
                self._items[key] = LabelFrameCanvasItem(
                    self._canvas,
                    layer_id,
                    feature_pk,
                    label_id,
                    corners,
                    rot_deg,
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
                rot_deg = (-float(getattr(pos, 'rotation', 0.0))) % 360.0
                boxes.append((corners[:4], rot_deg))

        for group_positions in grouped.values():
            if len(group_positions) == 1:
                pos = group_positions[0]
                corners = list(pos.cornerPoints or ())
                if len(corners) >= 4:
                    rot_deg = (-float(getattr(pos, 'rotation', 0.0))) % 360.0
                    boxes.append((corners[:4], rot_deg))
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
        rot_deg = 0.0
        if len(centers) >= 2:
            dx = centers[-1][0] - centers[0][0]
            dy = centers[-1][1] - centers[0][1]
            length = math.hypot(dx, dy)
            if length > 1e-9:
                ux = dx / length
                uy = dy / length
                rot_deg = (-math.degrees(math.atan2(uy, ux))) % 360.0
        vx, vy = -uy, ux

        s_vals = [pt.x() * ux + pt.y() * uy for pt in all_pts]
        t_vals = [pt.x() * vx + pt.y() * vy for pt in all_pts]
        s_min, s_max = min(s_vals), max(s_vals)
        t_min, t_max = min(t_vals), max(t_vals)

        corners = [
            QgsPointXY(s_min * ux + t_min * vx, s_min * uy + t_min * vy),
            QgsPointXY(s_max * ux + t_min * vx, s_max * uy + t_min * vy),
            QgsPointXY(s_max * ux + t_max * vx, s_max * uy + t_max * vy),
            QgsPointXY(s_min * ux + t_max * vx, s_min * uy + t_max * vy),
        ]
        return corners, rot_deg

    def _on_layers_removed(self, layer_ids):
        removed = set(layer_ids)
        if (
            self._pending_wheel is not None
            and self._pending_wheel['key'][0] in removed
        ):
            self._wheel_commit_timer.stop()
            self._pending_wheel = None
        if self._drag_state is not None and self._drag_state['key'][0] in removed:
            self._preview_timer.stop()
            self._drag_state = None
            self._clear_hover_cursor()
        for key in list(self._items.keys()):
            if key[0] in removed:
                self._remove_item(key)

    def _remove_item(self, key):
        item = self._items.pop(key, None)
        if item is None:
            return
        try:
            item._canvas = None
            item.hide()
            scene = item.scene()
            if scene is not None:
                scene.removeItem(item)
        except RuntimeError:
            pass

    def clear_frames(self):
        if self._pending_wheel is not None:
            self._wheel_commit_timer.stop()
            self._pending_wheel = None
        if self._drag_state is not None:
            self._preview_timer.stop()
            self._drag_state = None
            self._clear_hover_cursor()
        for key in list(self._items.keys()):
            self._remove_item(key)

    def cleanup(self):
        self._sync_timer.stop()
        self._preview_timer.stop()
        self._commit_pending_wheel()
        self.clear_frames()
        if self._canvas is not None:
            if self._canvas_filter_installed:
                try:
                    self._canvas.removeEventFilter(self)
                except RuntimeError:
                    pass
                self._canvas_filter_installed = False

            viewport = (
                self._canvas.viewport()
                if hasattr(self._canvas, 'viewport')
                else None
            )
            if viewport is not None:
                if self._viewport_filter_installed:
                    try:
                        viewport.removeEventFilter(self)
                    except RuntimeError:
                        pass
                    self._viewport_filter_installed = False
                try:
                    viewport.setMouseTracking(self._mouse_tracking_was_enabled)
                except RuntimeError:
                    pass

            try:
                self._canvas.selectionChanged.disconnect(
                    self._schedule_sync_render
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
            project.layerWasAdded.disconnect(self._schedule_sync_render)
        except (TypeError, RuntimeError):
            pass
        try:
            project.readProject.disconnect(self._schedule_sync_render)
        except (TypeError, RuntimeError):
            pass
        try:
            project.layersWillBeRemoved.disconnect(self._on_layers_removed)
        except (TypeError, RuntimeError):
            pass
        try:
            project.cleared.disconnect(self.clear_frames)
        except (TypeError, RuntimeError):
            pass
