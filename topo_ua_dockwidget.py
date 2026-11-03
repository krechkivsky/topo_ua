from pathlib import Path

from qgis.PyQt import QtCore, QtGui, QtWidgets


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
            heading = QtWidgets.QLabel(title, page)
            heading.setWordWrap(True)
            heading.setStyleSheet('font-weight: 600; font-size: 14px;')
            page_layout.addWidget(heading)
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
        settings_heading = QtWidgets.QLabel('Налаштування', settings_page)
        settings_heading.setStyleSheet('font-weight: 600; font-size: 14px;')
        settings_layout.addWidget(settings_heading)
        settings_layout.addStretch(1)
        self._pages['settings'] = settings_page
        settings_button.clicked.connect(lambda: self.show_section('settings'))

        self.stack = QtWidgets.QStackedWidget(root)
        for page in self._pages.values():
            self.stack.addWidget(page)
        row.addWidget(self.activity_bar)
        row.addWidget(self.stack, 1)
        self.setWidget(root)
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
        self.setWindowTitle('Налаштування' if key == 'settings' else
                            next(title for section_key, title, _ in SECTIONS
                                 if section_key == key))
        self._set_active_button(key)

    def _set_active_button(self, key):
        for button_key, button in self._buttons.items():
            button.setChecked(button_key == key)
            button.setStyleSheet(
                'QToolButton { border: 1px solid #a0a0a0; border-radius: 4px; }'
                'QToolButton:checked { background-color: #cfe3f5; border: 2px solid #2878b8; }'
            )
