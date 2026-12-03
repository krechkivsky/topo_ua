__version__ = "1.1.0"


def classFactory(iface):
    from .topo_ua import TopoUa
    return TopoUa(iface)
