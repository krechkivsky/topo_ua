import os
from pathlib import Path

from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QFontDatabase
from qgis.core import Qgis, QgsMessageLog


_REGISTRY_ATTRIBUTE = '_topo_ua_registered_fonts'
_LOG_TAG = 'topo_ua'
_MODULE_REGISTRY = {}


def _log(message, level):
    QgsMessageLog.logMessage(
        f'[topo_ua fonts] {message}', _LOG_TAG, level)


def _application_registry():
    application = QCoreApplication.instance()
    if application is None:
        return None

    registry = getattr(application, _REGISTRY_ATTRIBUTE, None)
    if registry is None:
        registry = {}
        try:
            setattr(application, _REGISTRY_ATTRIBUTE, registry)
        except (AttributeError, TypeError):
            return _MODULE_REGISTRY
    return registry


def load_embedded_fonts(plugin_dir):
    fonts_dir = Path(plugin_dir).resolve() / 'fonts'
    try:
        if not fonts_dir.is_dir():
            _log(f'Каталог шрифтів відсутній: {fonts_dir}',
                 Qgis.MessageLevel.Warning)
            _log('Підсумок: файлів 0, зареєстровано 0, помилок 1; '
                 'гарнітур немає.',
                 Qgis.MessageLevel.Info)
            return
        font_files = sorted(
            (path for path in fonts_dir.glob('*.ttf') if path.is_file()),
            key=lambda path: path.name.casefold())
    except OSError as error:
        _log(f'Не вдалося прочитати каталог fonts: {error}',
             Qgis.MessageLevel.Warning)
        _log('Підсумок: файлів 0, зареєстровано 0, помилок 1; '
             'гарнітур немає.',
             Qgis.MessageLevel.Info)
        return

    registry = _application_registry()
    errors = 0
    registered = 0
    families = []

    if not font_files:
        _log(f'У каталозі {fonts_dir} файлів TTF не знайдено.',
             Qgis.MessageLevel.Info)

    for font_path in font_files:
        registry_key = os.path.normcase(str(font_path.resolve()))
        entry = registry.get(registry_key) if registry is not None else None
        if entry is None:
            if registry is None:
                _log(f'{font_path.name}: немає активного екземпляра Qt '
                     'для реєстрації шрифту.',
                     Qgis.MessageLevel.Warning)
                errors += 1
                continue

            try:
                font_id = QFontDatabase.addApplicationFont(str(font_path))
            except (RuntimeError, TypeError) as error:
                _log(f'{font_path.name}: помилка реєстрації шрифту: {error}',
                     Qgis.MessageLevel.Warning)
                errors += 1
                continue

            if font_id < 0:
                _log(f'{font_path.name}: Qt не зареєстрував шрифт.',
                     Qgis.MessageLevel.Warning)
                errors += 1
                continue

            entry = (font_id, ())
            registry[registry_key] = entry
            try:
                font_families = tuple(
                    family for family in
                    QFontDatabase.applicationFontFamilies(font_id)
                    if family.strip())
            except (RuntimeError, TypeError) as error:
                _log(f'{font_path.name}: не вдалося отримати назву '
                     f'гарнітури: {error}',
                     Qgis.MessageLevel.Warning)
                errors += 1
                continue

            entry = (font_id, font_families)
            registry[registry_key] = entry

        font_families = entry[1]
        if not font_families:
            _log(f'{font_path.name}: Qt не повернув назву гарнітури.',
                 Qgis.MessageLevel.Warning)
            errors += 1
            continue

        registered += 1
        for family in font_families:
            if family not in families:
                families.append(family)

    family_summary = ', '.join(families) if families else 'немає'
    _log(
        f'Підсумок: файлів знайдено {len(font_files)}, '
        f'успішно зареєстровано {registered}, помилок {errors}; '
        f'гарнітури: {family_summary}.',
        Qgis.MessageLevel.Info)
