# Topo UA

[Переглянути українську версію](README_UA.md)

Topo UA is a QGIS plugin designed to create and format topographic plans in accordance with Ukrainian normative cartographic standards.

---

## About the Plugin

The Topo UA plugin helps Ukrainian surveyors, land management specialists, and architects create topographic plans in accordance with the Normative Collection "Conventional Signs for Topographic Plans at Scales 1:5000, 1:2000, 1:1000, 1:500" (Ministry of Ecology and Natural Resources of Ukraine, 2001).

The plugin organizes normative symbols by thematic sections of the normative collection, which simplifies finding and placing the correct cartographic symbol for any object on the plan.

---

## Plugin Icon

The plugin icon is a small image with the text "Топо" on a white background with blue-yellow frames. It is located on the QGIS toolbar among other plugin icons. Clicking the icon opens or closes the plugin panel.

---

## Plugin Dock Widget

The plugin dock widget is a panel that displays normative symbols organized by sections, pages, and groups.

- To open the dock widget, click the plugin icon on the QGIS toolbar.
- To hide the dock widget, click the same icon again.
- The widget remembers the state of sections and pages between sessions.

---

## Features

- **Normative symbols** — access to Ukrainian cartographic symbols organized by sections and pages
- **Multiple scales** — support for scales 1:5000, 1:2000, 1:1000 and 1:500 topographic plans
- **Floating panel** — floating docked widget with a navigation tree of sections and pages
- **Layer management** — automatic creation and configuration of layers for each symbol group
- **Geometry reversal** — context menu action for reversing selected line and polygon geometries
- **QML styles** — preconfigured QGIS layer styles (QML) for each symbol group
- **SVG symbols** — scalable vector graphics for all normative symbols
- **Developer mode** — possibility to overwrite the source QML library with modified layers in the project

---

## Installation

1. Open QGIS
2. Go to **Plugins ‣ Manage and Install Plugins…**
3. On the **All** tab, find **topo_ua**
4. Click **Install Plugin**
5. The **topo_ua** panel will appear in the left dock area

Alternatively, install from ZIP:
1. Download the latest ZIP release from the [repository](https://github.com/krechkivsky/topo_ua/releases)
2. In QGIS, go to **Plugins ‣ Manage and Install Plugins…**
3. Click **Install from ZIP** and select the downloaded file

---

## Usage

1. **Open the panel** — click the **topo_ua** icon on the toolbar or go to **Plugins ‣ topo_ua**
2. **Select a thematic section** — select the section button on the left of the dock widget
3. **Select a page** — use the page navigator to browse symbol pages
4. **Help for conventional sign** — right-click on the hyperlink to view its description
5. **Create objects** — click on the map canvas to place the selected symbol as a new object
6. **Format the plan** — save the project (QGS project with same-named GPKG according to the Order on Topographic Survey at scales 1:5000, 1:2000, 1:1000 and 1:500)

---

## Requirements

- **QGIS**: 4.2.0 or newer
- **Python**: 3.x (bundled with QGIS)
- **External dependencies**: none

---

## Data and Resources

The plugin includes:

- **QML styles** — style layers for each symbol group at multiple scales
- **SVG symbols** — vector graphics for all normative cartographic symbols
- **JSON field definitions** — attribute field definitions for each symbol layer
- **Explanations** — normative text descriptions from the Order on Topographic Survey at scales 1:5000, 1:2000, 1:1000 and 1:500

Relative paths are used for all resources, so the plugin works regardless of where the QGIS project is saved.

---

## License

This plugin is licensed under the terms specified in the LICENSE file.

---

## Support and Bug Reports

Report issues and feature requests at: https://github.com/krechkivsky/topo_ua/issues

---

## Acknowledgements

Normative cartographic symbols and explanatory texts are based on Ukrainian normative documents for topographic survey and mapping.
