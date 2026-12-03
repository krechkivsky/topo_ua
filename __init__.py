__version__ = "1.0.2"


def classFactory(iface):
    from .topo_ua import TopoUa
    return TopoUa(iface)
