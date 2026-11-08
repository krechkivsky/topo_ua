# Журнал змін

## Невиправлені помилки та виправлення (2026-11-07)
- **Fix** Вимкнено фільтрацію legend за вмістом карти через
  `QgsLayerTreeModel.setFilterSettings(None)`. QGIS у такому режимі замінює
  значок шару на сірий generic NULL symbol під час перемальовування панелі.
- **Fix** Менеджер шарів створюється під час завантаження плагіна, а не лише
  після першої візуалізації доквіджета. Це гарантує, що фільтр legend і
  оновлення renderer підключені до побудови layer tree; QML, SLD і renderer
  не змінюються.



## v0.1.1 (2026-11-02)
- **New** Created VS Code like UI with original icons
- **New** Start from scale 1:500 only
