def classFactory(iface):
    from .topo_ua import TopoUa
    return TopoUa(iface)
