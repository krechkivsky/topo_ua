from pathlib import Path
from xml.etree import ElementTree

from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.PyQt.QtSvg import QSvgRenderer


DEBUG = True


SECTIONS = [
    ('geodetic_points', 'ГЕОДЕЗИЧНІ ПУНКТИ', 'target.svg'),
    ('buildings', 'БУДІВЛІ, БУДИНКИ ТА ЇХ ЧАСТИНИ', 'building.svg'),
    ('cultural', 'ОБ’ЄКТИ КУЛЬТОВОГО, КУЛЬТУРНОГО ТА СОЦІАЛЬНОГО ПРИЗНАЧЕННЯ', 'landmark.svg'),
    ('industry', 'ОБ’ЄКТИ ПРОМИСЛОВІ, КОМУНАЛЬНІ ТА СІЛЬСЬКОГОСПОДАРСЬКОГО ВИРОБНИЦТВА', 'factory.svg'),
    ('railways', 'ЗАЛІЗНИЦІ ТА ЗАЛІЗНИЧНІ СПОРУДИ', 'railway.svg'),
    ('roads', 'АВТОМОБІЛЬНІ ТА ҐРУНТОВІ ДОРОГИ, СТЕЖКИ', 'road.svg'),
    ('hydrography', 'ГІДРОГРАФІЯ', 'water.svg'),
    ('waterworks', 'ОБ’ЄКТИ ГІДРОТЕХНІЧНІ, ВОДНОГО ТРАНСПОРТУ І ВОДОПОСТАЧАННЯ', 'dam.svg'),
    ('bridges', 'МОСТИ, ШЛЯХОПРОВОДИ ТА ПЕРЕПРАВИ', 'bridge.svg'),
    ('relief', 'РЕЛЬЄФ', 'contours.svg'),
    ('vegetation', 'РОСЛИННІСТЬ', 'tree.svg'),
    ('soils', 'ҐРУНТИ ТА МІКРОФОРМИ ЗЕМНОЇ ПОВЕРХНІ', 'layers.svg'),
    ('marshes', 'БОЛОТА ТА СОЛОНЧАКИ', 'marsh.svg'),
    ('fences', 'ОГОРОЖІ', 'fence.svg'),
    ('borders', 'КОРДОНИ ТА МЕЖІ', 'boundary.svg'),
]


class _SvgPageItem(QtWidgets.QGraphicsItem):
    def __init__(self, renderer):
        super().__init__()
        self.renderer = renderer
        self._bounds = QtCore.QRectF(0, 0, 100, 160)

    def boundingRect(self):
        return self._bounds

    def paint(self, painter, option, widget=None):
        self.renderer.render(painter, self._bounds)


class _SvgHotspotItem(QtWidgets.QGraphicsItem):
    def __init__(self, renderer, element_id):
        super().__init__()
        self.renderer = renderer
        self.element_id = element_id
        element_bounds = renderer.boundsOnElement(element_id)
        element_transform = renderer.transformForElement(element_id)
        self._bounds = element_transform.mapRect(element_bounds)
        self._highlighted = False
        self._mask = QtGui.QImage()
        self._highlight_image = QtGui.QImage()
        self._hit_shape = QtGui.QPainterPath()
        if self._bounds.isEmpty():
            return

        pixels_per_unit = 8
        width = max(1, int(self._bounds.width() * pixels_per_unit + 0.5))
        height = max(1, int(self._bounds.height() * pixels_per_unit + 0.5))
        self._mask = QtGui.QImage(
            width, height, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        self._mask.fill(QtCore.Qt.GlobalColor.transparent)
        mask_painter = QtGui.QPainter(self._mask)
        mask_painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        target = QtCore.QRectF(0, 0, width, height)
        renderer.render(mask_painter, element_id, target)
        mask_painter.end()

        self._highlight_image = self._mask.copy()
        highlight_painter = QtGui.QPainter(self._highlight_image)
        highlight_painter.setCompositionMode(
            QtGui.QPainter.CompositionMode.CompositionMode_SourceIn)
        highlight_painter.fillRect(
            self._highlight_image.rect(), QtGui.QColor(255, 190, 0, 210))
        highlight_painter.end()

        sx = self._bounds.width() / width
        sy = self._bounds.height() / height
        for y in range(height):
            run_start = None
            for x in range(width + 1):
                opaque = (x < width and self._mask.pixelColor(x, y).alpha() > 8)
                if opaque and run_start is None:
                    run_start = x
                elif not opaque and run_start is not None:
                    self._hit_shape.addRect(QtCore.QRectF(
                        self._bounds.left() + run_start * sx,
                        self._bounds.top() + y * sy,
                        (x - run_start) * sx,
                        sy))
                    run_start = None
        self.setAcceptHoverEvents(True)
        self.setZValue(1)

    def boundingRect(self):
        return self._bounds

    def shape(self):
        return self._hit_shape

    def paint(self, painter, option, widget=None):
        if self._highlighted and not self._highlight_image.isNull():
            painter.drawImage(self._bounds, self._highlight_image)

    def hoverEnterEvent(self, event):
        self._highlighted = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._highlighted = False
        self.update()
        super().hoverLeaveEvent(event)


class _SvgGraphicsView(QtWidgets.QGraphicsView):
    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self._user_zoomed = False
        self.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.cursor_callback = None
        self.group_records = []

    def fit_page(self):
        if not self._user_zoomed and self.scene() and not self.scene().sceneRect().isEmpty():
            self.fitInView(self.scene().sceneRect(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_page()

    def wheelEvent(self, event):
        if event.angleDelta().y() == 0:
            super().wheelEvent(event)
            return
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self.scale(factor, factor)
        self._user_zoomed = True
        event.accept()

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        if self.cursor_callback:
            self.cursor_callback(self.mapToScene(event.position().toPoint()))

    def leaveEvent(self, event):
        if self.cursor_callback:
            self.cursor_callback(None)
        super().leaveEvent(event)


class TopoUaDockWidget(QtWidgets.QDockWidget):
    def __init__(self, parent=None):
        super().__init__('Налаштування', parent)
        self.setObjectName('TopoUaDockWidget')
        self.setAllowedAreas(QtCore.Qt.DockWidgetArea.AllDockWidgetAreas)
        self._collapsed = False
        self._active_key = None
        self._expanded_width = 390
        self._collapsed_width = 48
        self._expanded_min_width = 260
        self._expanded_max_width = 16777215
        self._expanded_features = self.features()
        self._svg_debug_records = []
        self._svg_debug_hotspot = None
        self._svg_group_records = []
        self._active_group_id = None
        self._section_title = 'Налаштування'
        self._debug_window = None
        self._debug_label = None

        root = QtWidgets.QWidget(self)
        row = QtWidgets.QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.activity_bar = QtWidgets.QWidget(root)
        self.activity_bar.setFixedWidth(48)
        bar = QtWidgets.QVBoxLayout(self.activity_bar)
        bar.setContentsMargins(4, 4, 4, 4)
        bar.setSpacing(3)
        self._buttons = {}
        self._pages = {}
        icons = Path(__file__).parent / 'images'

        for key, title, icon in SECTIONS:
            button = self._make_button(title, icons / icon)
            bar.addWidget(button, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
            page = QtWidgets.QWidget()
            page_layout = QtWidgets.QVBoxLayout(page)
            if key == 'geodetic_points':
                svg_path = Path(__file__).parent / 'SVG' / '01.01.SVG'
                renderer = QSvgRenderer(str(svg_path), page)
                scene = QtWidgets.QGraphicsScene(page)
                scene.setSceneRect(0, 0, 100, 160)
                scene.addItem(_SvgPageItem(renderer))
                self._svg_debug_records = self._svg_element_records(svg_path, renderer)
                self._svg_group_records = self._svg_group_overlays(
                    svg_path, renderer, scene)
                hotspot_exists = renderer.elementExists('path109')
                if hotspot_exists:
                    hotspot_bounds = renderer.boundsOnElement('path109')
                    if hotspot_bounds.isEmpty():
                        print(f'SVG hotspot path109: file={svg_path.name}, '
                              f'elementExists={hotspot_exists}, boundsOnElement is empty')
                    else:
                        self._svg_debug_hotspot = _SvgHotspotItem(renderer, 'path109')
                        scene.addItem(self._svg_debug_hotspot)
                else:
                    print(f'SVG hotspot path109: file={svg_path.name}, '
                          f'elementExists={hotspot_exists}')
                graphics_view = _SvgGraphicsView(scene, page)
                graphics_view.cursor_callback = self._update_svg_diagnostics
                graphics_view.group_records = self._svg_group_records
                page_layout.setContentsMargins(0, 0, 0, 0)
                page_layout.addWidget(graphics_view)
                graphics_view.fit_page()
            else:
                page_layout.addStretch(1)
            self._buttons[key] = button
            self._pages[key] = page
            button.clicked.connect(lambda checked=False, k=key: self.show_section(k))

        bar.addStretch(1)
        settings_button = self._make_button('Налаштування', icons / 'settings-gear.svg')
        bar.addWidget(settings_button, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        self._buttons['settings'] = settings_button
        settings_page = QtWidgets.QWidget()
        settings_layout = QtWidgets.QVBoxLayout(settings_page)
        settings_layout.addStretch(1)
        self._pages['settings'] = settings_page
        settings_button.clicked.connect(lambda: self.show_section('settings'))

        self.stack = QtWidgets.QStackedWidget(root)
        for page in self._pages.values():
            self.stack.addWidget(page)
        row.addWidget(self.activity_bar)
        row.addWidget(self.stack, 1)
        self.setWidget(root)
        if DEBUG:
            self._create_debug_window()
        self.show_section(SECTIONS[0][0])

    @property
    def is_collapsed(self):
        return self._collapsed

    @property
    def active_key(self):
        return self._active_key

    @staticmethod
    def _make_button(title, icon_path):
        button = QtWidgets.QToolButton()
        button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setIcon(QtGui.QIcon(str(icon_path)))
        button.setIconSize(QtCore.QSize(24, 24))
        button.setFixedSize(38, 38)
        button.setAutoRaise(True)
        button.setCheckable(True)
        button.setToolTip(title)
        button.setAccessibleName(title)
        return button

    def show_section(self, key):
        if self._collapsed:
            self._collapsed = False
            self.stack.show()
            self.stack.setMinimumWidth(0)
            self.setMinimumWidth(self._expanded_min_width)
            self.setMaximumWidth(self._expanded_max_width)
            self.setFeatures(self._expanded_features)
            self.window().resizeDocks([self], [self._expanded_width],
                                      QtCore.Qt.Orientation.Horizontal)
        elif self._active_key == key:
            self._expanded_width = max(self.width(), self._expanded_min_width)
            self.stack.hide()
            self.stack.setMinimumWidth(0)
            self.setMinimumWidth(self._collapsed_width)
            self.setMaximumWidth(self._collapsed_width)
            self.setFeatures(QtWidgets.QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
            self._collapsed = True
            self._set_active_button(key)
            return
        self._active_key = key
        self.stack.setCurrentWidget(self._pages[key])
        section_title = ('Налаштування' if key == 'settings' else
                         next(title for section_key, title, _ in SECTIONS
                              if section_key == key))
        self._section_title = section_title
        self.setWindowTitle(section_title)
        if DEBUG and self._debug_label and key != 'geodetic_points':
            self._debug_label.setText(f'SVG DEBUG | сторінка: {section_title}')
        self._set_active_button(key)

    def _create_debug_window(self):
        self._debug_window = QtWidgets.QDialog(self)
        self._debug_window.setWindowTitle('SVG Viewer — діагностика')
        layout = QtWidgets.QVBoxLayout(self._debug_window)
        self._debug_label = QtWidgets.QLabel('SVG DEBUG: наведіть курсор на SVG')
        self._debug_label.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self._debug_label.setWordWrap(True)
        layout.addWidget(self._debug_label)
        close_button = QtWidgets.QPushButton('Закрити', self._debug_window)
        close_button.clicked.connect(self._debug_window.close)
        layout.addWidget(close_button, 0, QtCore.Qt.AlignmentFlag.AlignRight)
        self._debug_window.resize(420, 260)
        self._debug_window.show()

    @staticmethod
    def _svg_element_records(svg_path, renderer):
        records = []
        try:
            root = ElementTree.parse(str(svg_path)).getroot()
        except (ElementTree.ParseError, OSError) as error:
            print(f'SVG ID scan failed: file={svg_path.name}, error={error}')
            return records
        for element in root.iter():
            element_id = element.attrib.get('id')
            if not element_id or not renderer.elementExists(element_id):
                continue
            bounds = renderer.boundsOnElement(element_id)
            if bounds.isEmpty():
                continue
            transform = renderer.transformForElement(element_id)
            inverse, invertible = transform.inverted()
            records.append((element_id, transform.mapRect(bounds),
                            inverse if invertible else None))
        return records

    def _update_svg_diagnostics(self, scene_pos):
        if not DEBUG or not self._debug_label:
            return
        cursor_inside = scene_pos is not None
        if not cursor_inside:
            scene_pos = QtCore.QPointF(-1e9, -1e9)

        active_groups = [
            (group_id, bounds, underlines)
            for group_id, bounds, underlines in self._svg_group_records
            if bounds.contains(scene_pos)
        ]
        active_group_id = None
        if active_groups:
            active_group_id, _, _ = min(
                active_groups,
                key=lambda record: record[1].width() * record[1].height())
        if active_group_id != self._active_group_id:
            self._active_group_id = active_group_id
            for group_id, _, underlines in self._svg_group_records:
                for underline in underlines:
                    underline.setVisible(group_id == active_group_id)
            suffix = f' | SVG group: {active_group_id}' if active_group_id else ''
            self.setWindowTitle(f'{self._section_title}{suffix}')

        if not cursor_inside:
            self._debug_label.setText('SVG DEBUG | cursor outside SVG')
            return

        hovered = []
        local_path109 = scene_pos
        for element_id, bounds, inverse in self._svg_debug_records:
            if not bounds.contains(scene_pos):
                continue
            local_pos = inverse.map(scene_pos) if inverse else scene_pos
            hovered.append((element_id, local_pos))
            if element_id == 'path109':
                local_path109 = local_pos

        path109_hit = bool(
            self._svg_debug_hotspot and
            self._svg_debug_hotspot.shape().contains(scene_pos))
        lines = [
            'SVG DEBUG | cursor move',
            f'viewBox: ({scene_pos.x():.3f}, {scene_pos.y():.3f})',
            f'QGraphicsScene: ({scene_pos.x():.3f}, {scene_pos.y():.3f})',
            f'local SVG (path109): ({local_path109.x():.3f}, {local_path109.y():.3f})',
            f'active SVG group: {active_group_id or "none"}',
        ]
        for element_id, local_pos in hovered:
            if element_id == 'path109':
                lines.append(f'{element_id}: BBOX, contour: {"HIT" if path109_hit else "NO HIT"}')
            else:
                lines.append(f'{element_id}: BBOX')
        if not any(element_id == 'path109' for element_id, _ in hovered):
            lines.append(f'path109: {"HIT" if path109_hit else "NO HIT"} (outside BBOX)')
        self._debug_label.setText('\n'.join(lines))

    @staticmethod
    def _svg_group_overlays(svg_path, renderer, scene):
        records = []
        try:
            root = ElementTree.parse(str(svg_path)).getroot()
        except (ElementTree.ParseError, OSError) as error:
            print(f'SVG group scan failed: file={svg_path.name}, error={error}')
            return records

        for group in root.iter():
            if group.tag.rsplit('}', 1)[-1] != 'g':
                continue
            group_id = group.attrib.get('id')
            if not group_id or not renderer.elementExists(group_id):
                continue
            group_bounds = renderer.boundsOnElement(group_id)
            if group_bounds.isEmpty():
                continue
            group_transform = renderer.transformForElement(group_id)
            group_bounds = group_transform.mapRect(group_bounds)
            underlines = []

            def add_underline(left, right, y):
                if right <= left:
                    return
                underline = QtWidgets.QGraphicsLineItem(left, y, right, y)
                underline_pen = QtGui.QPen(QtGui.QColor(0, 0, 0), 1)
                underline_pen.setCosmetic(True)
                underline.setPen(underline_pen)
                underline.setZValue(3)
                underline.setVisible(False)
                scene.addItem(underline)
                underlines.append(underline)

            path_bounds = []
            for path in group.iter():
                if path.tag.rsplit('}', 1)[-1] != 'path':
                    continue
                path_id = path.attrib.get('id')
                if not path_id or not renderer.elementExists(path_id):
                    continue
                bounds = renderer.boundsOnElement(path_id)
                if bounds.isEmpty():
                    continue
                bounds = renderer.transformForElement(path_id).mapRect(bounds)
                if bounds.width() > 0 and bounds.height() > 0:
                    path_bounds.append(bounds)

            rows = []
            for bounds in sorted(path_bounds, key=lambda item: item.top()):
                row = next(
                    (
                        candidate for candidate in rows
                        if bounds.top() <= candidate['bottom'] + 0.35
                        and bounds.bottom() >= candidate['top'] - 0.35
                    ),
                    None,
                )
                if row is None:
                    rows.append({
                        'top': bounds.top(),
                        'bottom': bounds.bottom(),
                        'left': bounds.left(),
                        'right': bounds.right(),
                    })
                else:
                    row['top'] = min(row['top'], bounds.top())
                    row['bottom'] = max(row['bottom'], bounds.bottom())
                    row['left'] = min(row['left'], bounds.left())
                    row['right'] = max(row['right'], bounds.right())

            for row in rows:
                underline_y = row['bottom'] + max(0.25, (row['bottom'] - row['top']) * 0.04)
                add_underline(row['left'], row['right'], underline_y)
            records.append((group_id, group_bounds, underlines))
        return records

    def _set_active_button(self, key):
        for button_key, button in self._buttons.items():
            button.setChecked(button_key == key)
            button.setStyleSheet(
                'QToolButton { border: 1px solid #a0a0a0; border-radius: 4px; }'
                'QToolButton:checked { background-color: #cfe3f5; border: 2px solid #2878b8; }'
            )
