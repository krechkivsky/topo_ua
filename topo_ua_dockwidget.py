import traceback
from pathlib import Path
from statistics import median
from uuid import uuid4
from xml.etree import ElementTree

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMessageLog,
    QgsPointXY,
    QgsProject,
    QgsVectorDataProvider,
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

# Зворотне відображення: ім'я шару укосу → group_id (g9/g10)
_SLOPE_LAYER_TO_GROUP = {}
for _group_id, _config in _SLOPE_CONFIG.items():
    _SLOPE_LAYER_TO_GROUP[_config['upper_name']] = _group_id
    _SLOPE_LAYER_TO_GROUP[_config['lower_name']] = _group_id

DEBUG = True


def _debug(message):
    if DEBUG:
        QgsMessageLog.logMessage(f'[topo_ua DEBUG] {message}', 'topo_ua',
                                 Qgis.MessageLevel.Info)


def _short_layer_id(layer_id):
    """Speed up long layer IDs for readable debug output."""
    if not layer_id or len(layer_id) <= 16:
        return layer_id
    return f'(...{layer_id[-4:]})'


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

        # Прапорці незавершених укосів (GUID верхньої лінії без пари нижньої)
        self.unreinforced_slope_top_alone_GUID = ''
        self.reinforced_slope_top_alone_GUID = ''

        # Захист від рекурсивного виклику mapToolSet
        self._map_tool_set_guard = False

        # Прапор внутрішньої активації Add Feature (_SlopeDigitizer._start_editing)
        self._slope_internal_activation = False

        # Підключення до mapToolSet для перехоплення ручної активації Add Feature
        if self._iface is not None:
            canvas = self._iface.mapCanvas()
            if canvas is not None:
                canvas.mapToolSet.connect(self._on_map_tool_set)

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
        # Restore unfinished slope flags from GeoPackage on project open
        self._restore_slope_flags()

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

    def _restore_slope_flags(self):
        """Restore unfinished slope flags from GeoPackage data on project open."""
        project = QgsProject.instance()
        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        if not project.fileName() or not gpkg_path.is_file():
            return

        for group_id, config in _SLOPE_CONFIG.items():
            flag_attr = (
                'unreinforced_slope_top_alone_GUID'
                if group_id == 'g9'
                else 'reinforced_slope_top_alone_GUID'
            )

            upper_layer = None
            lower_layer = None
            for layer in project.mapLayers().values():
                if not (isinstance(layer, QgsVectorLayer) and layer.isValid()):
                    continue
                if layer.customProperty('topo_ua/slope_layer') != 'true':
                    continue
                if layer.name() == config['upper_name']:
                    upper_layer = layer
                elif layer.name() == config['lower_name']:
                    lower_layer = layer

            if upper_layer is None or lower_layer is None:
                continue

            upper_idx = upper_layer.fields().indexOf('slope_id')
            lower_idx = lower_layer.fields().indexOf('slope_id')
            if upper_idx < 0 or lower_idx < 0:
                continue

            lower_guids = set()
            for f in lower_layer.getFeatures():
                guid = f['slope_id']
                if guid:
                    lower_guids.add(guid)

            for f in upper_layer.getFeatures():
                guid = f['slope_id']
                if guid and guid not in lower_guids:
                    setattr(self, flag_attr, guid)
                    break

    def cancel_unfinished_slope(self, group_id):
        """Explicitly cancel an unfinished slope operation for the given type."""
        flag_attr = (
            'unreinforced_slope_top_alone_GUID'
            if group_id == 'g9'
            else 'reinforced_slope_top_alone_GUID'
        )
        guid = getattr(self, flag_attr, '')
        if not guid:
            return False

        config = _SLOPE_CONFIG.get(group_id)
        if not config:
            return False

        project = QgsProject.instance()
        upper_layer = None
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.name() == config['upper_name']
                    and layer.customProperty('topo_ua/slope_layer') == 'true'):
                upper_layer = layer
                break

        if upper_layer is not None and upper_layer.isEditable():
            upper_layer.startEditing()
            to_delete = [f.id() for f in upper_layer.getFeatures()
                         if f['slope_id'] == guid]
            if to_delete:
                upper_layer.deleteFeatures(to_delete)
            upper_layer.commitChanges()

        setattr(self, flag_attr, '')

        if self._slope_digitizer is not None:
            self._slope_digitizer._cleanup()
            self._slope_digitizer = None

        slope_type = (
            'неукріплений' if group_id == 'g9' else 'укріплений')
        QMessageBox.information(
            None, 'topo_ua',
            f'Створення укосу {slope_type} скасовано. '
            f'Верхня лінія видалена.')
        return True

    def _on_map_tool_set(self, new_tool, old_tool):
        """Перехоплення зміни інструменту мапи.

        Якщо користувач вручну активує стандартний інструмент QGIS
        «Додати лінійний об'єкт» (QgsMapToolDigitizeFeature) на одному з
        чотирьох шарів укосів, повертає попередній інструмент і запускає
        алгоритм _SlopeDigitizer замість стандартного оцифрування.

        Захист від рекурсивного виклику: при зміні інструменту всередині
        обробника (коли ми ставимо старий інструмент назад) сигнал mapToolSet
        емітується знову — _map_tool_set_guard запобігає повторному входженню.

        Захист від внутрішнього виклику: _SlopeDigitizer._start_editing()
        сам викликає actionAddFeature().trigger(), що призводить до зміни
        інструменту. Прапор _slope_internal_activation встановлюється перед
        таким викликом і скидається після, щоб обробник не перехоплював його.
        """
        if self._map_tool_set_guard:
            return

        if self._slope_internal_activation:
            return

        if new_tool is None:
            return

        # Перевіряємо, чи це стандартний інструмент «Додати лінійний об'єкт»
        from qgis.gui import QgsMapToolDigitizeFeature
        if not isinstance(new_tool, QgsMapToolDigitizeFeature):
            return

        # Отримуємо активний шар
        if self._iface is None:
            return
        active_layer = self._iface.activeLayer()
        if active_layer is None:
            return

        # Шукаємо групу за ім'ям шару
        group_id = _SLOPE_LAYER_TO_GROUP.get(active_layer.name())
        if group_id is None:
            # Це не шар укосу — дозволяємо QGIS працювати як звичайно
            return

        # Не перехоплюємо, якщо _SlopeDigitizer уже активний
        if self._slope_digitizer is not None:
            return

        # Встановлюємо守цю перед зміною інструменту
        self._map_tool_set_guard = True
        try:
            # Повертаємо попередній безпечний інструмент (наприклад, Pan)
            canvas = self._iface.mapCanvas()
            if canvas is not None and old_tool is not None:
                canvas.setMapTool(old_tool)

            # Запускаємо існуючий алгоритм створення укосу
            _debug(
                f'_on_map_tool_set: перехоплено Add Feature для '
                f'{active_layer.name()} (група={group_id})')
            self._start_slope_digitizing(group_id)
        finally:
            self._map_tool_set_guard = False

    def _start_slope_digitizing(self, group_id):
        """Start two-step slope line digitizing for g9/g10 groups (page 10.5)."""
        _debug(f'_start_slope_digitizing: group={group_id}')
        self._slope_digitizer = _SlopeDigitizer(self, group_id)
        if not self._slope_digitizer.start():
            self._slope_digitizer = None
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
    """Manages two-step slope line digitizing (upper then lower) with GUID linking."""

    def __init__(self, dockwidget, group_id):
        self.dockwidget = dockwidget
        self.group_id = group_id
        self.upper_layer = None
        self.lower_layer = None
        self._step = None  # 'upper' or 'lower'
        self._feature_added = False
        self._current_layer = None  # layer currently being edited
        self._deleted_signal_ids = []
        self.slope_id = None  # GUID for current operation
        self._boundary_layers = []  # visualization layers for boundary polygons

    @property
    def _top_alone_flag_attr(self):
        """Return the flag attribute name on the dockwidget for this slope type."""
        return (
            'unreinforced_slope_top_alone_GUID'
            if self.group_id == 'g9'
            else 'reinforced_slope_top_alone_GUID'
        )

    def _get_top_alone_guid(self):
        return getattr(self.dockwidget, self._top_alone_flag_attr, '')

    def _set_top_alone_guid(self, guid):
        setattr(self.dockwidget, self._top_alone_flag_attr, guid)

    def start(self):
        """Start the two-step slope digitizing process."""
        project = QgsProject.instance()
        config = _SLOPE_CONFIG.get(self.group_id)
        if not config:
            _debug(f'_SlopeDigitizer: unknown group {self.group_id}')
            return False

        # Block if an unfinished slope of this type already exists
        existing_guid = self._get_top_alone_guid()
        if existing_guid:
            slope_type = (
                'неукріплений' if self.group_id == 'g9' else 'укріплений')
            QMessageBox.warning(
                None, 'topo_ua',
                f'Не можна створити новий укіс {slope_type}: '
                f'попередній укіс ще не завершено. '
                f'Завершіть або скасуйте поточну операцію.')
            return False

        # Create lower layer first, then upper layer — so upper appears on top
        # in the QGIS layer tree.
        self.lower_layer = self._get_or_create_layer(
            config['lower_name'], project)
        self.upper_layer = self._get_or_create_layer(
            config['upper_name'], project)

        if not self.upper_layer or not self.lower_layer:
            return False

        self._connect_deletion_signals()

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

    def _get_or_create_layer(self, name, project):
        """Get existing slope layer or create a new one in GPKG."""
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.name() == name
                    and layer.customProperty('topo_ua/slope_layer') == 'true'):
                _debug(f'_SlopeDigitizer: existing layer {name}')
                self._ensure_slope_id_field(layer)
                return layer

        specification = {
            'name': name,
            'geometry': 'LineString',
            'fields': [
                {'name': 'slope_id', 'type': 'string'}
            ]
        }

        layer = self.dockwidget._layer_manager._create_memory_layer(
            specification, project.crs(), f'slope_{self.group_id}')
        if layer is None:
            return None

        layer.updateFields()

        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        error = self.dockwidget._layer_manager._write_layer(
            layer, gpkg_path, name)
        if error:
            self.dockwidget._layer_manager._error(
                f'Не вдалося зберегти шар {name}: {error}')
            return None

        stored_layer = QgsVectorLayer(
            f'{gpkg_path}|layername={name}', name, 'ogr')
        if not stored_layer.isValid():
            self.dockwidget._layer_manager._error(
                f'Створений шар GeoPackage недоступний: {name}')
            return None

        stored_layer.setCustomProperty('topo_ua/slope_layer', 'true')
        stored_layer.setCustomProperty('topo_ua/gpkg_path', str(gpkg_path))

        self._set_layer_style(stored_layer, name)

        project.addMapLayer(stored_layer)
        self.dockwidget._layer_manager._connect_layer(stored_layer)

        _debug(f'_SlopeDigitizer: created layer {name}')
        return stored_layer

    def _ensure_slope_id_field(self, layer):
        """Ensure slope_id field exists on an existing layer."""
        if layer.fields().indexOf('slope_id') < 0:
            layer.dataProvider().addAttributes(
                [QgsField('slope_id', QVariant.String)])
            layer.updateFields()

    def _set_layer_style(self, layer, name):
        """Set line style based on name: upper=solid, lower=dot."""
        is_upper = 'верх' in name.lower()
        if is_upper:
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

    def _connect_deletion_signals(self):
        """Connect deletion signals for cascade deletion (upper -> lower)."""
        for layer in (self.upper_layer, self.lower_layer):
            if layer is not None:
                signal_id = layer.featureDeleted.connect(
                    lambda fid, l=layer: self._on_features_deleted(l, fid))
                self._deleted_signal_ids.append((layer, signal_id))

    def _disconnect_deletion_signals(self):
        for layer, signal_id in self._deleted_signal_ids:
            try:
                layer.featureDeleted.disconnect(signal_id)
            except (TypeError, RuntimeError):
                pass
        self._deleted_signal_ids.clear()

    def _on_features_deleted(self, layer, fid):
        """Handle feature deletion: cascade from upper to lower only."""
        if not self.upper_layer or not self.lower_layer:
            return

        config = _SLOPE_CONFIG.get(self.group_id)
        if not config:
            return

        is_upper = layer.name() == config['upper_name']

        # Only cascade from upper to lower; never delete upper when lower is deleted
        if not is_upper:
            return

        feat = layer.getFeature(fid)
        if not feat.isValid():
            return
        slope_id_val = feat['slope_id']
        if not slope_id_val:
            return

        pair_layer = self._find_pair_layer(layer)
        if pair_layer is None:
            return

        idx = pair_layer.fields().indexOf('slope_id')
        if idx < 0:
            return

        field_name = pair_layer.fields()[idx].name()
        expr = f'"{field_name}" = \'{slope_id_val}\''
        to_delete = [f.id() for f in pair_layer.getFeatures(expr)]

        if to_delete:
            pair_layer.startEditing()
            pair_layer.deleteFeatures(to_delete)
            pair_layer.commitChanges()

    def _find_pair_layer(self, layer):
        """Return the paired layer (upper if lower, lower if upper)."""
        project = QgsProject.instance()
        config = _SLOPE_CONFIG.get(self.group_id)
        if not config:
            return None

        is_upper = layer.name() == config['upper_name']
        target_name = config['lower_name'] if is_upper else config['upper_name']

        for l in project.mapLayers().values():
            if (isinstance(l, QgsVectorLayer) and l.isValid()
                    and l.name() == target_name
                    and l.customProperty('topo_ua/slope_layer') == 'true'):
                return l
        return None

    def _guid_exists(self, guid_val):
        """Check if GUID already exists in any slope layer."""
        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if not (isinstance(layer, QgsVectorLayer) and layer.isValid()):
                continue
            if layer.customProperty('topo_ua/slope_layer') != 'true':
                continue
            idx = layer.fields().indexOf('slope_id')
            if idx < 0:
                continue
            for feat in layer.getFeatures():
                if feat['slope_id'] == guid_val:
                    return True
        return False

    def _compute_segment_boundary_polygons(self):
        """Compute per-segment boundary polygons from upper and lower line features.

        For each segment P_i→P_{i+1} of the upper line:
        - Bounded by ray from P_i (if i>0) towards lower line
        - Bounded by ray from P_{i+1} (if i<n-1) towards lower line
        - Upper segment P_i→P_{i+1}
        - Portion of lower line between ray intersections

        Ray angle per spec:
        - 90° if internal angle > 180°
        - 90° − α/2 if internal angle = 180° − α (α > 0)
        """
        if not self.upper_layer or not self.lower_layer:
            return []

        upper_feats = list(self.upper_layer.getFeatures())
        lower_feats = list(self.lower_layer.getFeatures())

        if not upper_feats or not lower_feats:
            return []

        upper_geom = upper_feats[0].geometry()
        lower_geom = lower_feats[0].geometry()

        if upper_geom is None or lower_geom is None:
            return []
        if upper_geom.isEmpty() or lower_geom.isEmpty():
            return []

        upper_pts = upper_geom.asPolyline()
        lower_pts = lower_geom.asPolyline()

        if len(upper_pts) < 2 or len(lower_pts) < 2:
            return []

        polygons = []
        n = len(upper_pts)
        import math

        # Compute ray angles per segment endpoint:
        #   ray_end[i]   = ray from P_i for segment ENDING at P_i (P_{i-1}→P_i)
        #   ray_start[i] = ray from P_i for segment STARTING at P_i (P_i→P_{i+1})
        # These are different rays, so consecutive segment polygons have
        # different intersection points on the lower line → breaks there.
        ray_end = {}
        ray_start = {}
        for i in range(1, n - 1):
            ray_end[i] = self._compute_vertex_ray_angle(
                upper_pts, i, lower_geom, incoming=True)
            ray_start[i] = self._compute_vertex_ray_angle(
                upper_pts, i, lower_geom, incoming=False)

        # For each segment P_i→P_{i+1}, build sub-polygon
        for i in range(n - 1):
            p_start = upper_pts[i]
            p_end = upper_pts[i + 1]

            ring = []

            # Start at P_start (P_i)
            ring.append(QgsPointXY(p_start.x(), p_start.y()))

            # Add P_end (P_{i+1})
            ring.append(QgsPointXY(p_end.x(), p_end.y()))

            # Ray hit at P_end (divider at end of segment → use ray_end)
            hit_end = None
            if (i + 1) in ray_end:
                hit_end = self._cast_ray_to_lower(
                    p_end, ray_end[i + 1], lower_geom)
                if hit_end:
                    ring.append(QgsPointXY(hit_end.x(), hit_end.y()))

            # Compute hit_start but don't add to ring yet (use ray_start)
            hit_start = None
            if i in ray_start:
                hit_start = self._cast_ray_to_lower(
                    p_start, ray_start[i], lower_geom)

            # Traverse lower line between hits
            if hit_end and hit_start:
                # Both hits exist - add hit_end, traverse lower line between
                # hits following lower line geometry, then add hit_start.
                # This creates proper outer contour along lower line.
                ring.append(QgsPointXY(hit_end.x(), hit_end.y()))
                idx_end = self._nearest_point_index_on_line(lower_pts, hit_end)
                idx_start = self._nearest_point_index_on_line(
                    lower_pts, hit_start)
                # Traverse from hit_end towards hit_start along lower line
                if idx_end < idx_start:
                    for j in range(idx_end + 1, idx_start + 1):
                        pt = lower_pts[j]
                        ring.append(QgsPointXY(pt.x(), pt.y()))
                elif idx_end > idx_start:
                    for j in range(idx_end - 1, idx_start - 1, -1):
                        pt = lower_pts[j]
                        ring.append(QgsPointXY(pt.x(), pt.y()))
                ring.append(QgsPointXY(hit_start.x(), hit_start.y()))
            elif hit_end:
                # Only end hit - traverse lower line from hit_end towards P_start
                ring.append(QgsPointXY(hit_end.x(), hit_end.y()))
                idx_end = self._nearest_point_index_on_line(lower_pts, hit_end)
                idx_start = self._nearest_point_index_on_line(lower_pts, p_start)
                if idx_end < idx_start:
                    for j in range(idx_end + 1, idx_start + 1):
                        pt = lower_pts[j]
                        ring.append(QgsPointXY(pt.x(), pt.y()))
                elif idx_end > idx_start:
                    for j in range(idx_end - 1, idx_start - 1, -1):
                        pt = lower_pts[j]
                        ring.append(QgsPointXY(pt.x(), pt.y()))
            elif hit_start:
                # Only start hit - traverse lower line from nearest to P_end towards hit_start
                idx_start = self._nearest_point_index_on_line(lower_pts, p_end)
                idx_hit = self._nearest_point_index_on_line(lower_pts, hit_start)
                ring.append(QgsPointXY(lower_pts[idx_start].x(), lower_pts[idx_start].y()))
                if idx_start < idx_hit:
                    for j in range(idx_start + 1, idx_hit + 1):
                        pt = lower_pts[j]
                        ring.append(QgsPointXY(pt.x(), pt.y()))
                elif idx_start > idx_hit:
                    for j in range(idx_start - 1, idx_hit - 1, -1):
                        pt = lower_pts[j]
                        ring.append(QgsPointXY(pt.x(), pt.y()))
                ring.append(QgsPointXY(hit_start.x(), hit_start.y()))

            # Close ring back to P_start
            ring.append(QgsPointXY(p_start.x(), p_start.y()))

            polygons.append(QgsGeometry.fromPolygonXY([ring]))

        return polygons

    def _compute_vertex_ray_angle(self, upper_pts, i, lower_geom, incoming=True):
        """Compute ray angle at vertex P_i per spec.

        - 90° if internal angle > 180° (convex/reflex)
        - 90° − α/2 if internal angle = 180° − α (α > 0, concave)

        Direction: from upper line towards lower line.

        Parameters:
        - incoming=True: ray from P_i for segment ENDING at P_i (P_{i-1}→P_i)
          - Uses v_prev direction (segment entering P_i)
        - incoming=False: ray from P_i for segment STARTING at P_i (P_i→P_{i+1})
          - Uses v_next direction (segment leaving P_i)

        This allows consecutive segment polygons to have different ray
        intersection points on the lower line → breaks between them.
        """
        import math

        # v_prev: segment P_{i-1}→P_i (entering P_i)
        # v_next: segment P_i→P_{i+1} (leaving P_i)
        v_prev_x = upper_pts[i].x() - upper_pts[i - 1].x()
        v_prev_y = upper_pts[i].y() - upper_pts[i - 1].y()
        v_next_x = upper_pts[i + 1].x() - upper_pts[i].x()
        v_next_y = upper_pts[i + 1].y() - upper_pts[i].y()

        len_prev = math.sqrt(v_prev_x ** 2 + v_prev_y ** 2)
        len_next = math.sqrt(v_next_x ** 2 + v_next_y ** 2)
        if len_prev == 0 or len_next == 0:
            return 90.0

        v_prev_x /= len_prev
        v_prev_y /= len_prev
        v_next_x /= len_next
        v_next_y /= len_next

        # Choose direction vector based on incoming/outgoing
        if incoming:
            v_x = v_prev_x
            v_y = v_prev_y
        else:
            v_x = v_next_x
            v_y = v_next_y

        # Determine which side lower line is on relative to v direction
        left_perp_x = -v_y
        left_perp_y = v_x

        test_pt_left = QgsPointXY(
            upper_pts[i].x() + left_perp_x * 0.1,
            upper_pts[i].y() + left_perp_y * 0.1)
        dist_left = lower_geom.distance(
            QgsGeometry.fromPointXY(test_pt_left))

        test_pt_right = QgsPointXY(
            upper_pts[i].x() - left_perp_x * 0.1,
            upper_pts[i].y() - left_perp_y * 0.1)
        dist_right = lower_geom.distance(
            QgsGeometry.fromPointXY(test_pt_right))

        lower_on_left = dist_left < dist_right

        # Compute turning angle between v_prev and v_next [0°, 180°]
        dot = v_prev_x * v_next_x + v_prev_y * v_next_y
        dot = max(-1.0, min(1.0, dot))
        turning_angle = math.degrees(math.acos(dot))

        # Cross product to determine turn direction
        cross = v_prev_x * v_next_y - v_prev_y * v_next_x

        # Determine internal angle inside boundary polygon
        if lower_on_left:
            if cross > 0:
                # Left turn (towards lower line) → concave → internal < 180°
                internal_angle = turning_angle
            else:
                # Right turn (away from lower line) → convex → internal > 180°
                internal_angle = 360.0 - turning_angle
        else:
            if cross < 0:
                # Right turn (towards lower line) → concave → internal < 180°
                internal_angle = turning_angle
            else:
                # Left turn (away from lower line) → convex → internal > 180°
                internal_angle = 360.0 - turning_angle

        # Ray angle per spec
        # Base direction: perpendicular to v pointing towards lower line
        perp_x = -v_y
        perp_y = v_x
        if not lower_on_left:
            perp_x = -perp_x
            perp_y = -perp_y
        base_angle = math.degrees(math.atan2(perp_y, perp_x))

        if internal_angle > 180.0:
            # Convex/reflex: ray at 90° (perpendicular to v towards lower line)
            final_angle = base_angle
            # Verify ray points towards lower line
            test_pt = QgsPointXY(
                upper_pts[i].x() + math.cos(math.radians(final_angle)) * 1.0,
                upper_pts[i].y() + math.sin(math.radians(final_angle)) * 1.0)
            dist_ray = lower_geom.distance(
                QgsGeometry.fromPointXY(test_pt))
            dist_start = lower_geom.distance(
                QgsGeometry.fromPointXY(upper_pts[i]))
            if dist_ray > dist_start:
                # Ray moves away from lower line, flip by 180°
                final_angle = (final_angle + 180.0) % 360.0
        else:
            # Direction from P_i to P_{i-1} (reverse of v_prev)
            to_prev_x = -v_prev_x
            to_prev_y = -v_prev_y
            # Direction from P_i to P_{i+1} (v_next)
            to_next_x = v_next_x
            to_next_y = v_next_y

            # Sum vectors to get internal angle bisector direction
            bisector_x = to_prev_x + to_next_x
            bisector_y = to_prev_y + to_next_y

            bisector_len = math.sqrt(bisector_x ** 2 + bisector_y ** 2)
            if bisector_len > 0:
                bisector_x /= bisector_len
                bisector_y /= bisector_len

                # Check if bisector points towards lower line
                test_pt = QgsPointXY(
                    upper_pts[i].x() + bisector_x * 0.1,
                    upper_pts[i].y() + bisector_y * 0.1)
                dist_bisector = lower_geom.distance(
                    QgsGeometry.fromPointXY(test_pt))

                test_pt_opp = QgsPointXY(
                    upper_pts[i].x() - bisector_x * 0.1,
                    upper_pts[i].y() - bisector_y * 0.1)
                dist_opp = lower_geom.distance(
                    QgsGeometry.fromPointXY(test_pt_opp))

                if dist_opp < dist_bisector:
                    # Bisector points away from lower line, flip it
                    bisector_x = -bisector_x
                    bisector_y = -bisector_y

                final_angle = math.degrees(math.atan2(bisector_y, bisector_x))
            else:
                # Segments are opposite directions, use perpendicular
                final_angle = base_angle

        # Normalize to [0, 360)
        final_angle = final_angle % 360.0

        return final_angle

    def _cast_ray_to_lower(self, start_pt, angle_deg, lower_geom):
        """Cast ray from start_pt at angle_deg degrees, find nearest
        intersection with lower line geometry."""
        import math

        if angle_deg is None:
            return None

        # Create a long ray line from start_pt
        length = 10000.0  # map units, should be long enough
        angle_rad = math.radians(angle_deg)
        end_x = start_pt.x() + length * math.cos(angle_rad)
        end_y = start_pt.y() + length * math.sin(angle_rad)

        ray_geom = QgsGeometry.fromPolylineXY([
            QgsPointXY(start_pt.x(), start_pt.y()),
            QgsPointXY(end_x, end_y)
        ])

        if not ray_geom.intersects(lower_geom):
            return None

        intersection = ray_geom.intersection(lower_geom)
        if intersection.isEmpty():
            return None

        # Collect all intersection points
        pts = []
        if intersection.isMultipart():
            for part in intersection.asGeometryCollection():
                if part.type() == QgsWkbTypes.PointGeometry:
                    p = part.asPoint()
                    pts.append(QgsPointXY(p.x(), p.y()))
        else:
            if intersection.type() == QgsWkbTypes.PointGeometry:
                p = intersection.asPoint()
                pts.append(QgsPointXY(p.x(), p.y()))

        if not pts:
            return None

        # Return nearest intersection to start_pt
        nearest = min(
            pts,
            key=lambda p: (p.x() - start_pt.x()) ** 2
            + (p.y() - start_pt.y()) ** 2)
        return QgsPointXY(nearest.x(), nearest.y())

    def _nearest_point_index_on_line(self, pts, target_pt):
        """Find index of point in pts nearest to target_pt."""
        import math
        best_idx = 0
        best_dist = float('inf')
        for i, pt in enumerate(pts):
            d = math.hypot(pt.x() - target_pt.x(), pt.y() - target_pt.y())
            if d < best_dist:
                best_dist = d
                best_idx = i
        return best_idx

    def _show_segment_boundary_polygons(self):
        """Create and show per-segment boundary polygon visualization layers.

        Style: gray semi-transparent fill, black outline, thin line.
        One layer per segment, named topo_ua_boundary_<group>_seg<i>.
        """
        QgsMessageLog.logMessage(
            f'topo_ua_SLOPE_DEBUG | _show_segment_boundary_polygons ENTRY | '
            f'upper_layer={self.upper_layer.name() if self.upper_layer else None} '
            f'({_short_layer_id(self.upper_layer.id()) if self.upper_layer else None}), '
            f'lower_layer={self.lower_layer.name() if self.lower_layer else None} '
            f'({_short_layer_id(self.lower_layer.id()) if self.lower_layer else None}), '
            f'slope_id={self.slope_id}',
            'topo_ua_SLOPE_DEBUG')

        polygons = self._compute_segment_boundary_polygons()
        if not polygons:
            QgsMessageLog.logMessage(
                'topo_ua_SLOPE_DEBUG | _show_segment_boundary_polygons FAIL | '
                'no polygons computed',
                'topo_ua_SLOPE_DEBUG')
            return

        project = QgsProject.instance()
        self._remove_boundary_polygons()

        for idx, geom in enumerate(polygons):
            if geom is None or geom.isEmpty():
                continue

            layer = QgsVectorLayer(
                'Polygon?crs=' + project.crs().authid(),
                f'topo_ua_boundary_{self.group_id}_seg{idx}', 'memory')
            layer.setCustomProperty('topo_ua/boundary_polygon', 'true')

            pr = layer.dataProvider()
            pr.addAttributes([QgsField('slope_id', QtCore.QVariant.String)])
            layer.updateFields()

            feat = QgsFeature()
            feat.setGeometry(geom)
            feat.setAttributes([self.slope_id or ''])
            pr.addFeature(feat)

            # Style: gray semi-transparent fill, black outline, thin line
            symbol = QgsFillSymbol.createSimple({
                'color': '128,128,128,100',
                'color_border': '0,0,0',
                'width_border': '0.2',
                'joinstyle': 'round',
            })
            layer.renderer().setSymbol(symbol)
            layer.triggerRepaint()

            project.addMapLayer(layer)
            self._boundary_layers.append(layer)

        QgsMessageLog.logMessage(
            f'topo_ua_SLOPE_DEBUG | _show_segment_boundary_polygons OK | '
            f'layers={len(self._boundary_layers)}, group={self.group_id}',
            'topo_ua_SLOPE_DEBUG')

    def _remove_boundary_polygons(self):
        """Remove all boundary polygon visualization layers."""
        for layer in self._boundary_layers:
            project = QgsProject.instance()
            project.removeMapLayer(layer.id())
        self._boundary_layers.clear()

    def _start_editing(self, layer):
        """Start standard QGIS editing on layer and activate digitizing tool."""
        if layer is None:
            QgsMessageLog.logMessage(
                'topo_ua_SLOPE_DEBUG | _start_editing ENTRY | layer=None | '
                'Cannot proceed — layer is None.',
                'topo_ua_SLOPE_DEBUG')
            QMessageBox.warning(
                None, 'topo_ua',
                'Шар для оцифрування не доступний. Операцію скасовано.')
            self._cleanup()
            return

        try:
            project = QgsProject.instance()
            all_layers = list(project.mapLayers().values())
            active_layer = self.dockwidget._iface.activeLayer()
            selected_layer = active_layer

            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _start_editing ENTRY | '
                f'target_layer={layer.name()}, target_id={_short_layer_id(layer.id())}, '
                f'target_valid={layer.isValid()}, '
                f'target_editable={layer.isEditable()}, '
                f'target_geom={QgsWkbTypes.displayString(layer.wkbType())}, '
                f'target_in_project={layer in all_layers}, '
                f'activeLayer={active_layer.name() if active_layer else None} '
                f'({_short_layer_id(active_layer.id()) if active_layer else None}), '
                f'selected_layer={selected_layer.name() if selected_layer else None} '
                f'({_short_layer_id(selected_layer.id()) if selected_layer else None})',
                'topo_ua_SLOPE_DEBUG')

            # Disconnect editingStopped from previous layer if any
            if self._current_layer is not None:
                try:
                    self._current_layer.editingStopped.disconnect(
                        self._on_editing_stopped)
                except (TypeError, RuntimeError):
                    pass

            self._current_layer = layer

            # Make this layer the active layer in the project tree
            self.dockwidget._iface.setActiveLayer(layer)
            active_after_set = self.dockwidget._iface.activeLayer()
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _start_editing AFTER_SET_ACTIVE | '
                f'setActiveLayer called on {layer.name()}, '
                f'activeLayer after set={active_after_set.name() if active_after_set else None} '
                f'({_short_layer_id(active_after_set.id()) if active_after_set else None}), '
                f'match={active_after_set == layer}',
                'topo_ua_SLOPE_DEBUG')

            layer.startEditing()
            editable = layer.isEditable()
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _start_editing AFTER_START_EDITING | '
                f'layer={layer.name()}, isEditable={editable}',
                'topo_ua_SLOPE_DEBUG')

            self._feature_added = False
            layer.featureAdded.connect(self._on_feature_added)
            layer.editingStopped.connect(self._on_editing_stopped)

            # Activate the QGIS digitizing tool (Add Feature) for this layer
            add_feature_action = getattr(
                self.dockwidget._iface, 'actionAddFeature', None)
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _start_editing BEFORE_ADD_FEATURE | '
                f'actionAddFeature available={add_feature_action is not None}',
                'topo_ua_SLOPE_DEBUG')
            if callable(add_feature_action):
                action = add_feature_action()
                QgsMessageLog.logMessage(
                    f'topo_ua_SLOPE_DEBUG | _start_editing AFTER_ADD_FEATURE_GET | '
                    f'action returned={action is not None}',
                    'topo_ua_SLOPE_DEBUG')
                if action is not None:
                    # Встановлюємо прапор внутрішньої активації, щоб
                    # _on_map_tool_set не перехоплював цей виклик
                    self.dockwidget._slope_internal_activation = True
                    try:
                        action.trigger()
                    finally:
                        self.dockwidget._slope_internal_activation = False
                    active_after_trigger = self.dockwidget._iface.activeLayer()
                    QgsMessageLog.logMessage(
                        f'topo_ua_SLOPE_DEBUG | _start_editing AFTER_TRIGGER | '
                        f'activeLayer={active_after_trigger.name() if active_after_trigger else None} '
                        f'({_short_layer_id(active_after_trigger.id()) if active_after_trigger else None}), '
                        f'match={active_after_trigger == layer}',
                        'topo_ua_SLOPE_DEBUG')

            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _start_editing EXIT | '
                f'editing started on {layer.name()}, step={self._step}',
                'topo_ua_SLOPE_DEBUG')
        except Exception:
            QgsMessageLog.logMessage(
                'topo_ua_SLOPE_DEBUG | _start_editing EXCEPTION | '
                f'{traceback.format_exc()}',
                'topo_ua_SLOPE_DEBUG')
            raise

    def _prepare_lower_layer(self):
        """Prepare the lower layer for digitizing: set active, start editing,
        activate digitizing tool. Returns True on success."""
        try:
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer ENTRY | '
                f'self.lower_layer={self.lower_layer}',
                'topo_ua_SLOPE_DEBUG')
            if self.lower_layer is None:
                QgsMessageLog.logMessage(
                    'topo_ua_SLOPE_DEBUG | _prepare_lower_layer FAIL | '
                    'self.lower_layer is None',
                    'topo_ua_SLOPE_DEBUG')
                return False

            lower = self.lower_layer
            project = QgsProject.instance()
            all_layers = list(project.mapLayers().values())
            active_layer_before = self.dockwidget._iface.activeLayer()

            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer LAYER_INFO | '
                f'lower_name={lower.name()}, lower_id={_short_layer_id(lower.id())}, '
                f'isValid={lower.isValid()}, '
                f'isEditable={lower.isEditable()}, '
                f'geom={QgsWkbTypes.displayString(lower.wkbType())}, '
                f'in_project={lower in all_layers}, '
                f'project_layers={[l.name() for l in all_layers]}, '
                f'activeLayer_before={active_layer_before.name() if active_layer_before else None} '
                f'({_short_layer_id(active_layer_before.id()) if active_layer_before else None})',
                'topo_ua_SLOPE_DEBUG')

            provider_capabilities = lower.dataProvider().capabilities()
            can_edit = bool(
                provider_capabilities & QgsVectorDataProvider.AddFeatures)
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer PROVIDER | '
                f'capabilities={provider_capabilities}, '
                f'can_add_features={can_edit}',
                'topo_ua_SLOPE_DEBUG')

            # Stop editing upper layer if it is still in editing mode
            if (self.upper_layer is not None
                    and self.upper_layer.isEditable()):
                QgsMessageLog.logMessage(
                    f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer COMMIT_UPPER | '
                    f'committing upper_layer={self.upper_layer.name()} '
                    f'({_short_layer_id(self.upper_layer.id())})',
                    'topo_ua_SLOPE_DEBUG')
                self.upper_layer.commitChanges()

            self._step = 'lower'
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer CALL_START_EDITING | '
                f'calling _start_editing on {lower.name()} ({_short_layer_id(lower.id())})',
                'topo_ua_SLOPE_DEBUG')
            self._start_editing(lower)

            # Verify the layer is active and editable
            active_layer_after = self.dockwidget._iface.activeLayer()
            editable_after = lower.isEditable()
            active_match = (active_layer_after == lower)
            QgsMessageLog.logMessage(
                f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer AFTER_START_EDITING | '
                f'isEditable={editable_after}, '
                f'activeLayer={active_layer_after.name() if active_layer_after else None} '
                f'({_short_layer_id(active_layer_after.id()) if active_layer_after else None}), '
                f'target={lower.name()} ({_short_layer_id(lower.id())}), '
                f'match={active_match}',
                'topo_ua_SLOPE_DEBUG')

            if (not editable_after or not active_match):
                QgsMessageLog.logMessage(
                    f'topo_ua_SLOPE_DEBUG | _prepare_lower_layer FAIL | '
                    f'isEditable={editable_after}, active_match={active_match}',
                    'topo_ua_SLOPE_DEBUG')
                return False

            QgsMessageLog.logMessage(
                'topo_ua_SLOPE_DEBUG | _prepare_lower_layer OK',
                'topo_ua_SLOPE_DEBUG')
            return True
        except Exception:
            QgsMessageLog.logMessage(
                'topo_ua_SLOPE_DEBUG | _prepare_lower_layer EXCEPTION | '
                f'{traceback.format_exc()}',
                'topo_ua_SLOPE_DEBUG')
            raise

    def _on_feature_added(self, fid):
        """Handle feature added during digitizing."""
        self._feature_added = True
        layer = self._current_layer
        try:
            layer.featureAdded.disconnect(self._on_feature_added)
        except TypeError:
            pass

        if self._step == 'upper':
            # Generate globally unique GUID not dependent on fid
            self.slope_id = str(uuid4())

            # Check for GUID collision before committing
            if self._guid_exists(self.slope_id):
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Не вдалося згенерувати унікальний ідентифікатор укосу. '
                    'Операцію скасовано.')
                self._cleanup()
                return

            self._commit_upper(layer, fid)
        elif self._step == 'lower':
            # Use GUID from the flag (set when upper was saved)
            self.slope_id = self._get_top_alone_guid()
            if not self.slope_id:
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Ідентифікатор укосу втрачено. Операцію скасовано.')
                self._cleanup()
                return
            self._commit_lower(layer, fid)

    def _commit_upper(self, layer, fid):
        """Save upper feature with GUID slope_id, set flag, prepare lower."""
        idx = layer.fields().indexOf('slope_id')
        if idx >= 0:
            layer.changeAttributeValue(fid, idx, self.slope_id)

        # commitChanges() emits editingStopped → _on_editing_stopped →
        # _cleanup(), which clears self.slope_id and self.lower_layer.
        # Save references before they are wiped.
        slope_id = self.slope_id
        lower_layer = self.lower_layer

        if not layer.commitChanges():
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося зберегти верхню лінію укосу.')
            self._cleanup()
            return

        # Restore instance attributes cleared by _cleanup() during commitChanges()
        self.slope_id = slope_id
        self.upper_layer = layer
        if self.lower_layer is None and lower_layer is not None:
            self.lower_layer = lower_layer

        # Save GUID to the dockwidget flag for this slope type
        self._set_top_alone_guid(slope_id)

        QgsMessageLog.logMessage(
            f'topo_ua_SLOPE_DEBUG | _commit_upper AFTER_COMMIT | '
            f'upper_layer={layer.name()} ({_short_layer_id(layer.id())}), '
            f'slope_id={slope_id}, '
            f'lower_layer={lower_layer.name() if lower_layer else None} '
            f'({_short_layer_id(lower_layer.id()) if lower_layer else None}), '
            f'flag_set={self._get_top_alone_guid()}',
            'topo_ua_SLOPE_DEBUG')

        # Show confirmation message first; prepare the lower layer only after
        # the user clicks OK, so the digitizing tool stays active.
        QMessageBox.information(
            None, 'topo_ua',
            'Завершено створення верхньої лінії укосу.\n\n'
            'Тепер треба створити лінію нижньої межі укосу, '
            'яка повинна починатись біля кінця верхньої лінії укосу.')

        QgsMessageLog.logMessage(
            f'topo_ua_SLOPE_DEBUG | _commit_upper AFTER_OK_DIALOG | '
            f'user clicked OK, proceeding to _prepare_lower_layer',
            'topo_ua_SLOPE_DEBUG')

        # Prepare the lower layer for digitizing after user confirmation
        if not self._prepare_lower_layer():
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося підготувати шар нижньої лінії для оцифрування. '
                'Верхню лінію збережено, але низу ще немає. '
                'Оберіть шар нижньої лінії вручну та увімкніть редагування.')
            return
        _debug(f'_SlopeDigitizer: upper committed, step=lower')

    def _commit_lower(self, layer, fid):
        """Save lower feature with GUID from flag, then clear flag."""
        # Save references before commitChanges() — it triggers editingStopped
        # signal → _on_editing_stopped → _cleanup(), which clears instance
        # attributes including self.upper_layer and self.lower_layer.
        slope_id = self.slope_id
        upper_layer = self.upper_layer
        lower_layer = self.lower_layer

        QgsMessageLog.logMessage(
            f'topo_ua_SLOPE_DEBUG | _commit_lower ENTRY | '
            f'layer={layer.name()} ({_short_layer_id(layer.id())}), '
            f'slope_id={slope_id}, '
            f'upper_layer={upper_layer.name() if upper_layer else None} '
            f'({_short_layer_id(upper_layer.id()) if upper_layer else None}), '
            f'lower_layer={lower_layer.name() if lower_layer else None} '
            f'({_short_layer_id(lower_layer.id()) if lower_layer else None})',
            'topo_ua_SLOPE_DEBUG')

        idx = layer.fields().indexOf('slope_id')
        if idx >= 0:
            layer.changeAttributeValue(fid, idx, slope_id)

        if layer.commitChanges():
            # Restore layer references cleared by _cleanup() during commitChanges()
            self.upper_layer = upper_layer
            self.lower_layer = lower_layer

            # Clear the flag — pair is complete
            self._set_top_alone_guid('')
            QMessageBox.information(None, 'topo_ua',
                'Обидві лінії укосу збережено.')
            # Show segment boundary polygons after both lines are saved
            self._show_segment_boundary_polygons()
        else:
            # Commit failed — clear flag to allow retry / new slope creation
            self._set_top_alone_guid('')
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося зберегти нижню лінію укосу. '
                'Верхня лінія збережена, але пара не закінчена.')

        # Do NOT call _cleanup() here — it is called by _on_editing_stopped
        # via the editingStopped signal emitted during commitChanges().

    def _on_editing_stopped(self):
        """Handle editing stopped (cancellation or completion)."""
        layer = self._current_layer
        try:
            layer.editingStopped.disconnect(self._on_editing_stopped)
        except (TypeError, RuntimeError):
            pass

        if not self._feature_added:
            # User cancelled without adding a feature
            if self._step == 'upper':
                # No upper was saved, no GUID set — just clean up
                QMessageBox.information(
                    None, 'topo_ua',
                    'Оцифрування верхньої лінії укосу скасовано.')
                self._cleanup()
            elif self._step == 'lower':
                # Lower digitizing cancelled: upper already saved, GUID in flag.
                # Keep the GUID so user can retry lower without recreating upper.
                reply = QMessageBox.question(
                    None, 'topo_ua',
                    'Нижню лінію укосу не оцифровано. '
                    'Верхня лінія збережена і чекає на пару.\n\n'
                    'Повторити оцифрування нижньої лінії?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if reply == QMessageBox.StandardButton.Yes:
                    self._start_editing(self.lower_layer)
                else:
                    self._cancel_complete()
        else:
            self._cleanup()

    def _cancel_complete(self):
        """Cancel completely: delete upper line, clear flag, stop editing."""
        project = QgsProject.instance()
        guid = self._get_top_alone_guid()

        if self.upper_layer is not None:
            if self.upper_layer.isEditable():
                fids = [f.id() for f in self.upper_layer.getFeatures()
                        if f['slope_id'] == guid]
                if fids:
                    self.upper_layer.deleteFeatures(fids)
                    self.upper_layer.commitChanges()
            project.removeMapLayer(self.upper_layer.id())

        self._set_top_alone_guid('')
        self._cleanup()

        slope_type = (
            'неукріплений' if self.group_id == 'g9' else 'укріплений')
        QMessageBox.information(
            None, 'topo_ua',
            f'Створення укосу {slope_type} скасовано. '
            f'Верхня лінія видалена.')

    def cancel(self):
        """Public entry point for explicit cancellation of unfinished slope."""
        self._cancel_complete()

    def _cleanup(self):
        """Clean up digitizing state."""
        self._step = None
        self._feature_added = False
        self.slope_id = None
        self._disconnect_deletion_signals()
        self.dockwidget._slope_digitizer = None
        self.upper_layer = None
        self.lower_layer = None
        # Remove boundary polygon visualization layers
        self._remove_boundary_polygons()
        # Скидаємо прапор внутрішньої активації, якщо він залишився встановленим
        self.dockwidget._slope_internal_activation = False
        _debug('_SlopeDigitizer: cleaned up')
