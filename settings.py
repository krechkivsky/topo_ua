"""Settings storage dedicated to the topo_ua plugin."""

from qgis.PyQt.QtCore import QSettings


def plugin_settings():
    """Return QSettings isolated from other plugins."""
    return QSettings('topo_ua', 'topo_ua')
