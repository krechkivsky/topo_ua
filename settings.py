"""Settings storage dedicated to the topo_ua plugin."""

from qgis.PyQt.QtCore import QSettings

DEVELOPER_MODE_KEY = 'developer_mode'


def plugin_settings() -> QSettings:
    """Return QSettings isolated from other plugins."""
    return QSettings('topo_ua', 'topo_ua')


def is_developer_mode() -> bool:
    """Return True if developer / library authoring mode is enabled.

    In normal mode (False), user changes to layers/styles in their project
    are saved only to the project GeoPackage (layer_styles) and never overwrite
    the plugin's reference library in QML/*.
    """
    return plugin_settings().value(DEVELOPER_MODE_KEY, False, type=bool)


def set_developer_mode(enabled: bool) -> None:
    """Enable or disable developer / library authoring mode."""
    plugin_settings().setValue(DEVELOPER_MODE_KEY, bool(enabled))
