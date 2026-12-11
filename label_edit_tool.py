"""
Інтерактивний інструмент редагування підписів на полотні.

Реалізує сітку 3x3 навколо підпису:
- Регіон 5 (центр): переміщення підпису (курсор долоня)
- Регіони 1, 3, 7, 9 (кути): обертання підпису (курсор кругова стрілка)
- Регіони 2, 4, 6, 8 (реберна): зміна розміру шрифту (курсори розтягування)

Зміни зберігаються в центральній сховищі `topo_ua_individual_labels`
через існуючий LabelOverrideManager (DDP). Нормативний QML не змінюється.
"""

import math

from qgis.core import (
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsMapTool
from qgis.PyQt.QtCore import Qt, QPoint
from qgis.PyQt.QtGui import QCursor


class LabelEditMapTool(QgsMapTool):
    """QgsMapTool для інтерактивного редагування підпису через сітку 3x3."""

    # Курсори за регіонами сітки
    CURSOR_CENTER = Qt.CursorShape.OpenHandCursor
    CURSOR_CENTER_DRAG = Qt.CursorShape.ClosedHandCursor
    CURSOR_CORNER = Qt.CursorShape.SizeAllCursor
    CURSOR_EDGE_H = Qt.CursorShape.SizeHorCursor
    CURSOR_EDGE_V = Qt.CursorShape.SizeVerCursor

    # Регіони сітки (1..3 верхній рядок, 4..6 середній, 7..9 нижній)
    REGION_CENTER = 5
    REGION_CORNERS = frozenset((1, 3, 7, 9))
    REGION_EDGES_V = frozenset((2, 8))
    REGION_EDGES_H = frozenset((4, 6))

    def __init__(self, canvas, plugin):
        super().__init__(canvas)
        self.canvas = canvas
        self.plugin = plugin

        self._active = False
        self._layer = None
        self._feature_id = None
        self._label_id = None

        # Поточні значення параметрів підпису
        self._position = None      # QgsPointXY
        self._rotation = None      # float | None
        self._font_size = None     # float | None

        # Сітка 3x3 у координатах мапи
        self._grid_rects = {}      # int -> QgsRectangle
        self._center = None        # QgsPointXY

        # Стан перетягування
        self._drag_active = False
        self._drag_region = 0
        self._drag_start_map = None      # QgsPointXY
        self._drag_start_position = None # QgsPointXY
        self._drag_start_rotation = None # float | None
        self._drag_start_font_size = None # float | None
        self._drag_start_angle = None    # float | None (курсор відносно центру)

        # Підписка на зміну інструменту мапи (деактивація при переключенні)
        self._canvas = canvas

    # ------------------------------------------------------------------
    # Життєвий цикл інструменту
    # ------------------------------------------------------------------

    def activate(self):
        self._active = True
        self._mouse_tracking_was_enabled = self.canvas.hasMouseTracking()
        self.canvas.setMouseTracking(True)
        viewport = self.canvas.viewport() if hasattr(self.canvas, 'viewport') else None
        if viewport is not None:
            self._viewport_mouse_tracking_was_enabled = viewport.hasMouseTracking()
            viewport.setMouseTracking(True)
        self._update_cursor()

    def deactivate(self):
        self._active = False
        self._end_drag()
        self._layer = None
        self._feature_id = None
        self._label_id = None
        self._grid_rects = {}
        self._center = None
        self._position = None
        self._rotation = None
        self._font_size = None
        try:
            self.canvas.setMouseTracking(getattr(
                self, '_mouse_tracking_was_enabled', False))
        except AttributeError:
            pass
        viewport = self.canvas.viewport() if hasattr(self.canvas, 'viewport') else None
        if viewport is not None:
            try:
                viewport.setMouseTracking(getattr(
                    self, '_viewport_mouse_tracking_was_enabled', False))
            except AttributeError:
                pass
        self.canvas.unsetCursor()

    # ------------------------------------------------------------------
    # Публічний API
    # ------------------------------------------------------------------

    def set_label_context(self, layer, feature_id, label_id, label_geometry):
        """Встановлює контекст редагування для конкретного підпису."""
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return False

        self._layer = layer
        self._feature_id = feature_id
        self._label_id = label_id

        from .label_storage import LabelStorage
        storage = LabelStorage(layer)
        record = storage.get_record(feature_id, label_id)

        if record is not None:
            self._position = record['point']
            self._rotation = record['rotation_deg']
            self._font_size = record['font_size_mm']
        else:
            self._position = self._position_from_geometry(label_geometry)
            self._rotation = None
            self._font_size = None

        if self._position is None:
            self._layer = None
            self._feature_id = None
            self._label_id = None
            return False

        self._center = QgsPointXY(self._position.x(), self._position.y())
        self._build_grid()
        return True

    def _position_from_geometry(self, label_geometry):
        """Отримує точку позиції з QgsLabelPosition.labelGeometry."""
        if label_geometry is None or label_geometry.isNull():
            return None
        geom_type = QgsWkbTypes.flatType(label_geometry.wkbType())
        if geom_type == QgsWkbTypes.Point:
            return label_geometry.asPoint()
        centroid = label_geometry.centroid()
        if centroid is not None and not centroid.isNull():
            return centroid.asPoint()
        return None

    # ------------------------------------------------------------------
    # Сітка 3x3
    # ------------------------------------------------------------------

    def _build_grid(self):
        """Будує сітку 3x3 навколо центру підпису."""
        if self._center is None:
            return

        size = self._font_size if self._font_size else 3.0
        cell = max(size * 2.0, 6.0)  # комірка не менше 6 одиниць мапи

        cx = self._center.x()
        cy = self._center.y()

        self._grid_rects = {
            1: QgsRectangle(cx - 2 * cell, cy + cell, cx - cell, cy + 2 * cell),
            2: QgsRectangle(cx - cell, cy + cell, cx + cell, cy + 2 * cell),
            3: QgsRectangle(cx + cell, cy + cell, cx + 2 * cell, cy + 2 * cell),
            4: QgsRectangle(cx - 2 * cell, cy - cell, cx - cell, cy + cell),
            5: QgsRectangle(cx - cell, cy - cell, cx + cell, cy + cell),
            6: QgsRectangle(cx + cell, cy - cell, cx + 2 * cell, cy + cell),
            7: QgsRectangle(cx - 2 * cell, cy - 2 * cell, cx - cell, cy - cell),
            8: QgsRectangle(cx - cell, cy - 2 * cell, cx + cell, cy - cell),
            9: QgsRectangle(cx + cell, cy - 2 * cell, cx + 2 * cell, cy - cell),
        }

    # ------------------------------------------------------------------
    # Події миші
    # ------------------------------------------------------------------

    def canvasMoveEvent(self, event):
        if not self._active or self._layer is None:
            return

        map_point = self.canvas.mapToMapCoordinates(event.pos())

        if self._drag_active:
            self._handle_drag(map_point)
        else:
            region = self._region_at(map_point)
            self._update_cursor_for_region(region)

    def canvasPressEvent(self, event):
        if not self._active or self._layer is None:
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        map_point = self.canvas.mapToMapCoordinates(event.pos())
        region = self._region_at(map_point)
        if region == 0:
            return

        self._drag_active = True
        self._drag_region = region
        self._drag_start_map = QgsPointXY(map_point.x(), map_point.y())
        self._drag_start_position = (
            QgsPointXY(self._position.x(), self._position.y())
            if self._position is not None else None
        )
        self._drag_start_rotation = self._rotation
        self._drag_start_font_size = self._font_size

        if self._center is not None:
            dx = map_point.x() - self._center.x()
            dy = map_point.y() - self._center.y()
            self._drag_start_angle = math.degrees(math.atan2(-dy, dx))

        self._set_cursor_for_region(region, dragging=True)

    def canvasReleaseEvent(self, event):
        if not self._active or not self._drag_active:
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        self._commit_drag()
        self._end_drag()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._end_drag()
            if self.plugin is not None:
                self.plugin.stop_label_edit()

    # ------------------------------------------------------------------
    # Регіони сітки
    # ------------------------------------------------------------------

    def _region_at(self, map_point):
        """Номер регіону (1-9) для точки в координатах мапи, або 0."""
        for region, rect in self._grid_rects.items():
            if rect.contains(map_point.x(), map_point.y()):
                return region
        return 0

    def _update_cursor_for_region(self, region):
        if region == self.REGION_CENTER:
            self.canvas.setCursor(QCursor(self.CURSOR_CENTER))
        elif region in self.REGION_CORNERS:
            self.canvas.setCursor(QCursor(self.CURSOR_CORNER))
        elif region in self.REGION_EDGES_V:
            self.canvas.setCursor(QCursor(self.CURSOR_EDGE_V))
        elif region in self.REGION_EDGES_H:
            self.canvas.setCursor(QCursor(self.CURSOR_EDGE_H))
        else:
            self.canvas.unsetCursor()

    def _set_cursor_for_region(self, region, dragging=False):
        if dragging and region == self.REGION_CENTER:
            self.canvas.setCursor(QCursor(self.CURSOR_CENTER_DRAG))
        else:
            self._update_cursor_for_region(region)

    def _update_cursor(self):
        """Оновлює курсор для поточної позиції миші (викликається при активації/переміщенні)."""
        if not self._active or self._layer is None or self.canvas is None:
            return
        pos = self.canvas.cursor().pos()
        map_point = self.canvas.mapToMapCoordinates(
            self.canvas.mapFromGlobal(pos))
        region = self._region_at(map_point)
        self._update_cursor_for_region(region)

    # ------------------------------------------------------------------
    # Обробка перетягування
    # ------------------------------------------------------------------

    def _handle_drag(self, map_point):
        if self._drag_region == self.REGION_CENTER:
            self._drag_move(map_point)
        elif self._drag_region in self.REGION_CORNERS:
            self._drag_rotate(map_point)
        elif self._drag_region in self.REGION_EDGES_V or self._drag_region in self.REGION_EDGES_H:
            self._drag_scale(map_point)

    def _drag_move(self, map_point):
        if self._drag_start_position is None:
            return
        dx = map_point.x() - self._drag_start_map.x()
        dy = map_point.y() - self._drag_start_map.y()
        self._position = QgsPointXY(
            self._drag_start_position.x() + dx,
            self._drag_start_position.y() + dy,
        )
        self._apply_preview(point=self._position)

    def _drag_rotate(self, map_point):
        if self._center is None or self._drag_start_angle is None:
            return
        dx = map_point.x() - self._center.x()
        dy = map_point.y() - self._center.y()
        angle = math.degrees(math.atan2(-dy, dx))
        delta = angle - self._drag_start_angle
        base = self._drag_start_rotation if self._drag_start_rotation is not None else 0.0
        self._rotation = (base + delta) % 360.0
        self._apply_preview(rotation=self._rotation)

    def _drag_scale(self, map_point):
        if self._center is None or self._drag_start_font_size is None:
            return
        cx = self._center.x()
        cy = self._center.y()
        dist0 = math.hypot(
            self._drag_start_map.x() - cx, self._drag_start_map.y() - cy
        )
        dist1 = math.hypot(map_point.x() - cx, map_point.y() - cy)
        if dist0 == 0:
            return
        factor = dist1 / dist0
        new_size = self._drag_start_font_size * factor
        new_size = max(0.5, min(100.0, new_size))
        self._font_size = new_size
        self._apply_preview(font_size=self._font_size)

    # ------------------------------------------------------------------
    # Превью та коміт
    # ------------------------------------------------------------------

    def _apply_preview(self, point=None, rotation=None, font_size=None):
        """Оновлює DDP-кеш для превью без запису в БД."""
        record = {
            'point': self._position if point is None else point,
            'rotation_deg': self._rotation if rotation is None else rotation,
            'font_size_mm': self._font_size if font_size is None else font_size,
        }

        if self.plugin is not None and self.plugin.label_override_manager is not None:
            self.plugin.label_override_manager.record_changed(
                self._layer, self._feature_id, self._label_id, record
            )

        if self._layer is not None:
            self._layer.triggerRepaint()
        if self.canvas is not None:
            self.canvas.refresh()

    def _commit_drag(self):
        """Зберігає результати перетягування в сховищі."""
        if self._layer is None:
            return

        from .label_storage import LabelStorage

        storage = LabelStorage(self._layer)
        try:
            existing = storage.get_record(self._feature_id, self._label_id)
            if existing is not None:
                storage.update_record(
                    self._feature_id,
                    self._label_id,
                    point=self._position,
                    rotation_deg=self._rotation,
                    font_size_mm=self._font_size,
                )
            else:
                storage.create_record(
                    self._feature_id,
                    self._label_id,
                    point=self._position,
                    rotation_deg=self._rotation,
                    font_size_mm=self._font_size,
                )
        except Exception:
            pass

        self.plugin.label_override_manager.record_changed(
            self._layer,
            self._feature_id,
            self._label_id,
            {
                'point': self._position,
                'rotation_deg': self._rotation,
                'font_size_mm': self._font_size,
            },
        )
        if self._layer is not None:
            self._layer.triggerRepaint()
        if self.canvas is not None:
            self.canvas.refresh()

    def _end_drag(self):
        self._drag_active = False
        self._drag_region = 0
        self._drag_start_map = None
        self._drag_start_position = None
        self._drag_start_rotation = None
        self._drag_start_font_size = None
        self._drag_start_angle = None
        self._update_cursor_for_region(0)
