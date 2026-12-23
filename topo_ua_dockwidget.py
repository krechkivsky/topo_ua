from pathlib import Path
from statistics import median
from uuid import uuid4
from dataclasses import dataclass, field
from qgis.PyQt.QtXml import QDomDocument

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineString,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsMessageLog,
    QgsMultiLineString,
    QgsMultiPoint,
    QgsPoint,
    QgsPointXY,
    QgsProject,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.PyQt.QtCore import QVariant
from qgis.PyQt.QtWidgets import QInputDialog, QMessageBox
from qgis.PyQt.QtSvg import QSvgRenderer

from .layer_manager import TopoUaLayerManager
from .settings import is_developer_mode, plugin_settings, set_developer_mode


COMMON_TITLE = (
    'Умовні знаки для топографічних планів масштабів '
    '1:5000, 1:2000, 1:1000, 1:500')

_SLOPE_CONFIG = {
    'g9': {
        'upper_name': '330.б).верх Укоси неукріплені',
        'lower_name': '330.б).низ Укоси неукріплені',
        'bbox_name': '330.б).Обмежуюча область укосу неукріплений',
    },
    'g10': {
        'upper_name': '331.б).верх Укоси укріплені',
        'lower_name': '331.б).низ Укоси укріплені',
        'bbox_name': '331.б).Обмежуюча область укосу укріплений',
    },
    'g16': {
        'upper_name': '310.верх Обриви земляні',
        'lower_name': '310.низ Обриви земляні',
        'bbox_name': '310.Обмежуюча область обриву земляного',
    },
}

# Page 10.05 routes these named symbol groups to the slope digitizer.
# Keep this keyed by the SVG layer name: SVG element IDs are presentation
# details and may change when the page is reorganized.
_SLOPE_GROUP_NAMES = {
    '330 б) Укоси неукріплені': 'g9',
    '331 б) Укоси укріплені': 'g10',
    '310 Обриви земляні': 'g16',
}

# Зворотне відображення: ім'я шару укосу → group_id (g9/g10)
_SLOPE_LAYER_TO_GROUP = {}
for _group_id, _config in _SLOPE_CONFIG.items():
    _SLOPE_LAYER_TO_GROUP[_config['upper_name']] = _group_id
    _SLOPE_LAYER_TO_GROUP[_config['lower_name']] = _group_id


def _slope_flag_attr(group_id):
    return {
        'g9': 'unreinforced_slope_top_alone_GUID',
        'g10': 'reinforced_slope_top_alone_GUID',
        'g16': 'earth_cliff_top_alone_GUID',
    }.get(group_id)

DEBUG = True


@dataclass
class _SvgGroupRecord:
    group_id: str
    bounds: object
    underlines: list = field(default_factory=list)
    type: str = 'unknown'
    layer_name: str = ''
    explanation_numbers: tuple = ()
    tooltip_text: str = ''

# Бергштрихи: відстань між ними на папері (мм), 1..3, зберігається в QSettings
BERG_DIST_KEY = 'berg_dist'
BERG_DIST_DEFAULT = 2.0
BERG_DIST_MIN = 1.0
BERG_DIST_MAX = 3.0
LINE_WIDTH_MM = 0.2
DOT_DIAMETER_MM = 0.2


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
        self.tooltip_callback = None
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
        scene_pos = self.mapToScene(event.position().toPoint())
        group = self._group_record_at_scene_pos(scene_pos)
        cursor_shape = (
            QtCore.Qt.CursorShape.PointingHandCursor
            if group and group.type in ('symbol', 'text')
            else QtCore.Qt.CursorShape.ArrowCursor)
        self.viewport().setCursor(cursor_shape)
        tooltip_text = group.tooltip_text if group else None
        if self.cursor_callback:
            self.cursor_callback(scene_pos)
        if self.tooltip_callback:
            self.tooltip_callback(tooltip_text, scene_pos)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if (event.button() == QtCore.Qt.MouseButton.LeftButton
                and self.group_click_callback):
            scene_pos = self.mapToScene(event.position().toPoint())
            group = self._group_record_at_scene_pos(scene_pos)
            if group:
                self.group_click_callback(group)

    def _group_at_scene_pos(self, scene_pos):
        group = self._group_record_at_scene_pos(scene_pos)
        return group.group_id if group else None

    def _group_record_at_scene_pos(self, scene_pos):
        active_groups = [
            group
            for group in self.group_records
            if group.bounds.contains(scene_pos)
        ]
        if not active_groups:
            return None
        return min(
            active_groups,
            key=lambda record: record.bounds.width() * record.bounds.height())

    def leaveEvent(self, event):
        if self.cursor_callback:
            self.cursor_callback(None)
        if self.tooltip_callback:
            self.tooltip_callback(None)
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
        self._saved_expanded_width = None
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
        self._svg_page_indices = {}
        self._svg_page_container = None
        self._svg_page_layout = None
        self._svg_graphics_view = None
        self._svg_navigator = None
        self._svg_tooltip_label = None
        self._svg_tooltip_timer = None
        self._last_tooltip_text = None
        self._layer_manager = layer_manager or TopoUaLayerManager(
            iface, Path(__file__).parent)
        self._explanations = explanations if explanations is not None else {}
        self._explanation_dialog = None

        # Прапорці незавершених укосів (GUID верхньої лінії без пари нижньої)
        self.unreinforced_slope_top_alone_GUID = ''
        self.reinforced_slope_top_alone_GUID = ''
        self.earth_cliff_top_alone_GUID = ''

        # Поточний об'єкт _SlopeDigitizer (двайтапове оцифрування укосу)
        self._slope_digitizer = None
        self._slope_delete_guard = False
        self._slope_delete_connections = {}

        # Захист від рекурсивного виклику mapToolSet
        self._map_tool_set_guard = False

        # Прапор внутрішньої активації Add Feature (_SlopeDigitizer._start_editing)
        self._slope_internal_activation = False

        # Підключення до mapToolSet для перехоплення ручної активації Add Feature
        if self._iface is not None:
            canvas = self._iface.mapCanvas()
            if canvas is not None:
                canvas.mapToolSet.connect(self._on_map_tool_set)

        # Відновлення збереженої секції та сторінок з QSettings
        settings = plugin_settings()
        saved_section = settings.value('last_active_section', '', type=str)
        self._svg_page_indices = {}
        for key, _, _ in SECTIONS:
            saved_page = settings.value(f'last_active_page_index_{key}', '0', type=str)
            try:
                self._svg_page_indices[key] = int(saved_page)
            except (TypeError, ValueError):
                self._svg_page_indices[key] = 0
        valid_keys = [key for key, _, _ in SECTIONS]
        valid_keys.append('start')
        self._startup_section = (
            saved_section if saved_section in valid_keys else 'start')

        # Підключення до mapToolSet для перехоплення ручної активації Add Feature
        project = QgsProject.instance()
        project.layersAdded.connect(self._connect_slope_deletion_layers)
        project.readProject.connect(self._on_slope_project_read)
        for slope_layer in project.mapLayers().values():
            self._connect_slope_deletion_layer(slope_layer)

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

        # Стартова сторінка з обкладинкою збірника умовних знаків
        start_page = QtWidgets.QWidget()
        start_page.setMinimumSize(0, 0)
        start_page.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred)
        start_layout = QtWidgets.QVBoxLayout(start_page)
        start_layout.setContentsMargins(0, 0, 0, 0)
        start_layout.setSpacing(0)
        start_image = QtWidgets.QLabel()
        start_image.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        pixmap = QtGui.QPixmap(str(icons / 'start_page.jfif'))
        if not pixmap.isNull():
            start_image.setPixmap(pixmap)
        start_layout.addWidget(start_image)
        start_layout.addStretch(1)
        self._pages['start'] = start_page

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

        # Обмеження вертикального розміру доквіджета — не вищий за канвас QGIS,
        # щоб його з'явлення не збільшувало вертикальний розмір головного вікна.
        canvas = self._iface.mapCanvas()
        if canvas is not None:
            self.setMaximumHeight(canvas.size().height())

        # Restore unfinished slope flags from GeoPackage on project open
        self._restore_slope_flags()

        self.show_section(self._startup_section)

    def cleanup(self):
        """Повне очищення сигналів і ресурсів при вивантаженні плагіна.

        Відключає всі сигнали, підключені під час initGui() та роботи
        віджета, щоб уникнути дублювання після повторного завантаження.
        Ідемпотентний: можна викликати кілька разів без помилок.
        """
        # 1. Відключення сигналів полотна (canvas.mapToolSet)
        if self._iface is not None:
            canvas = self._iface.mapCanvas()
            if canvas is not None:
                try:
                    canvas.mapToolSet.disconnect(self._on_map_tool_set)
                except (TypeError, RuntimeError) as error:
                    _debug(f'TopoUaDockWidget.cleanup: не вдалося відключити '
                           f'mapToolSet: {error}')

        # 2. Відключення сигналів проєкту
        project = QgsProject.instance()
        try:
            project.layersAdded.disconnect(
                self._connect_slope_deletion_layers)
        except (TypeError, RuntimeError) as error:
            _debug(f'TopoUaDockWidget.cleanup: не вдалося відключити '
                   f'layersAdded: {error}')
        try:
            project.readProject.disconnect(self._on_slope_project_read)
        except (TypeError, RuntimeError) as error:
            _debug(f'TopoUaDockWidget.cleanup: не вдалося відключити '
                   f'readProject: {error}')

        # 3. Відключення всіх signal featureDeleted (включаючи з __init__)
        for layer_id, (layer, slot) in list(
                self._slope_delete_connections.items()):
            try:
                if layer is not None:
                    layer.featureDeleted.disconnect(slot)
            except (TypeError, RuntimeError) as error:
                _debug(f'TopoUaDockWidget.cleanup: не вдалося відключити '
                       f'featureDeleted для шару {layer_id}: {error}')
        self._slope_delete_connections.clear()

        # 4. Відключення сигналів оцифрування нахилу (через _SlopeDigitizer)
        if self._slope_digitizer is not None:
            try:
                self._slope_digitizer._disconnect_deletion_signals()
            except (TypeError, RuntimeError) as error:
                _debug(f'TopoUaDockWidget.cleanup: не вдалося відключити '
                       f'сигнали оцифрування нахилу: {error}')

    def _connect_slope_deletion_layers(self, layers):
        for layer in layers:
            self._connect_slope_deletion_layer(layer)

    def _on_slope_project_read(self):
        self._slope_delete_connections.clear()
        for layer in QgsProject.instance().mapLayers().values():
            self._connect_slope_deletion_layer(layer)

    def _connect_slope_deletion_layer(self, layer):
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return
        tagged = (
            layer.customProperty('topo_ua/slope_layer') == 'true'
            or layer.customProperty('topo_ua/bergshchir') in ('true', 'dot'))
        if not tagged or layer.id() in self._slope_delete_connections:
            return

        def make_slot(layer_id):
            def slot(fid):
                self._on_slope_feature_deleted(layer_id, fid)
            return slot

        slot = make_slot(layer.id())
        layer.featureDeleted.connect(slot)
        self._slope_delete_connections[layer.id()] = (layer, slot)

    def _on_slope_feature_deleted(self, layer_id, fid):
        if self._slope_delete_guard:
            return
        project = QgsProject.instance()
        layer = project.mapLayer(layer_id)
        if layer is None or not layer.isValid():
            return
        group_id = _SLOPE_LAYER_TO_GROUP.get(layer.name())
        if (group_id is None
                or layer.customProperty('topo_ua/slope_layer') != 'true'):
            return
        slope_idx = layer.fields().indexOf('slope_id')
        if slope_idx < 0:
            return

        # featureDeleted is emitted after the edit-buffer deletion. Read the
        # persisted feature directly so its slope_id is still available.
        request = QgsFeatureRequest()
        request.setFilterFid(fid)
        feature = next(layer.dataProvider().getFeatures(request), None)
        if feature is None:
            return
        slope_id = feature[slope_idx]
        if slope_id is None or not str(slope_id).strip():
            return

        config = _SLOPE_CONFIG[group_id]
        paired_name = (
            config['lower_name'] if layer.name() == config['upper_name']
            else config['upper_name'])
        self._slope_delete_guard = True
        try:
            for candidate in project.mapLayers().values():
                if not isinstance(candidate, QgsVectorLayer) or not candidate.isValid():
                    continue
                is_pair = (
                    candidate.name() == paired_name
                    and candidate.customProperty('topo_ua/slope_layer') == 'true')
                is_berg = candidate.customProperty(
                    'topo_ua/bergshchir') in ('true', 'dot')
                if is_pair or is_berg:
                    self._delete_slope_id_from_layer(candidate, slope_id)
        finally:
            self._slope_delete_guard = False

    @staticmethod
    def _delete_slope_id_from_layer(layer, slope_id):
        idx = layer.fields().indexOf('slope_id')
        if idx < 0:
            return
        fids = [feature.id() for feature in layer.getFeatures()
                if feature[idx] is not None
                and str(feature[idx]) == str(slope_id)]
        if not fids:
            return
        if not layer.isEditable() and not layer.startEditing():
            _debug(f'Каскадне видалення: не вдалося редагувати {layer.name()}')
            return
        layer.beginEditCommand('Каскадне видалення укосу')
        try:
            if not layer.deleteFeatures(fids):
                layer.destroyEditCommand()
                return
            layer.endEditCommand()
        except Exception:
            layer.destroyEditCommand()
            raise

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
        plugin_settings().setValue(f'last_active_page_index_{self._active_key}', str(page_index))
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
        state['graphics_view'].viewport().setToolTipDuration(10000)
        
        state['graphics_view'].cursor_callback = self._update_svg_diagnostics
        state['graphics_view'].tooltip_callback = self._update_svg_tooltip
        state['graphics_view'].group_click_callback = (
            lambda group_record, key=section_key:
            self._handle_svg_group_click(key, group_record))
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
        self._svg_page_indices[self._active_key] = state['page_index']
        self._svg_page_container = state['container']
        self._svg_page_layout = state['layout']
        self._svg_navigator = state['navigator']
        self._svg_graphics_view = state['graphics_view']
        self._svg_debug_records = state['debug_records']
        self._svg_group_records = state['group_records']
        self._svg_debug_hotspot = state['debug_hotspot']
        self._svg_recognition_debug = state['recognition_debug']

    def _handle_svg_group_click(self, section_key, group_record):
        if group_record.type == 'symbol':
            return self._create_layer_for_group(section_key, group_record)
        if group_record.type == 'text':
            return self._show_group_explanations(
                group_record.explanation_numbers)
        return None

    def _create_layer_for_group(self, section_key, group_record):
        group_id = group_record.group_id
        layer_name = group_record.layer_name
        _debug(f'_create_layer_for_group: section={section_key} group={group_id}')
        section_number = next(
            index for index, (key, _, _) in enumerate(SECTIONS, 1)
            if key == section_key)
        page_number = self._svg_page_paths[self._svg_page_indices.get(self._active_key, 0)].stem
        page_code = page_number.rsplit('.', 1)[-1]
        normative_id = (
            f'{section_number:02d}.{int(page_code):02d}.{group_id}')
        _debug(
            f'_create_layer_for_group: page={page_number} '
            f'page_code={page_code} normative_id={normative_id} '
            f'section={section_number} group={group_id}')

        # Route named slope groups on page 10.5 to the dedicated digitizer.
        page_code_stripped = page_code.lstrip('0') or '0'
        slope_type = _SLOPE_GROUP_NAMES.get(layer_name)
        slope_page_matches = (
            (slope_type == 'g16' and page_code_stripped == '1')
            or (slope_type in ('g9', 'g10') and page_code_stripped == '5'))
        if section_number == 10 and slope_page_matches:
            _debug(
                f'_create_layer_for_group: ENTERING SLOPE DIGITIZING '
                f'name={layer_name} type={slope_type}')
            return self._start_slope_digitizing(slope_type)

        existing = self._find_layer_by_name(layer_name)
        if existing is None:
            existing = self._find_layer_by_normative_id(normative_id)
        if existing is not None:
            self._enter_editing_mode(existing)
            return existing

        project = QgsProject.instance()
        if not project.fileName():
            _debug('_create_layer_for_group: project not saved')
            QtWidgets.QMessageBox.warning(
                self, 'topo_ua',
                'Збережіть проєкт QGIS перед створенням шару.')
            return None

        # Отримати зафіксований масштаб для пошуку шаблону (без запиту користувачу)
        scale = self._layer_manager._working_scale(project, force_prompt=False)
        if scale is not None:
            _debug(f'_create_layer_for_group: scale={scale}')
        else:
            _debug('_create_layer_for_group: scale is not fixed')

        # Перевірити наявність шаблону у бібліотеці
        qml_path = self._layer_manager._find_qml(
            page_number, layer_name, scale)
        template_exists = (
            qml_path is not None
            and qml_path.with_suffix('.json').is_file())
        _debug(f'_create_layer_for_group: qml_path={qml_path} template_exists={template_exists}')

        if template_exists:
            chosen_name, accepted = QInputDialog.getText(
                self, 'Створення шару', 'Назва шару:', text=layer_name)
            if not accepted or not chosen_name.strip():
                return None
            layer = self._layer_manager.create_for_group(
                section_number, page_number, group_id,
                layer_name=chosen_name.strip(), template_key=layer_name)
            if layer is None:
                self._offer_developer_mode(normative_id)
            else:
                self._select_layer_in_tree(layer)
                self._enter_editing_mode(layer)
            return layer

        # Шаблону немає у бібліотеці
        if is_developer_mode():
            return self._dev_create_layer(
                section_number, page_number, group_id, normative_id,
                layer_name)

        self._offer_developer_mode(normative_id)
        return None

    def _restore_slope_flags(self):
        """Restore unfinished slope flags from GeoPackage data on project open."""
        project = QgsProject.instance()
        if not project.fileName():
            return
        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        if not gpkg_path.is_file():
            return

        for group_id, config in _SLOPE_CONFIG.items():
            flag_attr = _slope_flag_attr(group_id)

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
        flag_attr = _slope_flag_attr(group_id)
        if flag_attr is None:
            return False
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

        slope_type = self._slope_type_label(group_id)
        _debug(f'Створення укосу {slope_type} скасовано. '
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
        """Start paired boundary digitizing for slopes and earth cliffs."""
        _debug(f'_start_slope_digitizing: group={group_id}')
        self._slope_digitizer = _SlopeDigitizer(self, group_id)
        if not self._slope_digitizer.start():
            self._slope_digitizer = None
        return None

    @staticmethod
    def _find_layer_by_name(layer_name):
        if not layer_name:
            return None
        for layer in QgsProject.instance().mapLayers().values():
            if layer.name() == layer_name:
                return layer
        return None

    @staticmethod
    def _find_layer_by_normative_id(normative_id):
        for layer in QgsProject.instance().mapLayers().values():
            if layer.customProperty('topo_ua/normative_id') == normative_id:
                return layer
        return None

    def _select_layer_in_tree(self, layer):
        if self._iface is None:
            return
        self._iface.setActiveLayer(layer)

    def _enter_editing_mode(self, layer):
        """Switch layer to editing mode and activate the Add Feature tool
        (equivalent to Ctrl+,) so the user can immediately digitize."""
        if layer is None or not layer.isValid():
            return
        try:
            self._iface.setActiveLayer(layer)
            layer.startEditing()
            add_feature_action = getattr(
                self._iface, 'actionAddFeature', None)
            if callable(add_feature_action):
                action = add_feature_action()
                if action is not None:
                    self._slope_internal_activation = True
                    try:
                        action.trigger()
                    finally:
                        self._slope_internal_activation = False
        except Exception as error:
            _debug(f'_enter_editing_mode: {error}')

    def _dev_create_layer(
            self, section_number, page_number, group_id, normative_id,
            layer_name=''):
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
        standard_selected = None

        # Ім'я стандартного шару для обраної геометрії
        if geometry == QgsWkbTypes.MultiPointZM:
            standard_name = 'Стандартний точковий шар'
        elif geometry == QgsWkbTypes.MultiLineStringZM:
            standard_name = 'Стандартний лінійний шар'
        elif geometry == QgsWkbTypes.MultiPolygonZM:
            standard_name = 'Стандартний площинний шар'
        else:
            standard_name = None

        # Формуємо список варіантів: існуючі шари ідентичної геометрії +
        # один стандартний шар відповідної геометрії
        items = []
        if vector_layers:
            vector_layers.sort(
                key=lambda mlayer: self._layer_mtime(mlayer), reverse=True)
            items = [layer.name() for layer in vector_layers]
        if standard_name is not None:
            items.append(standard_name)

        if items:
            selected_name, accepted = QInputDialog.getItem(
                None, 'Шар-зразок',
                'Виберіть шар-зразок для створення шаблону:',
                items, 0, False)
            if accepted:
                if standard_name is not None and selected_name == standard_name:
                    standard_selected = standard_name
                else:
                    source_layer = next(
                        layer for layer in vector_layers
                        if layer.name() == selected_name)

        # Якщо вибрано стандартний шар — створити порожній шар з стандартною символікою
        if standard_selected is not None:
            geom_type_str = QgsWkbTypes.displayString(geometry)
            source_layer = QgsVectorLayer(
                f'{geom_type_str}?crs={project.crs().authid()}',
                standard_selected, 'memory')
            if source_layer.isValid():
                renderer = source_layer.renderer()
                if renderer is not None:
                    if geometry == QgsWkbTypes.MultiPointZM:
                        symbol = QgsMarkerSymbol.createSimple({
                            'name': 'circle',
                            'color': '0,0,0',
                            'size': '0.2',
                        })
                        renderer.setSymbol(symbol)
                    elif geometry == QgsWkbTypes.MultiLineStringZM:
                        symbol = QgsLineSymbol.createSimple({
                            'color': '0,0,0',
                            'width': '0.2',
                            'line_style': 'solid',
                        })
                        renderer.setSymbol(symbol)
                    elif geometry == QgsWkbTypes.MultiPolygonZM:
                        symbol = QgsFillSymbol.createSimple({
                            'color': '255,255,255,0',
                            'outline_color': '0,0,0',
                            'outline_width': '0.2',
                            'outline_style': 'solid',
                        })
                        renderer.setSymbol(symbol)
                source_layer.triggerRepaint()
            else:
                source_layer = None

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
                    if geometry == QgsWkbTypes.MultiPointZM:
                        symbol.setColor(QtGui.QColor('0,0,0'))
                    elif geometry == QgsWkbTypes.MultiLineStringZM:
                        symbol.setColor(QtGui.QColor('0,0,0'))
                        try:
                            symbol.setWidth(0.2)
                        except AttributeError:
                            pass
                    elif geometry == QgsWkbTypes.MultiPolygonZM:
                        symbol.setColor(QtGui.QColor('0,0,0'))
                        try:
                            symbol.setOutlineColor(QtGui.QColor('0,0,0'))
                            symbol.setOutlineWidth(0.2)
                        except AttributeError:
                            pass

        # 4. Назва нового шару
        default_name = layer_name or (
            source_layer.name() if source_layer else 'Новий шар')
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
            geometry=geometry, template_key=layer_name or new_name)
        if template is None:
            return None
        # Створити таблиці і шар на основі створеного шаблону
        layer = self._layer_manager.create_for_group(
            section_number, page_number, group_id, geometry=geometry,
            layer_name=new_name, template_key=layer_name or new_name)
        if layer is not None:
            self._select_layer_in_tree(layer)
            self._enter_editing_mode(layer)
        return layer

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
            lambda: pick(QgsWkbTypes.MultiPointZM))
        btn_line.clicked.connect(
            lambda: pick(QgsWkbTypes.MultiLineStringZM))
        btn_polygon.clicked.connect(
            lambda: pick(QgsWkbTypes.MultiPolygonZM))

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
            _debug('Режим розробника бібліотеки увімкнено. '
                   'Знову клацніть на знак, щоб створити шар.')

    def _show_group_explanations(self, keys):
        keys = tuple(keys)
        fragments = [
            f'{key}. {self._explanations[key]}'
            for key in keys if key in self._explanations
        ]
        lines = [COMMON_TITLE, '']
        if not keys:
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

        berg_group = QtWidgets.QGroupBox('Бергштрихи укосу')
        berg_group_layout = QtWidgets.QVBoxLayout(berg_group)
        berg_group_layout.setContentsMargins(10, 10, 10, 10)
        berg_group_layout.setSpacing(6)

        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        lbl = QtWidgets.QLabel('Відстань між бергштрихами на папері (мм):')
        lbl.setFixedWidth(260)
        row.addWidget(lbl)
        self._berg_dist_spin = QtWidgets.QDoubleSpinBox()
        self._berg_dist_spin.setRange(BERG_DIST_MIN, BERG_DIST_MAX)
        self._berg_dist_spin.setDecimals(1)
        self._berg_dist_spin.setSingleStep(0.1)
        self._berg_dist_spin.setValue(BERG_DIST_DEFAULT)
        self._berg_dist_spin.setToolTip(
            'Відстань міжбергштрихового интервалу на макеті плану, 1–3 мм.')
        settings = plugin_settings()
        current = float(
            settings.value(BERG_DIST_KEY, BERG_DIST_DEFAULT, type=float))
        self._berg_dist_spin.setValue(
            max(BERG_DIST_MIN, min(BERG_DIST_MAX, current)))
        self._berg_dist_spin.valueChanged.connect(self._on_berg_dist_changed)
        row.addWidget(self._berg_dist_spin)
        row.addStretch(1)
        berg_group_layout.addLayout(row)

        self._berg_dist_info = QtWidgets.QLabel()
        self._berg_dist_info.setWordWrap(True)
        self._berg_dist_info.setStyleSheet('color: #555555; font-size: 11px;')
        self._update_berg_dist_info()
        berg_group_layout.addWidget(self._berg_dist_info)

        layout.addWidget(berg_group)

        layout.addStretch(1)

    def _update_berg_dist_info(self):
        val = self._berg_dist_spin.value()
        self._berg_dist_info.setText(
            f'<span style="color: #555555;">Довгий бергштрих — 90% довжини '
            f'відрізка, короткий — 30%. '
            f'Чергуються кожні {val} мм по верхній лінії укосу.</span>')

    def _on_berg_dist_changed(self, value):
        plugin_settings().setValue(BERG_DIST_KEY, float(value))
        self._update_berg_dist_info()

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

    def get_svg_group_screen_position(self, group_id):
        """Return global screen position of an SVG group element center."""
        for state in self._svg_viewers.values():
            view = state.get('graphics_view')
            if view is None:
                continue
            scene = view.scene()
            if scene is None:
                continue
            for item in scene.items():
                if isinstance(item, _SvgPageItem):
                    renderer = item.renderer
                    if renderer.elementExists(group_id):
                        bounds = renderer.boundsOnElement(group_id)
                        if not bounds.isEmpty():
                            center = bounds.center()
                            scene_point = center
                            viewport_point = view.mapFromScene(scene_point)
                            global_point = view.viewport().mapToGlobal(
                                QtCore.QPoint(int(viewport_point.x()),
                                              int(viewport_point.y())))
                            return {
                                "x": global_point.x(),
                                "y": global_point.y(),
                            }
        raise RuntimeError(f"SVG group '{group_id}' not found in any section")

    def get_navigator_button_screen_position(self, page_number):
        """Return global screen position of a navigator page button."""
        for state in self._svg_viewers.values():
            navigator = state.get('navigator')
            if navigator is None:
                continue
            buttons = getattr(navigator, '_buttons', None)
            if not buttons or not isinstance(buttons, list):
                continue
            if 1 <= page_number <= len(buttons):
                button = buttons[page_number - 1]
                point = button.mapToGlobal(button.rect().center())
                return {
                    "x": point.x(),
                    "y": point.y(),
                }
        raise RuntimeError(
            f"Navigator button '{page_number}' not found in any section")

    def get_button_position_by_text(self, text):
        """Find a QToolButton/QPushButton by its text/tooltip/accessibleName
anywhere in QGIS and return global screen position."""
        from qgis.PyQt.QtWidgets import QToolButton, QPushButton
        from qgis.PyQt.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            raise RuntimeError("QApplication instance is not available")
        target = text.strip().casefold()
        import time
        for attempt in range(20):
            for btn in app.findChildren(QToolButton) + app.findChildren(QPushButton):
                candidates = [
                    btn.text(),
                    btn.toolTip(),
                    btn.statusTip(),
                    btn.whatsThis(),
                    btn.objectName(),
                    btn.accessibleName() if hasattr(btn, 'accessibleName') else '',
                ]
                if any(c and target in c.strip().casefold() for c in candidates):
                    point = btn.mapToGlobal(btn.rect().center())
                    return {
                        "x": point.x(),
                        "y": point.y(),
                    }
            if attempt < 19:
                time.sleep(0.25)
        # Debug: list all found buttons
        found = []
        for btn in app.findChildren(QToolButton) + app.findChildren(QPushButton):
            acc = btn.accessibleName() if hasattr(btn, 'accessibleName') else 'N/A'
            found.append(
                f"text={btn.text()!r} tooltip={btn.toolTip()!r} statusTip={btn.statusTip()!r} "
                f"objectName={btn.objectName()!r} accessibleName={acc!r}")
        raise RuntimeError(
            f"Button with text '{text}' not found in QGIS after 20 attempts. Found buttons: {found[:20]}")

    def get_all_svg_group_ids(self):
        """Return list of SVG group IDs from all section SVG viewers."""
        group_ids = []
        seen = set()
        for state in self._svg_viewers.values():
            view = state.get('graphics_view')
            if view is None:
                continue
            scene = view.scene()
            if scene is None:
                continue
            paths = state.get('paths') or []
            page_index = state.get('page_index', 0)
            if not paths or page_index >= len(paths):
                continue
            svg_path = paths[page_index]
            for item in scene.items():
                if isinstance(item, _SvgPageItem):
                    renderer = item.renderer
                    doc = TopoUaDockWidget._parse_svg_document(svg_path)
                    if doc is None:
                        continue
                    groups = doc.elementsByTagName("g")
                    for i in range(groups.length()):
                        group = groups.item(i).toElement()
                        gid = group.attribute('id')
                        if (not gid or gid == 'layer1' or gid in seen
                                or not renderer.elementExists(gid)):
                            continue
                        bounds = renderer.boundsOnElement(gid)
                        if bounds.isEmpty():
                            continue
                        group_ids.append(gid)
                        seen.add(gid)
                    break
        return group_ids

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

    @staticmethod
    def _classify_svg_group(description, title, tooltip_text, group_id, bounds,
                            underlines):
        layer_name = description.strip()
        explanation_text = title.strip()
        if layer_name:
            return _SvgGroupRecord(
                group_id, bounds, underlines, 'symbol', layer_name, (),
                tooltip_text.strip())
        if explanation_text:
            numbers, _invalid = TopoUaDockWidget._parse_explanation_keys(
                explanation_text)
            return _SvgGroupRecord(
                group_id, bounds, underlines, 'text', '', tuple(numbers),
                tooltip_text.strip())
        return _SvgGroupRecord(
            group_id, bounds, underlines, 'unknown', '', (),
            tooltip_text.strip())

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
            self.setFeatures(self._expanded_features)
            # Зняти фіксацію ширини згорнутого стану й явно повернути
            # ширину, збережену перед колапсом.
            target_width = self._saved_expanded_width
            if target_width is None or target_width < self._collapsed_width * 2:
                target_width = self._collapsed_width * 2
            self.setMinimumWidth(0)
            self.setMaximumWidth(self._expanded_max_width)
            self.resize(target_width, self.height())
            main_window = self._iface.mainWindow() if self._iface else None
            if main_window is not None and hasattr(main_window, 'resizeDocks'):
                main_window.resizeDocks(
                    [self], [target_width],
                    QtCore.Qt.Orientation.Horizontal)
            self._set_active_button(key)
        elif self._active_key == key:
            # Зберегти поточну розгорнуту ширину перед мінімізацією.
            if self.width() > self._collapsed_width:
                self._saved_expanded_width = self.width()
            self._collapsed = True
            self.stack.hide()
            self.setFeatures(QtWidgets.QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
            self.setMinimumWidth(self._collapsed_width)
            self.setMaximumWidth(self._collapsed_width)
            self._set_active_button(key)
            return
        self._active_key = key
        self._set_active_button(key)
        plugin_settings().setValue('last_active_section', key)
        self.stack.setCurrentWidget(self._pages[key])
        if key == 'settings':
            self._update_scale_info()
        svg_state = self._svg_viewers.get(key)
        if svg_state is not None:
            saved_page_index = self._svg_page_indices.get(key, 0)
            self._activate_svg_state(svg_state)
            self._show_svg_page(saved_page_index, key)
            self._update_window_title()

    def _update_svg_tooltip(self, text, scene_pos=None):
        if text == self._last_tooltip_text:
            return
        self._last_tooltip_text = text

        if self._svg_tooltip_timer is not None:
            self._svg_tooltip_timer.stop()
            self._svg_tooltip_timer = None

        if not text:
            if self._svg_tooltip_label is not None:
                self._svg_tooltip_label.hide()
            return

        if self._svg_tooltip_label is None:
            self._svg_tooltip_label = QtWidgets.QLabel()
            self._svg_tooltip_label.setWindowFlags(
                QtCore.Qt.WindowType.FramelessWindowHint
                | QtCore.Qt.WindowType.Tool
                | QtCore.Qt.WindowType.WindowStaysOnTopHint
            )
            self._svg_tooltip_label.setStyleSheet(
                'background-color: #ffffe0; border: 1px solid #888; padding: 4px;'
            )

        self._svg_tooltip_label.setText(text)
        self._svg_tooltip_label.adjustSize()

        if scene_pos is not None and self._svg_graphics_view is not None:
            view = self._svg_graphics_view
            viewport_point = view.mapFromScene(scene_pos)
            global_point = view.viewport().mapToGlobal(
                QtCore.QPoint(int(viewport_point.x()), int(viewport_point.y())))
            self._svg_tooltip_label.move(
                global_point.x() + 10, global_point.y() + 10)

        self._svg_tooltip_label.show()

        self._svg_tooltip_timer = QtCore.QTimer(self)
        self._svg_tooltip_timer.setSingleShot(True)
        self._svg_tooltip_timer.timeout.connect(
            self._hide_svg_tooltip)
        self._svg_tooltip_timer.start(10000)

    def _hide_svg_tooltip(self):
        if self._svg_tooltip_label is not None:
            self._svg_tooltip_label.hide()
        self._svg_tooltip_timer = None
        self._last_tooltip_text = None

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
    def _parse_svg_document(svg_path):
        """Parse SVG file using Qt's QDomDocument for secure XML processing."""
        from qgis.PyQt.QtCore import QFile, QIODevice
        doc = QDomDocument()
        svg_file = QFile(str(svg_path))
        if not svg_file.open(QIODevice.OpenModeFlag.ReadOnly | QIODevice.OpenModeFlag.Text):
            return None
        content = svg_file.readAll()
        svg_file.close()
        if not doc.setContent(content):
            return None
        return doc

    @staticmethod
    def _svg_element_records(svg_path, renderer):
        records = []
        doc = TopoUaDockWidget._parse_svg_document(svg_path)
        if doc is None:
            print(f'SVG ID scan failed: file={svg_path.name}')
            return records
        elements = doc.elementsByTagName("*")
        for i in range(elements.length()):
            element = elements.item(i).toElement()
            element_id = element.attribute('id')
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
            record for record in self._svg_group_records
            if record.bounds.contains(scene_pos)
        ]
        active_group_id = None
        if active_groups:
            active_group_id = min(
                active_groups,
                key=lambda record: (
                    record.bounds.width() * record.bounds.height())).group_id
        if active_group_id != self._active_group_id:
            self._active_group_id = active_group_id
            for record in self._svg_group_records:
                for underline in record.underlines:
                    underline.setVisible(record.group_id == active_group_id)
            self._update_window_title()

    @staticmethod
    def _svg_group_overlays(
            svg_path, renderer, scene, recognition_cache=None):
        records = []
        doc = TopoUaDockWidget._parse_svg_document(svg_path)
        if doc is None:
            print(f'SVG group scan failed: file={svg_path.name}')
            return records

        groups = doc.elementsByTagName("g")
        for i in range(groups.length()):
            group = groups.item(i).toElement()
            group_id = group.attribute('id')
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
            title = ''
            child = group.firstChildElement()
            while not child.isNull():
                if child.tagName() == 'desc':
                    description = child.text().strip()
                elif child.tagName() == 'title':
                    title = child.text().strip()
                child = child.nextSiblingElement()
            records.append(TopoUaDockWidget._classify_svg_group(
                description, title, description, group_id, group_bounds,
                underlines))
        return records

    @staticmethod
    def _recognize_group(group, renderer):
        entries = []
        rejected = []
        path = group.firstChildElement()
        while not path.isNull():
            if path.tagName() != 'path':
                path = path.nextSiblingElement()
                continue
            path_id = path.attribute('id')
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
                path = path.nextSiblingElement()
                continue
            entries.append({
                'path_id': path_id,
                'bounds': bounds,
                'height': bounds.height(),
                'width': bounds.width(),
                'center': bounds.center().y(),
                'style': path.attribute('style', '').lower(),
            })
            path = path.nextSiblingElement()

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
        self._committing = False
        self._current_layer = None  # layer currently being edited
        self._deleted_signal_ids = []
        self.slope_id = None  # GUID for current operation

    @property
    def _top_alone_flag_attr(self):
        """Return the flag attribute name on the dockwidget for this slope type."""
        return _slope_flag_attr(self.group_id)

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

        if not project.fileName():
            QMessageBox.warning(
                None, 'topo_ua',
                'Збережіть проєкт QGIS перед початком цифрування укосу.')
            return False

        # Block if an unfinished slope of this type already exists
        existing_guid = self._get_top_alone_guid()
        if existing_guid:
            slope_type = self._slope_type_label(self.group_id)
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

        # Notify user about selected slope type and need to trace upper line
        slope_type = self._slope_type_label(self.group_id)
        _debug(f'Вибрано укіс {slope_type}. '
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
                self.dockwidget._layer_manager._set_generated_layer_visibility(
                    layer)
                self._ensure_slope_id_field(layer)
                return layer

        specification = {
            'name': name,
            'geometry': 'MultiLineStringZM',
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
        self.dockwidget._layer_manager._set_generated_layer_visibility(
            stored_layer)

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
        if self.group_id == 'g16' and not is_upper:
            symbol = QgsLineSymbol.createSimple({'line_style': 'no'})
            layer.renderer().setSymbol(symbol)
            layer.triggerRepaint()
            return
        if is_upper:
            symbol = QgsLineSymbol.createSimple({
                'color': '167,116,54' if self.group_id == 'g16' else '0,0,0',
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
                    lambda fid, target_layer=layer: self._on_features_deleted(target_layer, fid))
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

        for candidate in project.mapLayers().values():
            if (isinstance(candidate, QgsVectorLayer) and candidate.isValid()
                    and candidate.name() == target_name
                    and candidate.customProperty('topo_ua/slope_layer') == 'true'):
                return candidate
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

    def _start_editing(self, layer):
        """Start standard QGIS editing on layer and activate digitizing tool."""
        if layer is None:
            QMessageBox.warning(
                None, 'topo_ua',
                'Шар для оцифрування не доступний. Операцію скасовано.')
            self._cleanup()
            return

        try:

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

            layer.startEditing()

            self._feature_added = False
            layer.featureAdded.connect(self._on_feature_added)
            layer.editingStopped.connect(self._on_editing_stopped)

            # Activate the QGIS digitizing tool (Add Feature) for this layer
            add_feature_action = getattr(
                self.dockwidget._iface, 'actionAddFeature', None)
            if callable(add_feature_action):
                action = add_feature_action()
                if action is not None:
                    # Встановлюємо прапор внутрішньої активації, щоб
                    # _on_map_tool_set не перехоплював цей виклик
                    self.dockwidget._slope_internal_activation = True
                    try:
                        action.trigger()
                    finally:
                        self.dockwidget._slope_internal_activation = False

        except Exception:
            raise

    def _prepare_lower_layer(self):
        """Prepare the lower layer for digitizing: set active, start editing,
        activate digitizing tool. Returns True on success."""
        try:
            if self.lower_layer is None:
                return False

            lower = self.lower_layer

            # Stop editing upper layer if it is still in editing mode
            if (self.upper_layer is not None
                    and self.upper_layer.isEditable()):
                self.upper_layer.commitChanges()

            self._step = 'lower'
            self._start_editing(lower)

            # Verify the layer is active and editable
            active_layer_after = self.dockwidget._iface.activeLayer()
            editable_after = lower.isEditable()
            active_match = (active_layer_after == lower)

            if (not editable_after or not active_match):
                return False

            return True
        except Exception:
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

        slope_id = self.slope_id
        self._committing = True
        try:
            commit_ok = layer.commitChanges()
        finally:
            self._committing = False

        if not commit_ok:
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося зберегти верхню лінію укосу.')
            self._cleanup()
            return

        # This was an internal step transition, so _on_editing_stopped must
        # not clean up the digitizer or clear its active dockwidget reference.
        self.slope_id = slope_id
        self.dockwidget._slope_digitizer = self

        # Save GUID to the dockwidget flag for this slope type
        self._set_top_alone_guid(slope_id)

        # Show confirmation message first; prepare the lower layer only after
        # the user clicks OK, so the digitizing tool stays active.
        _debug('Завершено створення верхньої лінії укосу.')

        # Prepare the lower layer for digitizing after user confirmation
        if not self._prepare_lower_layer():
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося підготувати шар нижньої лінії для оцифрування. '
                'Верхню лінію збережено, але низу ще немає. '
                'Оберіть шар нижньої лінії вручну та увімкніть редагування.')
            return
        _debug('_SlopeDigitizer: upper committed, step=lower')

    def _commit_lower(self, layer, fid):
        """Save lower feature with GUID from flag, then clear flag."""
        slope_id = self.slope_id
        upper_layer = self.upper_layer
        lower_layer = self.lower_layer

        idx = layer.fields().indexOf('slope_id')
        if idx >= 0:
            layer.changeAttributeValue(fid, idx, slope_id)

        self._committing = True
        try:
            commit_ok = layer.commitChanges()
        finally:
            self._committing = False
        _debug(f'_commit_lower: commitChanges result={commit_ok}')

        if commit_ok:
            # Clear the flag — pair is complete
            self._set_top_alone_guid('')
            _debug('Обидві лінії укосу збережено.')
            # Build bounding polygon for the completed slope pair
            if upper_layer is not None and lower_layer is not None:
                # _debug('_commit_lower: calling _build_bounding_polygon')
                # self._build_bounding_polygon(upper_layer, lower_layer, slope_id)
                self._create_bergshchirs(upper_layer, lower_layer, slope_id)
            else:
                _debug('_commit_lower: upper_layer or lower_layer is None, skipping bbox')
        else:
            # Commit failed — clear flag to allow retry / new slope creation
            self._set_top_alone_guid('')
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося зберегти нижню лінію укосу. '
                'Верхня лінія збережена, але пара не закінчена.')

        self._cleanup()

    def _mm_to_map_units(self, mm, scale):
        """Convert mm on paper (scale denominator 1:scale) to CRS map units."""
        project = QgsProject.instance()
        crs = project.crs()
        meters = mm * scale / 1000.0
        units = crs.mapUnits()
        if units == QgsUnitTypes.DistanceMeters:
            return meters
        if units == QgsUnitTypes.DistanceKilometers:
            return meters / 1000.0
        if units == QgsUnitTypes.DistanceFeet:
            return meters * 3.280839895
        if units == QgsUnitTypes.DistanceNauticalMiles:
            return meters / 1852.0
        return meters

    @staticmethod
    def _slope_type_label(group_id):
        return {
            'g9': 'неукріплений',
            'g10': 'укріплений',
            'g16': 'земляний обрив',
        }.get(group_id, 'укіс')

    def _berg_layer_name(self, kind):
        if self.group_id == 'g16':
            if kind == 'line':
                return '310.бергштрихи Обриви земляні'
            return '310.точки бергштрихів Обриви земляні'
        prefix = '330' if self.group_id == 'g9' else '331'
        slope_type = 'неукріплені' if self.group_id == 'g9' else 'укріплені'
        if kind == 'line':
            return f'{prefix}.б).бергштрихи Укоси {slope_type}'
        return f'{prefix}.б).точки бергштрихів Укоси {slope_type}'

    def _get_or_create_bergshchir_layer(self, config, project):
        """Get or create persistent GeoPackage layers for hachures and dots."""
        if not project.fileName():
            self.dockwidget._layer_manager._error(
                'Збережіть проєкт перед створенням постійного шару бергштрихів.')
            return None, None
        line_name = self._berg_layer_name('line')
        dot_name = self._berg_layer_name('dot')
        is_reinforced = self.group_id == 'g10'
        gpkg_path = Path(project.fileName()).with_suffix('.gpkg')
        line_layer = self._find_or_create_persistent_berg_layer(
            line_name, 'MultiLineStringZM', 'true', gpkg_path)
        dot_layer = None
        if is_reinforced:
            dot_layer = self._find_or_create_persistent_berg_layer(
                dot_name, 'MultiPointZM', 'dot', gpkg_path)
        if line_layer is not None:
            self._ensure_berg_id_field(line_layer)
        if dot_layer is not None:
            self._ensure_berg_id_field(dot_layer)
        return line_layer, dot_layer

    def _find_or_create_persistent_berg_layer(
            self, name, geometry, kind, gpkg_path):
        project = QgsProject.instance()
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.name() == name
                    and layer.customProperty('topo_ua/bergshchir') == kind):
                self.dockwidget._layer_manager._set_generated_layer_visibility(
                    layer)
                if kind == 'true':
                    color = '167,116,54' if self.group_id == 'g16' else '0,0,0'
                    layer.renderer().setSymbol(QgsLineSymbol.createSimple({
                        'color': color,
                        'width': str(LINE_WIDTH_MM),
                        'line_style': 'solid',
                    }))
                    layer.triggerRepaint()
                return layer

        manager = self.dockwidget._layer_manager
        if manager._table_exists(gpkg_path, name):
            layer = QgsVectorLayer(
                f'{gpkg_path}|layername={name}', name, 'ogr')
        else:
            specification = {
                'name': name,
                'geometry': geometry,
                'fields': [
                    {'name': 'slope_id', 'type': 'string'},
                    {'name': 'group_id', 'type': 'string'},
                ],
            }
            memory_layer = manager._create_memory_layer(
                specification, project.crs(), f'berg_{self.group_id}_{kind}')
            if memory_layer is None:
                return None
            error = manager._write_layer(memory_layer, gpkg_path, name)
            if error:
                manager._error(f'Не вдалося зберегти шар {name}: {error}')
                return None
            layer = QgsVectorLayer(
                f'{gpkg_path}|layername={name}', name, 'ogr')
        if not layer.isValid():
            manager._error(f'Постійний шар бергштрихів недоступний: {name}')
            return None

        manager._set_generated_layer_visibility(layer)
        layer.setCustomProperty('topo_ua/bergshchir', kind)
        layer.setCustomProperty('topo_ua/gpkg_path', str(gpkg_path))
        if QgsWkbTypes.flatType(layer.wkbType()) == QgsWkbTypes.MultiLineString:
            color = '167,116,54' if self.group_id == 'g16' else '0,0,0'
            layer.renderer().setSymbol(QgsLineSymbol.createSimple({
                'color': color, 'width': str(LINE_WIDTH_MM),
                'line_style': 'solid',
            }))
        else:
            layer.renderer().setSymbol(QgsMarkerSymbol.createSimple({
                'color': '0,0,0', 'size': str(DOT_DIAMETER_MM),
                'name': 'circle',
            }))
        layer.triggerRepaint()
        project.addMapLayer(layer)
        manager._connect_layer(layer)
        return layer

    def _ensure_berg_id_field(self, layer):
        if layer.fields().indexOf('slope_id') < 0:
            layer.dataProvider().addAttributes(
                [QgsField('slope_id', QVariant.String),
                 QgsField('group_id', QVariant.String)])
            layer.updateFields()

    def _berg_dist_map_units(self, project):
        """Read berg_dist from QSettings (mm) and convert to map units."""
        settings = plugin_settings()
        berg_dist_mm = float(
            settings.value(BERG_DIST_KEY, BERG_DIST_DEFAULT, type=float))
        berg_dist_mm = max(BERG_DIST_MIN, min(BERG_DIST_MAX, berg_dist_mm))
        scale = self._working_scale_number(project)
        if scale is None:
            canvas = self.dockwidget._iface.mapCanvas()
            scale = round(canvas.scale()) if canvas is not None else 1000
        return self._mm_to_map_units(berg_dist_mm, scale), berg_dist_mm

    def _working_scale_number(self, project):
        scale, _ = project.readEntry('topo_ua', 'working_scale', '')
        fixed, _ = project.readBoolEntry('topo_ua', 'working_scale_fixed', False)
        if scale and fixed and scale.isdigit():
            return int(scale)
        legacy = project.property('topo_ua/working_scale')
        legacy_fixed = project.property('topo_ua/working_scale_fixed')
        if legacy and str(legacy_fixed).lower() == 'true' and str(legacy).isdigit():
            return int(legacy)
        return None

    @staticmethod
    def _orient(a, b, c):
        """Orientation sign of triplet (a,b,c): >0 left turn, <0 right turn, 0 collinear."""
        return (b.x() - a.x()) * (c.y() - a.y()) - (b.y() - a.y()) * (c.x() - a.x())

    @staticmethod
    def _segments_properly_intersect(p1, p2, p3, p4):
        """True if segments p1p2 and p3p4 properly cross (excluding shared endpoints)."""
        o1 = _SlopeDigitizer._orient(p1, p2, p3)
        o2 = _SlopeDigitizer._orient(p1, p2, p4)
        o3 = _SlopeDigitizer._orient(p3, p4, p1)
        o4 = _SlopeDigitizer._orient(p3, p4, p2)
        return (o1 * o2 < 0) and (o3 * o4 < 0)

    @staticmethod
    def _line_geometry_points(geom):
        """Extract all vertices from a line geometry as QgsPoint objects (with Z/M).

        Works with both LineString and MultiLineString geometries.
        """
        abstract = geom.constGet()
        wkb_type = QgsWkbTypes.flatType(geom.wkbType())
        points = []
        if wkb_type == QgsWkbTypes.LineString:
            for i in range(abstract.numPoints()):
                points.append(abstract.pointN(i))
        elif wkb_type == QgsWkbTypes.MultiLineString:
            for i in range(abstract.numGeometries()):
                part = abstract.geometryN(i)
                if QgsWkbTypes.flatType(part.wkbType()) == QgsWkbTypes.LineString:
                    for j in range(part.numPoints()):
                        points.append(part.pointN(j))
        return points

    @staticmethod
    def _polygon_from_points(points):
        """Build a QgsGeometry polygon from a list of QgsPoint objects (with Z/M).

        Returns None if fewer than 4 points (cannot form a ring).
        """
        if len(points) < 4:
            return None
        ring = QgsLineString()
        for pt in points:
            ring.addVertex(QgsPoint(pt.x(), pt.y(), pt.z(), pt.m()))
        poly = QgsPolygon()
        poly.setExteriorRing(ring)
        return QgsGeometry(poly)

    def _connectors_intersect(self, connectors):
        """Return True if any two full connector segments cross each other."""
        n = len(connectors)
        for i in range(n):
            a1, a2 = connectors[i]
            for j in range(i + 1, n):
                b1, b2 = connectors[j]
                # Skip adjacent connectors that share an upper or lower sample point
                if a1 == b1 or a2 == b2:
                    continue
                if self._segments_properly_intersect(a1, a2, b1, b2):
                    return True
        return False

    def _build_berg_samples(self, upper_geom, lower_geom, berg_dist, top_length,
                            bottom_length, lower_endpoint_fn=None):
        """Build bergshchir samples from upper/lower geometries.

        Returns (line_features, dot_features, connectors) where connectors is a
        list of (upper_pt, lower_pt) full connector segments.
        """
        line_features = []
        dot_features = []
        connectors = []
        dist = 0.0
        index = 0
        eps = 1e-6
        while dist <= top_length + eps:
            upper_pt_geom = upper_geom.interpolate(dist)
            if lower_endpoint_fn is None:
                lower_dist = dist * bottom_length / top_length
                lower_pt_geom = lower_geom.interpolate(lower_dist)
            else:
                lower_pt_geom = lower_endpoint_fn(upper_pt_geom, dist)
                if lower_pt_geom is None or lower_pt_geom.isEmpty():
                    dist += berg_dist
                    index += 1
                    continue

            upper_pt_abstract = upper_pt_geom.constGet()
            lower_pt_abstract = lower_pt_geom.constGet()
            upper_pt = QgsPoint(upper_pt_abstract.x(), upper_pt_abstract.y(),
                                upper_pt_abstract.z(), upper_pt_abstract.m())
            lower_pt = QgsPoint(lower_pt_abstract.x(), lower_pt_abstract.y(),
                                lower_pt_abstract.z(), lower_pt_abstract.m())

            connectors.append((upper_pt, lower_pt))

            dx = lower_pt.x() - upper_pt.x()
            dy = lower_pt.y() - upper_pt.y()
            seg_len = (dx * dx + dy * dy) ** 0.5
            _debug(f'_build_berg_samples: iter={index} dist={dist:.3f} '
                   f'upper=({upper_pt.x():.3f},{upper_pt.y():.3f}) '
                   f'lower=({lower_pt.x():.3f},{lower_pt.y():.3f}) '
                   f'seg_len={seg_len:.3f}')
            if seg_len > eps:
                ux = dx / seg_len
                uy = dy / seg_len
                if self.group_id == 'g16':
                    hlen = seg_len
                else:
                    hlen = seg_len * 0.9 if index % 2 == 0 else seg_len * 0.3
                # Бергштрих починається на верхній лінії (upper_pt) і нахиляється
                # до нижньої лінії на 90% (довгий) або 30% (короткий) відрізка.
                is_short = self.group_id != 'g16' and index % 2 == 1
                p1 = upper_pt
                p2 = QgsPointXY(upper_pt.x() + ux * hlen, upper_pt.y() + uy * hlen)
                # Create line string with Z/M from upper_pt
                ls = QgsLineString()
                ls.addVertex(QgsPoint(p1.x(), p1.y(), p1.z(), p1.m()))
                ls.addVertex(QgsPoint(p2.x(), p2.y(), p1.z(), p1.m()))
                mls = QgsMultiLineString()
                mls.addGeometry(ls)
                feat = QgsFeature(self._berg_line_layer.fields())
                feat.setGeometry(QgsGeometry(mls))
                feat.setAttribute(self._berg_slope_idx_line, self._berg_slope_id)
                feat.setAttribute(self._berg_group_idx_line, self.group_id)
                line_features.append(feat)

                # Для укріплених укосів крапка ставиться лише на коротких бергштрихах
                if (is_short
                        and self._berg_dot_layer is not None
                        and self._berg_slope_idx_dot >= 0):
                    dot_x = upper_pt.x() + dx * 0.4
                    dot_y = upper_pt.y() + dy * 0.4
                    dot_z = upper_pt.z()
                    dot_m = upper_pt.m()
                    dfeat = QgsFeature(self._berg_dot_layer.fields())
                    mp = QgsMultiPoint()
                    mp.addGeometry(QgsPoint(dot_x, dot_y, dot_z, dot_m))
                    dfeat.setGeometry(QgsGeometry(mp))
                    dfeat.setAttribute(self._berg_slope_idx_dot, self._berg_slope_id)
                    dfeat.setAttribute(self._berg_group_idx_dot, self.group_id)
                    dot_features.append(dfeat)

            dist += berg_dist
            index += 1
        _debug(f'_build_berg_samples: dist={dist:.2f} top_length={top_length:.2f} '
               f'index={index} line_features={len(line_features)} '
               f'dot_features={len(dot_features)} connectors={len(connectors)}')
        return line_features, dot_features, connectors

    @staticmethod
    def _is_closed_slope_line(geom):
        points = _SlopeDigitizer._line_geometry_points(geom)
        return len(points) >= 4 and points[0] == points[-1]

    @staticmethod
    def _normal_intersection(upper_geom, lower_geom, upper_pt_geom, dist,
                             top_length):
        """Return the nearest lower-line hit along the upper-line normal."""
        span = max(1e-6, min(top_length * 1e-4, max(top_length, 1.0) * 1e-3))
        before = max(0.0, dist - span)
        after = min(top_length, dist + span)
        a = upper_geom.interpolate(before).asPoint()
        b = upper_geom.interpolate(after).asPoint()
        tx, ty = b.x() - a.x(), b.y() - a.y()
        tangent_len = (tx * tx + ty * ty) ** 0.5
        if tangent_len <= 1e-12:
            return None
        nx, ny = -ty / tangent_len, tx / tangent_len

        closest = lower_geom.nearestPoint(upper_pt_geom).asPoint()
        toward_x = closest.x() - upper_pt_geom.asPoint().x()
        toward_y = closest.y() - upper_pt_geom.asPoint().y()
        if toward_x * nx + toward_y * ny < 0:
            nx, ny = -nx, -ny

        rect = lower_geom.boundingBox()
        ray_length = max(
            1.0,
            ((rect.width() ** 2 + rect.height() ** 2) ** 0.5) * 2.0,
            (toward_x * toward_x + toward_y * toward_y) ** 0.5 * 2.0)
        start = upper_pt_geom.asPoint()
        ray_end = QgsPointXY(start.x() + nx * ray_length,
                             start.y() + ny * ray_length)
        ray = QgsGeometry.fromPolylineXY([
            QgsPointXY(start.x(), start.y()), ray_end])
        hits = ray.intersection(lower_geom)
        if hits.isEmpty():
            return None

        hit_points = []
        flat_type = QgsWkbTypes.flatType(hits.wkbType())
        if flat_type == QgsWkbTypes.Point:
            hit_points = [hits.asPoint()]
        elif flat_type == QgsWkbTypes.MultiPoint:
            hit_points = hits.asMultiPoint()
        elif flat_type == QgsWkbTypes.GeometryCollection:
            for part in hits.asGeometryCollection():
                part_type = QgsWkbTypes.flatType(part.wkbType())
                if part_type == QgsWkbTypes.Point:
                    hit_points.append(part.asPoint())
                elif part_type == QgsWkbTypes.MultiPoint:
                    hit_points.extend(part.asMultiPoint())
        if not hit_points:
            return None
        return min(hit_points, key=lambda pt: (
            (pt.x() - start.x()) ** 2 + (pt.y() - start.y()) ** 2))

    def _create_bergshchirs(self, upper_layer, lower_layer, slope_id):
        """Create bergshchir hachure lines along the slope pair.

        Samples equidistant points along the upper line at berg_dist intervals
        (long at even positions starting with long at the line start, short at
        odd positions). Each hachure connects the upper sample point to the
        corresponding lower sample point (fraction t scaled by
        bottom_length/top_length).         Long hachure = 90% of segment length,
        short = 30%. For reinforced slopes a black dot (0.2 mm) is placed at
        40% of each *short* segment.

        If the full connector segments between paired equidistant points cross
        each other, the lower line is reversed and sampling retried.
        """
        project = QgsProject.instance()
        config = _SLOPE_CONFIG.get(self.group_id)
        if not config:
            return

        berg_dist, berg_dist_mm = self._berg_dist_map_units(project)
        if berg_dist <= 0:
            _debug(f'_create_bergshchirs: invalid berg_dist {berg_dist}')
            return

        line_layer, dot_layer = self._get_or_create_bergshchir_layer(
            config, project)
        if line_layer is None:
            _debug('_create_bergshchirs: failed to create bergshchir layer')
            return

        self._berg_line_layer = line_layer
        self._berg_dot_layer = dot_layer
        self._berg_slope_id = slope_id
        self._berg_slope_idx_line = line_layer.fields().indexOf('slope_id')
        self._berg_group_idx_line = line_layer.fields().indexOf('group_id')
        self._berg_slope_idx_dot = dot_layer.fields().indexOf(
            'slope_id') if dot_layer is not None else -1
        self._berg_group_idx_dot = dot_layer.fields().indexOf(
            'group_id') if dot_layer is not None else -1

        upper_feat = None
        for f in upper_layer.getFeatures():
            if f['slope_id'] == slope_id:
                upper_feat = f
                break
        if upper_feat is None:
            _debug(f'_create_bergshchirs: upper feature not found for {slope_id}')
            return

        lower_feat = None
        for f in lower_layer.getFeatures():
            if f['slope_id'] == slope_id:
                lower_feat = f
                break
        if lower_feat is None:
            _debug(f'_create_bergshchirs: lower feature not found for {slope_id}')
            return

        upper_geom = upper_feat.geometry()
        lower_geom = lower_feat.geometry()
        top_length = upper_geom.length()
        bottom_length = lower_geom.length()
        _debug(f'_create_bergshchirs: upper_geom type={upper_geom.wkbType()}, isNull={upper_geom.isNull()}, length={top_length}')
        _debug(f'_create_bergshchirs: lower_geom type={lower_geom.wkbType()}, isNull={lower_geom.isNull()}, length={bottom_length}')
        _debug(f'_create_bergshchirs: berg_dist={berg_dist}, berg_dist_mm={berg_dist_mm}')
        if top_length <= 0 or bottom_length <= 0:
            _debug('_create_bergshchirs: degenerate line length')
            return

        upper_closed = self._is_closed_slope_line(upper_geom)
        lower_closed = self._is_closed_slope_line(lower_geom)
        if upper_closed != lower_closed:
            _debug('_create_bergshchirs: only one slope line is closed; aborting')
            return
        is_closed = upper_closed and lower_closed
        _debug(f'_create_bergshchirs: closed={is_closed}')

        line_features, dot_features, connectors = self._build_berg_samples(
            upper_geom, lower_geom, berg_dist, top_length, bottom_length)
        _debug(f'_create_bergshchirs: built {len(line_features)} line_features, {len(dot_features)} dot_features, {len(connectors)} connectors')

        if self._connectors_intersect(connectors):
            # Reverse the lower line order and retry sampling
            lower_abstract = lower_geom.constGet()
            lower_wkb_type = QgsWkbTypes.flatType(lower_geom.wkbType())
            reversed_lower = None
            if lower_wkb_type == QgsWkbTypes.LineString:
                reversed_ls = lower_abstract.reversed()
                reversed_lower = QgsGeometry.fromPolyline(reversed_ls)
            elif lower_wkb_type == QgsWkbTypes.MultiLineString:
                reversed_mls = QgsMultiLineString()
                ok = True
                for i in range(lower_abstract.numGeometries()):
                    part = lower_abstract.geometryN(i)
                    if QgsWkbTypes.flatType(part.wkbType()) == QgsWkbTypes.LineString:
                        if not reversed_mls.addGeometry(part.reversed()):
                            ok = False
                            break
                    else:
                        ok = False
                        break
                if ok:
                    reversed_lower = QgsGeometry(reversed_mls)
            if reversed_lower is not None:
                lower_geom = reversed_lower
                bottom_length = lower_geom.length()
                line_features, dot_features, connectors = self._build_berg_samples(
                    upper_geom, lower_geom, berg_dist, top_length, bottom_length)
                _debug('_create_bergshchirs: connectors crossed — lower line reversed')

        if not is_closed:
            def normal_endpoint(upper_pt_geom, dist):
                point = self._normal_intersection(
                    upper_geom, lower_geom, upper_pt_geom, dist, top_length)
                return QgsGeometry.fromPointXY(point) if point is not None else None

            line_features, dot_features, connectors = self._build_berg_samples(
                upper_geom, lower_geom, berg_dist, top_length, bottom_length,
                lower_endpoint_fn=normal_endpoint)
            _debug(
                f'_create_bergshchirs: open slope normal hits '
                f'{len(connectors)} of {len(line_features)} samples')

        if line_features:
            if not line_layer.isEditable() and not line_layer.startEditing():
                self.dockwidget._layer_manager._error(
                    f'Не вдалося редагувати шар {line_layer.name()}.')
                return
            ok = line_layer.addFeatures(line_features)
            committed = line_layer.commitChanges() if ok else False
            commit_errors = line_layer.commitErrors() if not committed else []
            _debug(f'_create_bergshchirs: added {len(line_features)} hachures, '
                   f'add_ok={ok}, commit_ok={committed}, '
                   f'commit_errors={commit_errors}')
            if not ok or not committed:
                details = '\n'.join(commit_errors)
                self.dockwidget._layer_manager._error(
                    f'Не вдалося зберегти бергштрихи у {line_layer.name()}.'
                    + (f'\n{details}' if details else ''))

        if dot_layer is not None and dot_features:
            if not dot_layer.isEditable() and not dot_layer.startEditing():
                self.dockwidget._layer_manager._error(
                    f'Не вдалося редагувати шар {dot_layer.name()}.')
                return
            dok = dot_layer.addFeatures(dot_features)
            dot_committed = dot_layer.commitChanges() if dok else False
            dot_commit_errors = (
                dot_layer.commitErrors() if not dot_committed else [])
            _debug(f'_create_bergshchirs: added {len(dot_features)} dots, '
                   f'add_ok={dok}, commit_ok={dot_committed}, '
                   f'commit_errors={dot_commit_errors}')
            if not dok or not dot_committed:
                details = '\n'.join(dot_commit_errors)
                self.dockwidget._layer_manager._error(
                    f'Не вдалося зберегти точки бергштрихів у '
                    f'{dot_layer.name()}.'
                    + (f'\n{details}' if details else ''))

    def _build_bounding_polygon(self, upper_layer, lower_layer, slope_id):
        """Build bounding polygon for the completed slope pair (upper + lower).

        Polygon ring: upper start→end, connector upper_end→lower_end,
        lower end→start, connector lower_start→upper_start.
        If self-intersection, reverse lower line order and retry.
        Style: semi-transparent gray fill, black thin outline.
        """
        _debug(f'_build_bounding_polygon: START slope_id={slope_id} group={self.group_id}')

        project = QgsProject.instance()
        config = _SLOPE_CONFIG.get(self.group_id)
        if not config:
            _debug(f'_build_bounding_polygon: config not found for group {self.group_id}')
            return

        # Find existing bounding polygon layer or create new one
        bbox_layer = None
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.name() == config.get('bbox_name', 'Обмежуюча область укосу')
                    and layer.customProperty('topo_ua/slope_bbox') == 'true'):
                bbox_layer = layer
                self.dockwidget._layer_manager._set_generated_layer_visibility(
                    bbox_layer)
                _debug(f'_build_bounding_polygon: found existing bbox layer: {layer.name()}')
                break

        if bbox_layer is None:
            _debug('_build_bounding_polygon: bbox layer not found, creating new one')
            bbox_layer = self._create_bbox_layer(config, project)
            if bbox_layer is None:
                _debug('_build_bounding_polygon: _create_bbox_layer returned None')
                return
            _debug(f'_build_bounding_polygon: created bbox layer: {bbox_layer.name()}')

        # Get upper line feature matching slope_id
        upper_feat = None
        upper_count = 0
        upper_slope_idx = upper_layer.fields().indexOf('slope_id')
        for f in upper_layer.getFeatures():
            upper_count += 1
            if upper_slope_idx >= 0 and f[upper_slope_idx] == slope_id:
                upper_feat = f
                break
        _debug(
            f'_build_bounding_polygon: upper_layer feature count={upper_count}, '
            f'found={upper_feat is not None}, matched slope_id={slope_id}')
        if upper_feat is None:
            QMessageBox.warning(
                None, 'topo_ua',
                'Не знайдено геометрію верхньої лінії укосу для поточного slope_id.')
            return

        upper_geom = upper_feat.geometry()
        _debug(f'_build_bounding_polygon: upper_geom type={upper_geom.wkbType()}, isSimple={upper_geom.isSimple()}')
        if not upper_geom.isSimple():
            QMessageBox.warning(
                None, 'topo_ua',
                'Верхня лінія укосу має самоперетин. '
                'Бергштрихи не будуть побудовані.')
            return

        # Get lower line feature matching slope_id
        lower_feat = None
        lower_count = 0
        lower_slope_idx = lower_layer.fields().indexOf('slope_id')
        for f in lower_layer.getFeatures():
            lower_count += 1
            if lower_slope_idx >= 0 and f[lower_slope_idx] == slope_id:
                lower_feat = f
                break
        _debug(
            f'_build_bounding_polygon: lower_layer feature count={lower_count}, '
            f'found={lower_feat is not None}, matched slope_id={slope_id}')
        if lower_feat is None:
            QMessageBox.warning(
                None, 'topo_ua',
                'Не знайдено геометрію нижньої лінії укосу для поточного slope_id.')
            return

        lower_geom = lower_feat.geometry()
        _debug(f'_build_bounding_polygon: lower_geom type={lower_geom.wkbType()}, isSimple={lower_geom.isSimple()}')
        if not lower_geom.isSimple():
            QMessageBox.warning(
                None, 'topo_ua',
                'Нижня лінія укосу має самоперетин. '
                'Бергштрихи не будуть побудовані.')
            return

        # Build polygon ring
        upper_pts = self._line_geometry_points(upper_geom)
        lower_pts = self._line_geometry_points(lower_geom)
        _debug(f'_build_bounding_polygon: upper_pts count={len(upper_pts)}, lower_pts count={len(lower_pts)}')
# _debug(f'_build_bounding_polygon: upper_pts=...')
# _debug(f'_build_bounding_polygon: lower_pts=...')
        _debug(f'_build_bounding_polygon: upper_pts={upper_pts}')
        _debug(f'_build_bounding_polygon: lower_pts={lower_pts}')

        if len(upper_pts) < 2 or len(lower_pts) < 2:
            QMessageBox.warning(
                None, 'topo_ua',
                'Одна з ліній укосу має менше двох точок.')
            return

        # Check if lines are closed (first point == last point)
        upper_closed = len(upper_pts) >= 4 and upper_pts[0] == upper_pts[-1]
        lower_closed = len(lower_pts) >= 4 and lower_pts[0] == lower_pts[-1]
        _debug(f'_build_bounding_polygon: upper_closed={upper_closed}, lower_closed={lower_closed}')

        if upper_closed or lower_closed:
            if not (upper_closed and lower_closed):
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Одна з ліній укосу замкнена, а інша ні. '
                    'Обмежуюча область не може бути побудована.')
                return

            # Spec 3.2: Closed lines - create polygons and compute difference
            upper_polygon = self._polygon_from_points(upper_pts)
            lower_polygon = self._polygon_from_points(lower_pts)

            if not upper_polygon.isGeosValid() or not lower_polygon.isGeosValid():
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Замкнені лінії укосу мають невалідну геометрію полігонів. '
                    'Бергштрихи не будуть побудовані.')
                return

            # Check containment
            upper_contains_lower = upper_polygon.contains(lower_polygon)
            lower_contains_upper = lower_polygon.contains(upper_polygon)
            _debug(
                f'_build_bounding_polygon: upper_contains_lower={upper_contains_lower}, '
                f'lower_contains_upper={lower_contains_upper}')

            if lower_contains_upper:
                # Lake shore: lower polygon contains upper polygon
                # Difference: lower (outer) - upper (inner) = area between them
                bbox_geom = lower_polygon.difference(upper_polygon)
                _debug(
                    f'_build_bounding_polygon: lake shore case - '
                    f'lower.difference(upper), isGeosValid={bbox_geom.isGeosValid()}')
            elif upper_contains_lower:
                # Kurgan: upper polygon contains lower polygon
                bbox_geom = upper_polygon.difference(lower_polygon)
                _debug(
                    f'_build_bounding_polygon: kurgan case - '
                    f'upper.difference(lower), isGeosValid={bbox_geom.isGeosValid()}')
            else:
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Замкнені лінії укосу не мають вкладення (один полігон не містить інший). '
                    'Бергштрихи не будуть побудовані.')
                return

            if not bbox_geom.isGeosValid() or bbox_geom.isEmpty():
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Загальна область укосу має самоперетин або невалідну геометрію. '
                    'Бергштрихи не будуть побудовані.')
                return

            polygon = bbox_geom
        else:
            # Variant 1: upper start→end, connector upper_end→lower_end,
            #            lower end→start, connector lower_start→upper start
            ring = upper_pts + list(reversed(lower_pts)) + [upper_pts[0]]
            poly_geom = self._polygon_from_points(ring)
            mp = QgsMultiPolygon()
            mp.addGeometry(poly_geom.constGet().clone())
            polygon = QgsGeometry(mp)
            _debug(f'_build_bounding_polygon: variant1 isGeosValid={polygon.isGeosValid() if polygon else None}')

            if polygon is None or not polygon.isGeosValid():
                # Variant 2: upper start→end, connect to lower start,
                #            lower start→end, connect back to upper start
                # Include ALL lower points (no [1:] slice that skips first point)
                ring = upper_pts + lower_pts + [upper_pts[0]]
                poly_geom = self._polygon_from_points(ring)
                mp = QgsMultiPolygon()
                mp.addGeometry(poly_geom.constGet().clone())
                polygon = QgsGeometry(mp)
                _debug(f'_build_bounding_polygon: variant2 isGeosValid={polygon.isGeosValid() if polygon else None}')

            if polygon is None or not polygon.isGeosValid():
                QMessageBox.warning(
                    None, 'topo_ua',
                    'Загальна область укосу має самоперетин або '
                    'невалідну геометрію. Бергштрихи не будуть побудовані.')
                return

        # Create feature with slope_id
        bbox_feat = QgsFeature(bbox_layer.fields())
        bbox_feat.setGeometry(polygon)
        idx = bbox_layer.fields().indexOf('slope_id')
        if idx >= 0:
            bbox_feat.setAttribute(idx, slope_id)

        _debug(f'_build_bounding_polygon: adding feature to bbox_layer, fields count={bbox_layer.fields().count()}')
        bbox_layer.startEditing()
        ok = bbox_layer.dataProvider().addFeature(bbox_feat)
        _debug(f'_build_bounding_polygon: addFeature result={ok}')
        bbox_layer.commitChanges()
        _debug('_build_bounding_polygon: commitChanges done')

        if not ok:
            QMessageBox.warning(
                None, 'topo_ua',
                'Не вдалося додати обмежувальний полігон укосу.')
            return

        _debug(f'_SlopeDigitizer: bounding polygon built for slope_id={slope_id}')

    def _create_bbox_layer(self, config, project):
        """Create bounding polygon layer as a temporary memory layer."""
        _debug(f'_create_bbox_layer: START group={self.group_id}')
        name = config.get('bbox_name', 'Обмежуюча область укосу')
        _debug(f'_create_bbox_layer: name={name}')

        # Check if layer already exists
        for layer in project.mapLayers().values():
            if (isinstance(layer, QgsVectorLayer) and layer.isValid()
                    and layer.name() == name
                    and layer.customProperty('topo_ua/slope_bbox') == 'true'):
                _debug(f'_create_bbox_layer: existing bbox layer found: {layer.name()}')
                return layer

        specification = {
            'name': name,
            'geometry': 'MultiPolygonZM',
            'fields': [
                {'name': 'slope_id', 'type': 'string'},
            ]
        }
        _debug(f'_create_bbox_layer: specification={specification}')

        layer = self.dockwidget._layer_manager._create_memory_layer(
            specification, project.crs(), f'slope_bbox_{self.group_id}')
        if layer is None:
            _debug('_create_bbox_layer: _create_memory_layer returned None')
            return None
        _debug(f'_create_bbox_layer: memory layer created: {layer.name()} valid={layer.isValid()}')

        layer.updateFields()
        _debug(f'_create_bbox_layer: fields count={layer.fields().count()}')

        layer.setCustomProperty('topo_ua/slope_bbox', 'true')
        self.dockwidget._layer_manager._set_generated_layer_visibility(layer)

        # Style: semi-transparent gray fill, black thin outline
        fill_symbol = QgsFillSymbol.createSimple({
            'color': '128,128,128,100',
            'outline_color': '0,0,0',
            'outline_width': '0.2',
            'outline_style': 'solid',
        })
        layer.renderer().setSymbol(fill_symbol)
        layer.triggerRepaint()

        project.addMapLayer(layer)
        self.dockwidget._layer_manager._connect_layer(layer)

        _debug(f'_create_bbox_layer: created bbox layer {name}')
        return layer

    def _on_editing_stopped(self):
        """Handle editing stopped (cancellation or completion)."""
        if self._committing:
            _debug(f'_SlopeDigitizer: ignored editingStopped during internal '
                   f'commit (step={self._step})')
            return
        layer = self._current_layer
        try:
            layer.editingStopped.disconnect(self._on_editing_stopped)
        except (TypeError, RuntimeError):
            pass

        if not self._feature_added:
            # User cancelled without adding a feature
            if self._step == 'upper':
                # No upper was saved, no GUID set — just clean up
                _debug('Оцифрування верхньої лінії укосу скасовано.')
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

        slope_type = self._slope_type_label(self.group_id)
        _debug(f'Створення укосу {slope_type} скасовано. '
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
        # Скидаємо прапор внутрішньої активації, якщо він залишився встановленим
        self.dockwidget._slope_internal_activation = False
        _debug('_SlopeDigitizer: cleaned up')
