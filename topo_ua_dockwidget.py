from pathlib import Path
from statistics import median
from uuid import uuid4
from xml.etree import ElementTree

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsLineSymbol,
    QgsMessageLog,
    QgsProject,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.PyQt.QtWidgets import QInputDialog, QMessageBox
from qgis.PyQt.QtSvg import QSvgRenderer

from .layer_manager import TopoUaLayerManager
from .settings import is_developer_mode, set_developer_mode


COMMON_TITLE = (
    'Умовні знаки для топографічних планів масштабів '
    '1:5000, 1:2000, 1:1000, 1:500')

_SLOPE_CONFIG = {
    'g9': {
        'upper_name': '330.б).верх Укоси неукріплені',
        'lower_name': '330.б).низ Укоси неукріплені',
    },
    'g10': {
        'upper_name': '331.б).верх Укоси укріплені',
        'lower_name': '331.б).низ Укоси укріплені',
    },
}

DEBUG = True


def _debug(message):
    if DEBUG:
        QgsMessageLog.logMessage(f'[topo_ua DEBUG] {message}', 'topo_ua',
                                 Qgis.MessageLevel.Info)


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
        self.setMinimumSize(0, 0)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Ignored)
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
        self.group_click_callback = None
        self.group_context_callback = None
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

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if (event.button() == QtCore.Qt.MouseButton.LeftButton
                and self.group_click_callback):
            scene_pos = self.mapToScene(event.position().toPoint())
            group = self._group_record_at_scene_pos(scene_pos)
            if group and not group[3].startswith('0,'):
                self.group_click_callback(group[0])
        elif (event.button() == QtCore.Qt.MouseButton.RightButton
              and self.group_context_callback):
            scene_pos = self.mapToScene(event.position().toPoint())
            group = self._group_record_at_scene_pos(scene_pos)
            if group:
                self.group_context_callback(group[0], group[3])

    def _group_at_scene_pos(self, scene_pos):
        group = self._group_record_at_scene_pos(scene_pos)
        return group[0] if group else None

    def _group_record_at_scene_pos(self, scene_pos):
        active_groups = [
            group
            for group in self.group_records
            if group[1].contains(scene_pos)
        ]
        if not active_groups:
            return None
        return min(
            active_groups,
            key=lambda record: record[1].width() * record[1].height())

    def leaveEvent(self, event):
        if self.cursor_callback:
            self.cursor_callback(None)
        super().leaveEvent(event)


class _SvgPageNavigator(QtWidgets.QWidget):
    page_changed = QtCore.pyqtSignal(int)

    def __init__(self, page_count, parent=None):
        super().__init__(parent)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Fixed)
        self._buttons = []
        self._previous = QtWidgets.QToolButton(self)
        self._previous.setText('‹')
        self._previous.setToolTip('Попередня сторінка')
        self._next = QtWidgets.QToolButton(self)
        self._next.setText('›')
        self._next.setToolTip('Наступна сторінка')
        self._counter = QtWidgets.QLabel(self)
        self._counter.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(3)
        layout.addWidget(self._previous)
        for index in range(page_count):
            button = QtWidgets.QToolButton(self)
            button.setText(str(index + 1))
            button.setCheckable(True)
            button.clicked.connect(
                lambda checked=False, page_index=index:
                self.page_changed.emit(page_index))
            self._buttons.append(button)
            layout.addWidget(button)
        layout.addWidget(self._next)
        layout.addWidget(self._counter)
        self.setStyleSheet(
            'QWidget { background-color: rgba(245, 245, 245, 220);'
            ' border: 1px solid rgba(80, 80, 80, 150); border-radius: 6px; }'
            'QToolButton { min-width: 24px; min-height: 24px; border: 0;'
            ' border-radius: 3px; }'
            'QToolButton:checked { background-color: #2878b8; color: white; }'
        )
        self._previous.clicked.connect(
            lambda: self.page_changed.emit(self.current_index - 1))
        self._next.clicked.connect(
            lambda: self.page_changed.emit(self.current_index + 1))
        self.current_index = 0
        self.set_page(0)
        self.setVisible(page_count > 1)

    def set_page(self, index):
        self.current_index = index
        for button_index, button in enumerate(self._buttons):
            button.setChecked(button_index == index)
        self._previous.setEnabled(index > 0)
        self._next.setEnabled(index < len(self._buttons) - 1)
        self._counter.setText(f'{index + 1} / {len(self._buttons)}')


class TopoUaDockWidget(QtWidgets.QDockWidget):
    def __init__(
            self, parent=None, iface=None, explanations=None,
            layer_manager=None):
        super().__init__('Налаштування', parent)
        self.setObjectName('TopoUaDockWidget')
        self._iface = iface
        self.setAllowedAreas(QtCore.Qt.DockWidgetArea.AllDockWidgetAreas)
        self._collapsed = False
        self._active_key = None
        self._expanded_width = 390
        self._collapsed_width = 48
        self._expanded_max_width = 16777215
        self._expanded_features = self.features()
        self._svg_debug_records = []
        self._svg_debug_hotspot = None
        self._svg_group_records = []
        self._svg_recognition_cache = {}
        self._svg_recognition_debug = {}
        self._svg_viewers = {}
        self._active_group_id = None
        self._active_group_key = None
        self._svg_page_paths = []
        self._svg_page_index = 0
        self._svg_page_container = None
        self._svg_page_layout = None
        self._svg_graphics_view = None
        self._svg_navigator = None
        self._layer_manager = layer_manager or TopoUaLayerManager(
            iface, Path(__file__).parent)
        self._explanations = explanations if explanations is not None else {}
        self._explanation_dialog = None

        # Відновлення збереженої секції та сторінки з проєкту
        project = QgsProject.instance()
        saved_section, _ = project.readEntry('topo_ua', 'active_section', '')
        saved_page, _ = project.readEntry('topo_ua', 'active_page_index', '0')
        try:
            self._svg_page_index = int(saved_page)
        except (TypeError, ValueError):
            self._svg_page_index = 0
        valid_keys = [key for key, _, _ in SECTIONS]
        self._startup_section = (
            saved_section if saved_section in valid_keys else SECTIONS[0][0])

        root = QtWidgets.QWidget(self)
        root.setMinimumSize(0, 0)
        root.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred)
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

        for section_number, (key, title, icon) in enumerate(SECTIONS, 1):
            button = self._make_button(title, icons / icon)
            bar.addWidget(button, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
            page = QtWidgets.QWidget()
            page.setMinimumSize(0, 0)
            page.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored,
                QtWidgets.QSizePolicy.Policy.Preferred)
            page_layout = QtWidgets.QVBoxLayout(page)
            svg_paths = self._svg_paths_for_section(section_number)
            if svg_paths:
                page_container = QtWidgets.QWidget(page)
                page_container.setMinimumSize(0, 0)
                page_container.setSizePolicy(
                    QtWidgets.QSizePolicy.Policy.Ignored,
                    QtWidgets.QSizePolicy.Policy.Preferred)
                page_layout_for_svg = QtWidgets.QGridLayout(page_container)
                page_layout_for_svg.setContentsMargins(0, 0, 0, 0)
                page_layout_for_svg.setSpacing(0)
                page_layout.setContentsMargins(0, 0, 0, 0)
                page_layout.addWidget(page_container)
                navigator = _SvgPageNavigator(len(svg_paths), page_container)
                navigator.setMinimumWidth(0)
                navigator.page_changed.connect(
                    lambda page_index, section_key=key:
                    self._show_svg_page(page_index, section_key))
                page_layout_for_svg.addWidget(
                    navigator, 0, 0,
                    QtCore.Qt.AlignmentFlag.AlignHCenter
                    | QtCore.Qt.AlignmentFlag.AlignBottom)
                self._svg_viewers[key] = {
                    'paths': svg_paths,
                    'container': page_container,
                    'layout': page_layout_for_svg,
                    'navigator': navigator,
                    'graphics_view': None,
                    'page_index': 0,
                    'debug_records': [],
                    'group_records': [],
                    'debug_hotspot': None,
                    'recognition_debug': {},
                    'section_number': section_number,
                }
                self._show_svg_page(0, key)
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
        settings_page.setMinimumSize(0, 0)
        settings_page.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred)
        settings_layout = QtWidgets.QVBoxLayout(settings_page)
        self._setup_settings_page(settings_page, settings_layout)
        self._pages['settings'] = settings_page
        settings_button.clicked.connect(lambda: self.show_section('settings'))

        self.stack = QtWidgets.QStackedWidget(root)
        self.stack.setMinimumSize(0, 0)
        self.stack.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred)
        for page in self._pages.values():
            self.stack.addWidget(page)
        row.addWidget(self.activity_bar)
        row.addWidget(self.stack, 1)
        self.setWidget(root)
        self.setMinimumSize(0, 0)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred)
        self.show_section(self._startup_section)

    @staticmethod
    def _svg_paths_for_section(section_number):
        svg_root = Path(__file__).parent / 'SVG'
        paths = []
        for path in svg_root.glob('*.svg'):
            parts = path.stem.split('.')
            if len(parts) < 2 or not parts[0].isdigit():
                continue
            if int(parts[0]) != section_number:
                continue
            page_number = tuple(
                int(part) for part in parts[1:] if part.isdigit())
            paths.append((page_number, path))
        return [path for _, path in sorted(paths, key=lambda item: item[0])]

    def _show_svg_page(self, page_index, section_key=None):
        if section_key is None:
            section_key = self._active_key
        state = self._svg_viewers.get(section_key)
        if state is None:
            return
        if not 0 <= page_index < len(state['paths']):
            return
        svg_path = state['paths'][page_index]
        state['page_index'] = page_index
        project = QgsProject.instance()
        project.writeEntry('topo_ua', 'active_page_index', str(page_index))
        self._active_group_id = None
        self._active_group_key = None
        state['debug_records'] = []
        state['group_records'] = []
        state['recognition_debug'] = self._svg_recognition_cache.setdefault(
            str(svg_path), {})
        state['debug_hotspot'] = None
        if state['graphics_view'] is not None:
            old_view = state['graphics_view']
            state['graphics_view'] = None
            old_view.setParent(None)
            old_view.deleteLater()

        renderer = QSvgRenderer(str(svg_path), state['container'])
        scene = QtWidgets.QGraphicsScene(state['container'])
        scene.setSceneRect(0, 0, 100, 160)
        scene.addItem(_SvgPageItem(renderer))
        state['debug_records'] = self._svg_element_records(svg_path, renderer)
        state['group_records'] = self._svg_group_overlays(
            svg_path, renderer, scene, state['recognition_debug'])
        if renderer.elementExists('path109'):
            hotspot_bounds = renderer.boundsOnElement('path109')
            if not hotspot_bounds.isEmpty():
                state['debug_hotspot'] = _SvgHotspotItem(renderer, 'path109')
                scene.addItem(state['debug_hotspot'])
        state['graphics_view'] = _SvgGraphicsView(
            scene, state['container'])
        state['graphics_view'].cursor_callback = self._update_svg_diagnostics
        state['graphics_view'].group_click_callback = (
            lambda group_id, key=section_key:
            self._create_layer_for_group(key, group_id))
        state['graphics_view'].group_context_callback = (
            self._show_group_explanations)
        state['graphics_view'].group_records = state['group_records']
        state['layout'].addWidget(state['graphics_view'], 0, 0)
        state['navigator'].raise_()
        state['navigator'].set_page(page_index)
        state['graphics_view'].fit_page()
        if section_key == self._active_key:
            self._activate_svg_state(state)
            self._update_window_title()

    def _activate_svg_state(self, state):
        self._svg_page_paths = state['paths']
        self._svg_page_index = state['page_index']
        self._svg_page_container = state['container']
        self._svg_page_layout = state['layout']
        self._svg_navigator = state['navigator']
        self._svg_graphics_view = state['graphics_view']
        self._svg_debug_records = state['debug_records']
        self._svg_group_records = state['group_records']
        self._svg_debug_hotspot = state['debug_hotspot']
        self._svg_recognition_debug = state['recognition_debug']

    def _create_layer_for_group(self, section_key, group_id):
        _debug(f'_create_layer_for_group: section={section_key} group={group_id}')
        section_number = next(
            index for index, (key, _, _) in enumerate(SECTIONS, 1)
            if key == section_key)
        page_number = self._svg_page_paths[self._svg_page_index].stem
        page_code = page_number.rsplit('.', 1)[-1]
        normative_id = (
            f'{section_number:02d}.{int(page_code):02d}.{group_id}')
        _debug(f'_create_layer_for_group: page={page_number} page_code={page_code} normative_id={normative_id} section={section_number} group={group_id}')

        # Slope digitizing for g9/g10 on page 10.5 — bypass normal layer creation
        page_code_stripped = page_code.lstrip('0') or '0'
        if section_number == 10 and page_code_stripped == '5' and group_id in ('g9', 'g10'):
            _debug(f'_create_layer_for_group: ENTERING SLOPE DIGITIZING group={group_id}')
            return self._start_slope_digitizing(group_id)

        project = QgsProject.instance()
        project_path = Path(project.fileName())
        if not project.fileName():
            _debug('_create_layer_for_group: project not saved')
            QtWidgets.QMessageBox.warning(
                self, 'topo_ua',
                'Збережіть проєкт QGIS перед створенням шару.')
            return None

        # Якщо шар вже є в проєкті — виділити його у дереві шарів
        existing = self._find_layer_by_normative_id(normative_id)
        if existing is not None:
            _debug(f'_create_layer_for_group: existing layer found id={existing.id()}')
            self._select_layer_in_tree(existing)
            return existing

        # Отримати зафіксований масштаб для пошуку шаблону (без запиту користувачу)
        scale = self._layer_manager._working_scale(project, force_prompt=False)
        if scale is not None:
            _debug(f'_create_layer_for_group: scale={scale}')
        else:
            _debug('_create_layer_for_group: scale is not fixed')

        # Перевірити наявність шаблону у бібліотеці
        qml_path = self._layer_manager._find_qml(page_number, group_id, scale)
        template_exists = (
            qml_path is not None
            and qml_path.with_suffix('.json').is_file())
        _debug(f'_create_layer_for_group: qml_path={qml_path} template_exists={template_exists}')

        if template_exists:
            # Шаблон знайдено — створити шар
            layer = self._layer_manager.create_for_group(
                section_number, page_number, group_id)
            if layer is None:
                self._offer_developer_mode(normative_id)
            return layer

        # Шаблону немає у бібліотеці
        if is_developer_mode():
            return self._dev_create_layer(
                section_number, page_number, group_id, normative_id)

        self._offer_developer_mode(normative_id)
        return None

    def _start_slope_digitizing(self, group_id):
        """Start two-step slope line digitizing for g9/g10 groups (page 10.5)."""
        _debug(f'_start_slope_digitizing: group={group_id}')
        self._slope_digitizer = _SlopeDigitizer(self, group_id)
        if not self._slope_digitizer.start():
            self._slope_digitizer = None
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося розпочати оцифрування укосу.')
        return None

    def _find_layer_by_normative_id(self, normative_id):
        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if layer.customProperty('topo_ua/normative_id') == normative_id:
                return layer
        return None

    def _select_layer_in_tree(self, layer):
        if self._iface is None:
            return
        self._iface.setActiveLayer(layer)

    def _dev_create_layer(
            self, section_number, page_number, group_id, normative_id):
        project = QgsProject.instance()
        # 1. Встановити і зафіксувати робочий масштаб (без запиту користувачу)
        scale = self._layer_manager._working_scale(project, force_prompt=False)
        if scale is not None:
            _debug(f'_dev_create_layer: scale={scale}')
        else:
            _debug('_dev_create_layer: scale is not fixed')
        # 2. Запитати тип геометрії створюваного шару (діалог з кнопками)
        geometry = self._ask_geometry_type()
        if geometry is None:
            return None
        # 3. Перевірити наявність у проекті шарів аналогічного типу
        target_type = QgsWkbTypes.geometryType(geometry)
        vector_layers = [
            layer for layer in project.mapLayers().values()
            if isinstance(layer, QgsVectorLayer) and layer.isValid()
            and QgsWkbTypes.geometryType(layer.wkbType()) == target_type
        ]
        source_layer = None
        if vector_layers:
            # Сортувати за датою створення (спадання — останні першими)
            vector_layers.sort(
                key=lambda l: self._layer_mtime(l), reverse=True)
            layer_names = [layer.name() for layer in vector_layers]
            selected_name, accepted = QInputDialog.getItem(
                None, 'Шар-зразок',
                'Виберіть шар-зразок для створення шаблону:',
                layer_names, 0, False)
            if accepted:
                source_layer = next(
                    layer for layer in vector_layers
                    if layer.name() == selected_name)

        # Якщо шаблону немає — створити порожній шар обраної геометрії
        if source_layer is None:
            geom_type_str = QgsWkbTypes.displayString(geometry)
            source_layer = QgsVectorLayer(
                f'{geom_type_str}?crs={project.crs().authid()}',
                'Новий шаблон', 'memory')
            if source_layer.isValid():
                renderer = source_layer.renderer()
                symbol = renderer.symbol()
                if symbol is not None:
                    if geometry == QgsWkbTypes.Point:
                        symbol.setColor(QtGui.QColor('0,0,0'))
                    elif geometry == QgsWkbTypes.LineString:
                        symbol.setColor(QtGui.QColor('0,0,0'))
                        try:
                            symbol.setWidth(0.2)
                        except AttributeError:
                            pass
                    elif geometry == QgsWkbTypes.Polygon:
                        symbol.setColor(QtGui.QColor('0,0,0'))
                        try:
                            symbol.setOutlineColor(QtGui.QColor('0,0,0'))
                            symbol.setOutlineWidth(0.2)
                        except AttributeError:
                            pass

        # 4. Назва нового шару
        default_name = source_layer.name() if source_layer else 'Новий шар'
        new_name, accepted = QInputDialog.getText(
            None, 'Назва нового шару', 'Введіть назву нового шару:',
            text=default_name)
        new_name = new_name.strip()
        if not accepted or not new_name:
            return None
        # Створити еталонні файли QML/JSON
        template = self._layer_manager._create_template_from_layer(
            project, page_number, group_id, scale, normative_id,
            source_layer=source_layer, new_name=new_name,
            geometry=geometry)
        if template is None:
            return None
        # Створити таблиці і шар на основі створеного шаблону
        return self._layer_manager.create_for_group(
            section_number, page_number, group_id)

    def _ask_geometry_type(self):
        """Діалог з кнопками для вибору типу геометрії шару."""
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Тип геометрії шару')
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)

        label = QtWidgets.QLabel(
            'Оберіть тип геометрії створюваного шару:')
        layout.addWidget(label)

        button_layout = QtWidgets.QHBoxLayout()

        btn_point = QtWidgets.QPushButton('Точка (Point)')
        btn_line = QtWidgets.QPushButton('Лінія (LineString)')
        btn_polygon = QtWidgets.QPushButton('Полігон (Polygon)')

        btn_point.setIcon(
            self.style().standardIcon(
                QtWidgets.QStyle.StandardPixmap.SP_DialogApplyButton))
        btn_line.setIcon(
            self.style().standardIcon(
                QtWidgets.QStyle.StandardPixmap.SP_ArrowRight))
        btn_polygon.setIcon(
            self.style().standardIcon(
                QtWidgets.QStyle.StandardPixmap.SP_FileDialogListView))

        result = {}

        def pick(geom_type):
            result['geometry'] = geom_type
            dialog.accept()

        btn_point.clicked.connect(
            lambda: pick(QgsWkbTypes.Point))
        btn_line.clicked.connect(
            lambda: pick(QgsWkbTypes.LineString))
        btn_polygon.clicked.connect(
            lambda: pick(QgsWkbTypes.Polygon))

        button_layout.addWidget(btn_point)
        button_layout.addWidget(btn_line)
        button_layout.addWidget(btn_polygon)
        layout.addLayout(button_layout)

        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            return result.get('geometry')
        return None

    def _layer_mtime(self, layer):
        """Час модифікації файла джерела шару (для сортування за створенням)."""
        source = layer.source()
        if '|' in source:
            file_path = source.split('|')[0]
        else:
            file_path = source
        try:
            return Path(file_path).stat().st_mtime
        except (OSError, ValueError):
            return 0

    def _offer_developer_mode(self, normative_id):
        reply = QMessageBox.question(
            None, 'topo_ua',
            f'Для нормативного знака «{normative_id}» відсутній еталонний '
            f'шаблон QML/JSON у бібліотеці плагіна.\n\n'
            f'Бажаєте увімкнути «Режим розробника бібліотеки», щоб створити '
            f'шаблон і шар?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            set_developer_mode(True)
            self._dev_mode_checkbox.blockSignals(True)
            self._dev_mode_checkbox.setChecked(True)
            self._dev_mode_checkbox.blockSignals(False)
            self._update_dev_mode_ui(True)
            self._update_window_title()
            QMessageBox.information(
                None, 'topo_ua',
                'Режим розробника бібліотеки увімкнено.\n'
                'Знову клацніть на знак, щоб створити шар.')

    def _show_group_explanations(self, _group_id, description):
        if description.startswith('0,'):
            description = description[2:]
        keys, invalid_parts = self._parse_explanation_keys(description)
        fragments = [
            f'{key}. {self._explanations[key]}'
            for key in keys if key in self._explanations
        ]
        lines = [COMMON_TITLE, '']
        # if invalid_parts:
        #     lines.extend((
        #         'Некоректні частини Description: '
        #         + ', '.join(invalid_parts),
        #         ''))
        if not description.strip():
            lines.append('Для цієї підгрупи окремі нормативні пояснення не задані.')
            lines.append('Спільні для всіх підгруп нормативні пояснення у головній групі.')
        elif not fragments:
            lines.append(
                'Відповідні нормативні пояснення не знайдені.')
        else:
            lines.extend(fragments)

        if self._explanation_dialog is None:
            self._explanation_dialog = QtWidgets.QDialog(self)
            self._explanation_dialog.setWindowTitle(
                'Нормативні пояснення')
            layout = QtWidgets.QVBoxLayout(self._explanation_dialog)
            browser = QtWidgets.QTextBrowser(self._explanation_dialog)
            browser.setOpenExternalLinks(False)
            layout.addWidget(browser)
            self._explanation_dialog._browser = browser
            self._explanation_dialog.setAttribute(
                QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self._explanation_dialog._browser.setPlainText('\n\n'.join(lines))
        self._explanation_dialog.resize(700, 500)
        self._explanation_dialog.show()
        self._explanation_dialog.raise_()
        self._explanation_dialog.activateWindow()

    def _setup_settings_page(self, page, layout):
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        title = QtWidgets.QLabel('Налаштування плагіна topo_ua')
        font = title.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        title.setFont(font)
        layout.addWidget(title)

        mode_group = QtWidgets.QGroupBox('Режим роботи плагіна')
        mode_group_layout = QtWidgets.QVBoxLayout(mode_group)
        mode_group_layout.setContentsMargins(10, 10, 10, 10)
        mode_group_layout.setSpacing(8)

        self._dev_mode_checkbox = QtWidgets.QCheckBox(
            'Режим розробника бібліотеки (Authoring Mode)')
        self._dev_mode_checkbox.setChecked(is_developer_mode())
        self._dev_mode_checkbox.toggled.connect(self._on_dev_mode_toggled)
        mode_group_layout.addWidget(self._dev_mode_checkbox)

        self._dev_mode_info = QtWidgets.QLabel()
        self._dev_mode_info.setWordWrap(True)
        self._dev_mode_info.setStyleSheet('color: #555555; font-size: 11px;')
        mode_group_layout.addWidget(self._dev_mode_info)

        self._btn_save_template = QtWidgets.QPushButton(
            'Зберегти активний шар як еталон бібліотеки')
        self._btn_save_template.setToolTip(
            'Записує поточний стиль та поля вибраного шару в еталонні файли QML/JSON у каталозі плагіна')
        self._btn_save_template.clicked.connect(
            self._save_active_layer_as_template)
        mode_group_layout.addWidget(self._btn_save_template)

        self._update_dev_mode_ui(is_developer_mode())

        layout.addWidget(mode_group)

        scale_group = QtWidgets.QGroupBox(
            'Робочий масштаб плану (Порядок 1:5000 ... 1:500)')
        scale_group_layout = QtWidgets.QVBoxLayout(scale_group)
        scale_group_layout.setContentsMargins(10, 10, 10, 10)
        scale_group_layout.setSpacing(8)

        self._scale_info = QtWidgets.QLabel()
        self._scale_info.setWordWrap(True)
        self._update_scale_info()
        scale_group_layout.addWidget(self._scale_info)

        btn_change_scale = QtWidgets.QPushButton(
            'Встановити / закріпити робочий масштаб плану')
        btn_change_scale.setToolTip(
            'Задає або змінює нормативний масштаб для автоматичного вибору символіки шарів')
        btn_change_scale.clicked.connect(self._change_working_scale)
        scale_group_layout.addWidget(btn_change_scale)

        layout.addWidget(scale_group)
        layout.addStretch(1)

    def _update_scale_info(self):
        project = QgsProject.instance()
        scale, _ = project.readEntry('topo_ua', 'working_scale', '')
        fixed, _ = project.readBoolEntry('topo_ua', 'working_scale_fixed', False)
        if not scale or not fixed:
            legacy = project.property('topo_ua/working_scale')
            if legacy and str(project.property('topo_ua/working_scale_fixed')).lower() == 'true':
                scale = str(legacy)
                fixed = True
        if scale and fixed:
            self._scale_info.setText(
                f'<b>Поточний зафіксований масштаб:</b> 1:{scale}<br>'
                f'<span style="color: #2e7d32;">✓ Масштаб закріплено для плану. '
                f'Символіка вибирається за варіантом 1:{scale}.</span>')
        else:
            self._scale_info.setText(
                '<b>Масштаб плану:</b> <span style="color: #c62828;">не зафіксовано</span><br>'
                'При кліку на знаку плагін вимагатиме обрати та закріпити масштаб (1:500, 1:1000, 1:2000, 1:5000).')

    def _change_working_scale(self):
        project = QgsProject.instance()
        self._layer_manager._working_scale(project, force_prompt=True)
        self._update_scale_info()
        self._update_window_title()

    def _update_dev_mode_ui(self, enabled):
        if enabled:
            self._dev_mode_info.setText(
                '<b>Увімкнено режим розробника бібліотеки:</b><br>'
                'Зміни шарів та збереження проєкту дозволяють оновлювати еталонні '
                'файли QML/JSON у бібліотеці плагіна.<br>'
                'Також увімкнено створення нових шаблонів з довільних шарів проєкту.')
            self._btn_save_template.setVisible(True)
        else:
            self._dev_mode_info.setText(
                '<b>Режим створення плану (за замовчуванням):</b><br>'
                'Еталонна бібліотека плагіна надійно захищена від випадкових змін. '
                'Всі налаштування стилів, символіка та поля зберігаються виключно '
                'у GeoPackage вашого плану.')
            self._btn_save_template.setVisible(False)

    def _on_dev_mode_toggled(self, checked):
        set_developer_mode(checked)
        self._update_dev_mode_ui(checked)
        self._update_window_title()

    def _save_active_layer_as_template(self):
        layer = self._iface.activeLayer() if self._iface else None
        if layer is None:
            QtWidgets.QMessageBox.warning(
                self, 'topo_ua',
                'Виберіть шар topo_ua у панелі шарів QGIS перед збереженням.')
            return
        self._layer_manager.save_layer_as_library_template(layer)

    @staticmethod
    def _parse_explanation_keys(description):
        keys = []
        invalid_parts = []
        for part in description.split(','):
            token = part.strip()
            if not token:
                invalid_parts.append(token or '<порожній фрагмент>')
                continue
            if '-' in token:
                bounds = token.split('-')
                if (len(bounds) != 2 or not all(
                        bound.strip().isdigit() for bound in bounds)):
                    invalid_parts.append(token)
                    continue
                start, end = (int(bound.strip()) for bound in bounds)
                if start > end:
                    invalid_parts.append(token)
                    continue
                keys.extend(range(start, end + 1))
            elif token.isdigit():
                keys.append(int(token))
            else:
                invalid_parts.append(token)
        return keys, invalid_parts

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
            self.setMinimumWidth(0)
            self.setMaximumWidth(self._expanded_max_width)
            self.setFeatures(self._expanded_features)
            self._expanded_width = self._width_for_svg()
            self.window().resizeDocks([self], [self._expanded_width],
                                      QtCore.Qt.Orientation.Horizontal)
        elif self._active_key == key:
            self._expanded_width = self.width()
            self.stack.hide()
            self.stack.setMinimumWidth(0)
            self.setMinimumWidth(self._collapsed_width)
            self.setMaximumWidth(self._collapsed_width)
            self.setFeatures(QtWidgets.QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
            self._collapsed = True
            self._set_active_button(key)
            return
        self._active_key = key
        project = QgsProject.instance()
        project.writeEntry('topo_ua', 'active_section', key)
        self.stack.setCurrentWidget(self._pages[key])
        if key == 'settings':
            self._update_scale_info()
        svg_state = self._svg_viewers.get(key)
        if svg_state is not None:
            saved_page_index = self._svg_page_index
            self._activate_svg_state(svg_state)
            self._show_svg_page(saved_page_index, key)
        self._update_window_title()
        self._set_active_button(key)

    def _width_for_svg(self):
        content_height = max(self.stack.height(), self.widget().height())
        svg_width = content_height * 100 / 160
        frame_width = (
            2 * self._svg_graphics_view.frameWidth()
            if self._svg_graphics_view is not None else 0)
        return int(self.activity_bar.width() + svg_width + frame_width + 0.5)

    def _update_window_title(self):
        project = QgsProject.instance()
        scale, _ = project.readEntry('topo_ua', 'working_scale', '')
        scale_str = f'1:{scale}' if scale else ''
        if is_developer_mode():
            self.setWindowTitle(
                f'Розробка умовних знаків масштабу {scale_str}'.strip())
        else:
            self.setWindowTitle(
                f'Створення топографічного плану у масштабі {scale_str}'.strip())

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
        cursor_inside = scene_pos is not None
        if not cursor_inside:
            scene_pos = QtCore.QPointF(-1e9, -1e9)

        active_groups = [
            (group_id, bounds, underlines)
            for group_id, bounds, underlines, _ in self._svg_group_records
            if bounds.contains(scene_pos)
        ]
        active_group_id = None
        if active_groups:
            active_group_id, _, _ = min(
                active_groups,
                key=lambda record: record[1].width() * record[1].height())
        if active_group_id != self._active_group_id:
            self._active_group_id = active_group_id
            for group_id, _, underlines, _ in self._svg_group_records:
                for underline in underlines:
                    underline.setVisible(group_id == active_group_id)
            self._update_window_title()

    @staticmethod
    def _svg_group_overlays(
            svg_path, renderer, scene, recognition_cache=None):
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
            if (not group_id or group_id == 'layer1'
                    or not renderer.elementExists(group_id)):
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

            recognition = None
            if recognition_cache is not None:
                recognition = recognition_cache.get(group_id)
            if recognition is None:
                recognition = TopoUaDockWidget._recognize_group(
                    group, renderer)
                if recognition_cache is not None:
                    recognition_cache[group_id] = recognition
            for row in recognition['rows']:
                underline_y = row['bottom'] + row['underline_offset']
                add_underline(row['left'], row['right'], underline_y)

            description = ''
            for child in group:
                if child.tag.rsplit('}', 1)[-1] == 'desc':
                    description = ''.join(child.itertext()).strip()
                    break
            records.append((group_id, group_bounds, underlines, description))
        return records

    @staticmethod
    def _recognize_group(group, renderer):
        entries = []
        rejected = []
        for path in group.iter():
            if path.tag.rsplit('}', 1)[-1] != 'path':
                continue
            path_id = path.attrib.get('id')
            reason = None
            if not path_id:
                reason = 'missing path ID'
            elif not renderer.elementExists(path_id):
                reason = 'renderer does not contain path ID'
            else:
                bounds = renderer.boundsOnElement(path_id)
                if bounds.isEmpty():
                    reason = 'empty bounds'
                else:
                    bounds = renderer.transformForElement(path_id).mapRect(bounds)
                    if bounds.width() <= 0 or bounds.height() <= 0:
                        reason = 'non-positive bounds'
            if reason:
                rejected.append({'path_id': path_id, 'reason': reason})
                continue
            entries.append({
                'path_id': path_id,
                'bounds': bounds,
                'height': bounds.height(),
                'width': bounds.width(),
                'center': bounds.center().y(),
                'style': path.attrib.get('style', '').lower(),
            })

        if not entries:
            return {
                'bounds': [],
                'rows': [],
                'contour_count': 0,
                'rejected': rejected,
                'parameters': {
                    'median_height': 0.0,
                    'height_mad': 0.0,
                    'center_tolerance': 0.0,
                    'gap_tolerance': 0.0,
                },
            }

        filled_entries = [
            entry for entry in entries
            if 'fill:none' not in entry['style']
            and 'fill:#fff' not in entry['style']
        ]
        if filled_entries:
            entries_to_measure = filled_entries
        else:
            entries_to_measure = entries
        heights = [entry['height'] for entry in entries_to_measure]
        median_height = median(heights)
        height_mad = median(
            [abs(height - median_height) for height in heights])
        size_limit = max(
            median_height * 3.0,
            median_height + height_mad * 3.0)
        accepted_entries = []
        for entry in entries:
            style = entry['style']
            if 'fill:none' in style:
                rejected.append({
                    'path_id': entry['path_id'],
                    'reason': 'unfilled geometry',
                })
                continue
            if ('fill:#fff' in style or 'fill:white' in style
                    or 'fill:#ffffff' in style):
                rejected.append({
                    'path_id': entry['path_id'],
                    'reason': 'background-colored geometry',
                })
                continue
            if (entry['height'] > size_limit
                    or entry['width'] > size_limit):
                rejected.append({
                    'path_id': entry['path_id'],
                    'reason': 'geometric size outlier',
                })
                continue
            accepted_entries.append(entry)
        if accepted_entries:
            entries = accepted_entries
        else:
            entries = entries_to_measure

        heights = [entry['height'] for entry in entries]
        median_height = median(heights)
        height_mad = median(
            [abs(height - median_height) for height in heights])
        center_tolerance = max(
            median_height * 0.35,
            height_mad * 2.0,
            median_height * 0.08)
        gap_tolerance = max(
            median_height * 0.30,
            height_mad * 1.5,
            median_height * 0.06)

        rows = []
        for entry in sorted(entries, key=lambda item: item['center']):
            bounds = entry['bounds']
            matching_row = None
            for row in rows:
                overlap = min(row['bottom'], bounds.bottom()) - max(
                    row['top'], bounds.top())
                minimum_height = min(
                    row['bottom'] - row['top'], bounds.height())
                overlap_ratio = overlap / minimum_height if minimum_height else 0
                gap = max(
                    row['top'] - bounds.bottom(),
                    bounds.top() - row['bottom'],
                    0.0)
                center_distance = abs(row['center'] - entry['center'])
                same_row = overlap_ratio >= 0.05 or (
                    gap <= gap_tolerance
                    and center_distance <= center_tolerance)
                if same_row:
                    matching_row = row
                    break

            if matching_row is None:
                rows.append({
                    'top': bounds.top(),
                    'bottom': bounds.bottom(),
                    'left': bounds.left(),
                    'right': bounds.right(),
                    'center': entry['center'],
                    'path_ids': [entry['path_id']],
                })
            else:
                matching_row['top'] = min(
                    matching_row['top'], bounds.top())
                matching_row['bottom'] = max(
                    matching_row['bottom'], bounds.bottom())
                matching_row['left'] = min(
                    matching_row['left'], bounds.left())
                matching_row['right'] = max(
                    matching_row['right'], bounds.right())
                matching_row['center'] = (
                    matching_row['top'] + matching_row['bottom']) / 2
                matching_row['path_ids'].append(entry['path_id'])

        rows.sort(key=lambda row: row['top'])
        underline_offset = max(
            median_height * 0.08,
            median_height * 0.02 + height_mad * 0.1)
        for index, row in enumerate(rows, 1):
            row['index'] = index
            row['underline_offset'] = underline_offset

        return {
            'bounds': [entry['bounds'] for entry in entries],
            'rows': rows,
            'contour_count': len(entries),
            'rejected': rejected,
            'parameters': {
                'median_height': median_height,
                'height_mad': height_mad,
                'center_tolerance': center_tolerance,
                'gap_tolerance': gap_tolerance,
            },
        }

    def _set_active_button(self, key):
        for button_key, button in self._buttons.items():
            button.setChecked(button_key == key)
            button.setStyleSheet(
                'QToolButton { border: 1px solid #a0a0a0; border-radius: 4px; }'
                'QToolButton:checked { background-color: #cfe3f5; border: 2px solid #2878b8; }'
            )


class _SlopeDigitizer:
    """Manages two-step slope line digitizing (upper then lower)."""

    def __init__(self, dockwidget, group_id):
        self.dockwidget = dockwidget
        self.group_id = group_id
        self.slope_id = None
        self.upper_layer = None
        self.lower_layer = None
        self._step = None  # 'upper' or 'lower'
        self._feature_added = False
        self._current_layer = None  # layer currently being edited

    def start(self):
        """Start the two-step slope digitizing process."""
        project = QgsProject.instance()
        config = _SLOPE_CONFIG.get(self.group_id)
        if not config:
            _debug(f'_SlopeDigitizer: unknown group {self.group_id}')
            return False

        self.lower_layer = self._get_or_create_layer(
            config['lower_name'], 2, project)
        self.upper_layer = self._get_or_create_layer(
            config['upper_name'], 1, project)

        if not self.upper_layer or not self.lower_layer:
            return False

        # Notify user about selected slope type and need to trace upper line
        slope_type = (
            'неукріплений' if self.group_id == 'g9' else 'укріплений')
        QMessageBox.information(
            None, 'topo_ua',
            f'Вибрано укіс {slope_type}. '
            f'Обведіть лінію верху укосу послідовним обходом точок '
            f'(ЛКМ по кожній точці від першої до останньої).')

        self._step = 'upper'
        self._start_editing(self.upper_layer)
        _debug(f'_SlopeDigitizer: started, step={self._step}')
        return True

    def _get_or_create_layer(self, name, part, project):
        """Get existing slope layer or create a new one in GPKG."""
        # Check if layer already exists in project
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.name() == name
                    and layer.customProperty('topo_ua/slope_layer') == 'true'):
                _debug(f'_SlopeDigitizer: existing layer {name}')
                return layer

        # Create new layer with NO user-editable fields — QGIS won't show attribute form
        specification = {
            'name': name,
            'geometry': 'LineString',
            'fields': []
        }

        layer = self.dockwidget._layer_manager._create_memory_layer(
            specification, project.crs(), f'slope_{self.group_id}_{part}')
        if layer is None:
            return None

        # Add slope_id field programmatically (not visible in QGIS form)
        layer.dataProvider().addAttributes(
            [QgsField('slope_id', QtCore.QVariant.String)])
        layer.updateFields()

        # Write to GPKG
        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        error = self.dockwidget._layer_manager._write_layer(
            layer, gpkg_path, name)
        if error:
            self.dockwidget._layer_manager._error(
                f'Не вдалося зберегти шар {name}: {error}')
            return None

        # Open from GPKG
        stored_layer = QgsVectorLayer(
            f'{gpkg_path}|layername={name}', name, 'ogr')
        if not stored_layer.isValid():
            self.dockwidget._layer_manager._error(
                f'Створений шар GeoPackage недоступний: {name}')
            return None

        stored_layer.setCustomProperty('topo_ua/slope_layer', 'true')
        stored_layer.setCustomProperty('topo_ua/gpkg_path', str(gpkg_path))

        # Set symbology: upper=solid black 0.2mm, lower=dot black 0.2mm every 1mm
        self._set_layer_style(stored_layer, part)

        project.addMapLayer(stored_layer)
        self.dockwidget._layer_manager._connect_layer(stored_layer)

        _debug(f'_SlopeDigitizer: created layer {name} part={part}')
        return stored_layer

    def _set_layer_style(self, layer, part):
        """Set line style: upper=solid black 0.2mm, lower=dot black 0.2mm every 1mm."""
        if part == 1:
            symbol = QgsLineSymbol.createSimple({
                'color': '0,0,0',
                'width': '0.2',
                'line_style': 'solid',
            })
        else:
            symbol = QgsLineSymbol.createSimple({
                'color': '0,0,0',
                'width': '0.2',
                'line_style': 'dot',
                'dot_diameter': '0.2',
                'dot_spacing': '1',
            })
        layer.renderer().setSymbol(symbol)
        layer.triggerRepaint()

    def _start_editing(self, layer):
        """Start standard QGIS editing on layer."""
        self._current_layer = layer

        # Make this layer the active layer in the project tree
        self.dockwidget._iface.setActiveLayer(layer)

        layer.startEditing()
        self._feature_added = False
        layer.featureAdded.connect(self._on_feature_added)
        layer.editingStopped.connect(self._on_editing_stopped)

        _debug(f'_SlopeDigitizer: editing started on {layer.name()}, step={self._step}')

    def _on_feature_added(self, fid):
        """Handle feature added during digitizing."""
        self._feature_added = True
        layer = self._current_layer
        try:
            layer.featureAdded.disconnect(self._on_feature_added)
        except TypeError:
            pass

        if self._step == 'upper':
            self.slope_id = str(fid)
            self._commit_upper(layer, fid)
        elif self._step == 'lower':
            self._commit_lower(layer, fid)

    def _commit_upper(self, layer, fid):
        """Save upper feature with slope_id=fid and move to lower."""
        idx = layer.fields().indexOf('slope_id')
        if idx >= 0:
            layer.changeAttributeValue(fid, idx, self.slope_id)

        if layer.commitChanges():
            QMessageBox.information(
                None, 'topo_ua',
                'Завершено створення верхньої лінії укосу.\n\n'
                'Тепер треба створити лінію нижньої межі укосу, '
                'яка повинна починатись біля кінця верхньої лінії укосу.')
            self._step = 'lower'
            self._start_editing(self.lower_layer)
        else:
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося зберегти верхню лінію укосу.')
            self._cleanup()

    def _commit_lower(self, layer, fid):
        """Save lower feature with same slope_id as upper."""
        idx = layer.fields().indexOf('slope_id')
        if idx >= 0:
            layer.changeAttributeValue(fid, idx, self.slope_id)

        if layer.commitChanges():
            QMessageBox.information(None, 'topo_ua',
                'Обидві лінії укосу збережено.')
        else:
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося зберегти нижню лінію укосу.')

        self._cleanup()

    def _on_editing_stopped(self):
        """Handle editing stopped (cancellation or completion)."""
        layer = self._current_layer
        try:
            layer.editingStopped.disconnect(self._on_editing_stopped)
        except TypeError:
            pass

        if not self._feature_added:
            # User cancelled without adding a feature
            if self._step == 'upper':
                QMessageBox.information(
                    None, 'topo_ua',
                    'Оцифрування верхньої лінії укосу скасовано.')
                self._cleanup()
            elif self._step == 'lower':
                reply = QMessageBox.question(
                    None, 'topo_ua',
                    'Нижню лінію укосу не оцифровано. '
                    'Верхня лінія залишена без пари.\n\n'
                    'Повторити оцифрування нижньої лінії?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if reply == QMessageBox.StandardButton.Yes:
                    self._start_editing(self.lower_layer)
                else:
                    self._cancel_complete()

    def _cancel_complete(self):
        """Cancel completely: delete upper layer and cleanup."""
        project = QgsProject.instance()
        if self.upper_layer:
            project.removeMapLayer(self.upper_layer.id())
        QMessageBox.information(
            None, 'topo_ua',
            'Створення укосу скасовано. Верхня лінія видалена.')
        self._cleanup()

    def _cleanup(self):
        """Clean up digitizing state."""
        self._step = None
        self._feature_added = False
        self.dockwidget._slope_digitizer = None
        _debug('_SlopeDigitizer: cleaned up')
