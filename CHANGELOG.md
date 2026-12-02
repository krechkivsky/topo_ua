# Журнал змін

## v1.0.0 — Підготовка до публікації (2026-12-02)
- **New** Додано файл LICENSE (GNU GPL v3+)
- **New** Додано файл README.md (англійська)
- **New** Додано файл README_UK.md (українська)
- **New** Додано файл PUBLICATION_AUDIT.md (аудит відповідності вимогам QGIS Plugin Repository)
- **New** Додано файл QGIS_PUBLICATION_REQUIREMENTS.md (вимоги репозиторію)
- **New** Додано файл RELEASE_CHECKLIST.md (чекліст релізу)
- **New** Додано поле `license=GPLv3+` у metadata.txt
- **New** Додано поле `changelog` у metadata.txt
- **Fix** Оновлено опис `description` у metadata.txt
- **Fix** Оновлено опис `about` у metadata.txt

## Невиправлені помилки та виправлення (2026-11-07)
- **Fix** Вимкнено фільтрацію legend за вмістом карти через
  `QgsLayerTreeModel.setFilterSettings(None)`. QGIS у такому режимі замінює
  значок шару на сірий generic NULL symbol під час перемальовування панелі.
- **Fix** Менеджер шарів створюється під час завантаження плагіна, а не лише
  після першої візуалізації доквіджета. Це гарантує, що фільтр legend і
  оновлення renderer підключені до побудови layer tree; QML, SLD і renderer
  не змінюються.

## Інтерфейс нормативних пояснень (2026-11-09)
- **Fix** Заголовок доквіджета уніфіковано для всіх сторінок; прибрано
  внутрішній SVG group ID з тексту нормативних пояснень.
- **Note** Пояснення для груп читаються з їхнього SVG `<desc>`. Наразі такі
  прив’язки є лише в `SVG/01.01.svg`; інші SVG-сторінки потребують відповідних
  `<desc>` з номерами з `explanation.ini`.


## v0.1.1 (2026-11-02)
- **New** Created VS Code like UI with original icons
- **New** Start from scale 1:500 only
