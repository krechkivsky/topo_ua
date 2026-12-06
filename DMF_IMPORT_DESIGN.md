# DMF Import Design Document

**Plugin:** Topo UA (QGIS 4 / Qt 6)  
**Target Format:** DMF (GeoSystem Digital Map Format) version 1.10  
**Source Documentation:** `C:\Digitals\Docs\DMF.doc` (Microsoft Word for Windows 95, binary .doc, cp1251 text)  
**Status:** Design only — no plugin code changes at this stage

---

## 1. Overview

DMF (Digital Map Format) is a binary vector map format by GeoSystem, version 1.10. The format stores three-dimensional cartographic information in vector representation. A DMF file consists of four variable-length segments:

| Segment | Purpose |
|---------|---------|
| Map Header | Signature and general map parameters (fixed 946 bytes: 32 signature + 4 HeaderSize + 910 body) |
| Layers | Layer classifier with visualization attributes |
| Parameters | List of map parameters with visualization attributes |
| Symbols | Vector symbol library |
| Objects | Object coordinates and parameter values |

---

## 2. Binary Data Type Conventions

Per the DMF specification:

| Type | Size | Notes |
|------|------|-------|
| Integer | 4 bytes | Unless explicitly stated otherwise |
| Real | 10 bytes | Unless explicitly stated otherwise — **uncertain encoding** |
| ShortString[N] | N+1 bytes | First byte = actual string length, followed by N bytes of text |
| Char | 1 byte | Single character |
| Byte | 1 byte | Unsigned byte |
| Word | 2 bytes | 16-bit unsigned |
| T3D | 30 bytes | Three Real values (X, Y, Z) |
| T3DFrame | 120 bytes | Four T3D elements |

Text data is indicated in single quotes `' '`. Special characters are indicated in angle brackets `<>`.

---

## 3. Binary Structure Schema

### 3.1 Map Header (946 bytes total)

| Offset | Field | Size | Type | Description |
|--------|-------|------|------|-------------|
| 0 | Signature | 32 | Text | `'GeoSystem DMF, Version 1.10'` + byte `<26>` padding |
| 32 | HeaderSize | 4 | Integer | Size of header body (= 910). Use this to determine actual header size. |
| 36 | Scale | 10 | Real | Map scale denominator |
| 46 | Count | 4 | Integer | Number of topographic objects on the map |
| 50 | Units | 4 | Integer | Reserved |
| 54 | Status | 4 | Integer | Reserved |
| 58 | Frame | 120 | T3Dframe | Coordinates of 4 frame corners, clockwise from bottom-left. Each corner is T3D (X,Y,Z as Real). |
| 178 | Name | 256 | ShortString | Map name |
| 434 | LeftFile | 256 | ShortString | Left raster file (stereo pair) or map for mono mode |
| 690 | RightFile | 256 | ShortString | Right raster file (stereo pair) |

**Uncertain:** Real type encoding (10 bytes is non-standard; IEEE 754 double is 8 bytes). May be custom extended precision or x87 80-bit format.

---

### 3.2 Layers List (variable length)

**Segment Header (17 bytes):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| TotalSize | 4 | Integer | Total bytes in layers list |
| HeaderSize | 4 | Integer | Header size (= 13) |
| Count | 4 | Integer | Number of layer elements |
| Status | 4 | Integer | Reserved |
| MinService | 4 | Integer | First service element number = -10. Service layers numbered from MinService to 0. |
| Reserve | 1 | Byte | Reserved |

**Layer Element (variable, preceded by Size field):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Size | 4 | Integer | Bytes in element structure (following Size field) |
| Status | 4 | Integer | Byte 4 (MSB): layer object type: 0=group layer, 1=polygon/polyline, 2=smooth polygon/polyline, 3=picket, 4=symbol, 5=frame/legend, 6=table, 7=TIN, 8=sheet markup. Byte 3: layer state: 0=editable, 1=marking, 2=visible, 3=invisible. Byte 1: localization flag for polygon/polyline layers (1=polygon, 0=polyline). |
| | 4 | Integer | Layer code |
| MinScale | 4 | Integer | Denominator of largest scale for layer |
| MaxScale | 4 | Integer | Denominator of smallest scale for layer |
| PenColor | 4 | Integer | Object line color (RGB) |
| PenWidth | 4 | Integer | Object line width in 0.1 mm |
| BrushColor | 4 | Integer | Object fill color (RGB) |
| FontColor | 4 | Integer | Font color |
| FontSize | 4 | Integer | Font size in points |
| PenStyle | 1 | Byte | Object line type (GDI format) |
| BrushStyle | 1 | Byte | Object fill type (GDI format) |
| FontStyle | 1 | Byte | Reserved |
| Name | variable | ShortString | Layer name (first byte = actual length) |
| FontName | variable | ShortString | Font name (reserved) |
| Reserve | 4 | Integer | Reserved |
| ParamLength | 4 | Integer | Length of parameter bit array available to layer |
| Params | variable | Bits | Bit array of available layer parameters. Bit = 1 means parameter available. First 11 bits = fixed parameters (numbers 10 to 0). |
| Symbol | 4 | Integer | Symbol number in symbol library |
| Format | variable | ShortString | Reserved |
| Reference | 4 | Integer | Layer reference counter |
| PenWidth100 | 4 | Integer | Line width addition (in 0.01 mm) |
| FontSize10 | 4 | Integer | Font size addition (in 0.1 pt) |

**Uncertain:** Exact bit positions within Status field not fully specified for all sub-fields.

---

### 3.3 Parameters List (variable length)

**Segment Header (17 bytes):** Same structure as Layers header.

**Parameter Element (variable, preceded by Size field):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Size | 4 | Integer | Bytes in element structure (following Size field) |
| Status | 4 | Integer | Byte 4 (MSB): parameter type: -1=Byte, -2=Word, -3=Integer, -4=Real, -5=String, -6=Boolean, -7=File reference, -8=List, -9=Table. All parameter values stored as text regardless of type. Byte 3: parameter state: 0=editable, 1=marking, 2=visible, 3=invisible. |
| | 4 | Integer | Parameter code |
| MinScale | 4 | Integer | Denominator of largest scale for parameter |
| MaxScale | 4 | Integer | Denominator of smallest scale for parameter |
| PenColor | 4 | Integer | Reserved |
| PenWidth | 4 | Integer | Reserved |
| BrushColor | 4 | Integer | Label fill color (RGB) |
| FontColor | 4 | Integer | Label font color (RGB) |
| FontSize | 4 | Integer | Label font size in points |
| PenStyle | 1 | Byte | Reserved |
| BrushStyle | 1 | Byte | Label fill type (GDI format) |
| FontStyle | 1 | Byte | Label font style (GDI format) |
| Name | variable | ShortString | Parameter name |
| FontName | variable | ShortString | Label font name |
| Reserve | 4 | Integer | Reserved |
| ParamLength | 4 | Integer | Length of bit array |
| Params | variable | Bits | Bit array (not used) |
| Symbol | 4 | Integer | Symbol number in symbol library |
| Format | variable | ShortString | Numeric parameter display mask (spreadsheet format). For List type: list of possible values separated by `|` (e.g., `Лиственный|Хвойный|Смешанный`). |
| Reference | 4 | Integer | Reference counter (reserved) |
| PenWidth100 | 4 | Integer | Line width addition (in 0.01 mm) |
| FontSize10 | 4 | Integer | Font size addition (in 0.1 pt) |

**Uncertain:** Byte order for Integer fields. Parameter type values are negative (-1 to -9), suggesting signed 32-bit integers.

---

### 3.4 Symbol Library (variable length)

**Segment Header (8 bytes):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Size | 4 | Integer | Total bytes in symbol library |
| Count | 4 | Integer | Number of symbols |

**Symbol Element (variable):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Size | 4 | Integer | Bytes in element structure |
| HeaderSize | 4 | Integer | Offset to beginning of graphical primitives list |
| | 4 | Integer | Reserved |
| Count | 4 | Integer | Number of graphical primitives in symbol |
| Length | 4 | Integer | Symbol length in micrometers at map scale |
| Kind | 4 | Integer | Symbol type: 0=single, 1=linear, 2=area, 3=linear-oriented, 4=linear-scalable, 5=double-linear |
| Height | 4 | Integer | Symbol height in micrometers at map scale |

**Graphical Primitive (32 bytes each, Count primitives per symbol):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Kind | 1 | Char | Primitive type: 'P'=polyline, 'C'=circle, 'R'=rectangle, 'M'=semicircle |
| Group | 1 | Byte | Primitive group number |
| PenStyle | 1 | Byte | Primitive line type (GDI format) |
| BrushStyle | 1 | Byte | Primitive fill type (GDI format) |
| PenColor | 4 | Integer | Primitive line color (RGB) |
| PenWidth | 4 | Integer | Primitive line width in microns |
| BrushColor | 4 | Integer | Primitive fill color (RGB) |
| | 4 | Integer | X coordinate of first point |
| | 4 | Integer | Y coordinate of first point |
| | 4 | Integer | X coordinate of second point |
| | 4 | Integer | Y coordinate of second point |

**Uncertain:** Coordinate units for symbol primitives (micrometers? map units?). Coordinate system not specified.

---

### 3.5 Objects List (variable length)

Object count = Count from Map Header.

**Object Header (54 bytes):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Size | 4 | Integer | Total bytes in object description |
| Format | 2 | Word | Coordinate point format record (reserved = 0) |
| HeaderSize | 4 | Integer | Header size (= 44) |
| Count | 4 | Integer | Number of points in object |
| LayerID | 4 | Integer | Object layer code |
| Kind | 4 | Integer | Reserved |
| Layer | 4 | Integer | Object layer number in layers list |
| | 4 | Integer | Unique object number |
| Status | 4 | Integer | Object status bits: bit for hidden, bit for deleted/marked (values 2 and 4 mentioned) |
| Where | 4 | Integer | Reserved |
| Scale | 4 | Real (Single) | Object scale (if different from map scale) |
| Group | 4 | Integer | Reserved |
| Parent | 4 | Integer | Reserved |
| | 4 | Integer | Symbol rotation angle in millionths of a degree |

**Object Parameters (variable, immediately follows header):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Size | 4 | Integer | Bytes in parameter description string |
| Params | variable | Char | All object parameters in text format: `<1>'parameter_name'<3>'parameter_value'<2>`. `<1>` = byte code 1, `<3>` = byte code 3, `<2>` = byte code 2. Each parameter is enclosed between byte codes 1 and 2. Between codes 1 and 3 is parameter number as text, then parameter value. If value contains byte code 5, parameter is rendered as a map label. Label parameters between `<5>` and closing `<2>` are separated by byte code 5. Possible label parameters: `'X-<value>'` (X offset in m), `'Y-<value>'` (Y offset in m), `'Z<value>'` (Z offset in m), alignment flag (after `L`: low byte = horizontal alignment 0=left, 1=center, 2=right; high byte = vertical alignment 0=top, 1=256=center, 2=512=bottom), `'O<angle>'` (label rotation angle), `'S<size>'` (font size in points on terrain, not on paper), `'P'` (curvilinear label along object contour). |

**Point Data (Count points per object):**

| Field | Size | Type | Description |
|-------|------|------|-------------|
| Status | 4 | Integer | Reserved |
| Real | 10 | Real | X coordinate (or break marker: -2684354.56) |
| Real | 10 | Real | Y coordinate |
| Real | 10 | Real | Z coordinate |

**Uncertain:** Real type is 10 bytes — non-standard. May require custom parsing. Coordinate system and units not specified in documentation.

---

## 4. Undefined / Uncertain Moments

The following aspects of the DMF 1.10 specification are **not explicitly defined** in the documentation and must be verified against real DMF files before implementation:

| # | Uncertain Moment | Specification Status | Recommended Action |
|---|-----------------|---------------------|-------------------|
| 1 | **Byte order** | Not stated | Likely little-endian (Windows origin). Verify with real DMF files. |
| 2 | **Real type encoding** | 10 bytes stated, format not specified | Non-standard size. Could be x87 80-bit extended precision or custom format. Must verify with real DMF files. |
| 3 | **Coordinate system** | Not specified | No CRS information in header. May be local/project coordinates. Verify with real DMF files. |
| 4 | **Coordinate units** | Not specified | Likely meters or map units. Verify with real DMF files. |
| 5 | **Service layers** | MinService = -10, service layers from -10 to 0 | Purpose and content of service layers not fully explained. Verify with real DMF files. |
| 6 | **Text encoding** | Not explicitly stated | Document origin suggests cp1251 (Windows Cyrillic). Verify with real DMF files. |
| 7 | **Status bit positions** | Values 2 and 4 mentioned for object status | Exact bit positions for all status flags not fully specified. Verify with real DMF files. |
| 8 | **Symbol primitive coordinate units** | Micrometers stated for Length/Height | Primitive X/Y coordinates units unclear. Verify with real DMF files. |
| 9 | **ParamLength/Params purpose** | Bit array for available layer parameters | Exact semantics not fully explained. Verify with real DMF files. |
| 10 | **Frame corner order** | "Clockwise from bottom-left" stated | Verify orientation convention with real DMF files. |

**Rule:** No assumptions will be made about uncertain characteristics without verification on real DMF files.

---

## 5. Importer Architecture

### 5.1 High-Level Design

```
DMF Importer
├── DMFReader (binary parser)
│   ├── read_header()       → MapHeader
│   ├── read_layers()       → list[Layer]
│   ├── read_parameters()   → list[Parameter]
│   ├── read_symbols()      → list[Symbol]
│   └── read_objects()      → list[MapObject]
├── DMFModel (data model)
│   ├── MapHeader
│   ├── Layer
│   ├── Parameter
│   ├── Symbol
│   ├── MapObject
│   └── SymbolPrimitive
├── DMFConverter (QGIS conversion)
│   ├── layer_to_qgs_vector_layer()
│   ├── symbol_to_qgs_symbol()
│   └── object_to_qgs_feature()
└── DMFImporter (orchestrator)
    ├── import_file(path) → bool
    ├── validate() → bool
    └── rollback() → void
```

### 5.2 DMFReader

Responsible for low-level binary parsing. Uses Python `struct` module for fixed-size fields and custom logic for variable-length fields.

**Key considerations:**
- Read segments sequentially: Header → Layers → Parameters → Symbols → Objects
- Use `HeaderSize` fields to validate segment boundaries
- Handle ShortString (length-prefixed) strings
- Handle 10-byte Real values (custom parser needed)
- Handle cp1251 text encoding for strings

### 5.3 DMFModel

Pure data classes representing DMF structures. No QGIS dependencies.

### 5.4 DMFConverter

Converts DMF model objects to QGIS equivalents:
- `Layer` → `QgsVectorLayer` (memory layer)
- `Symbol` → `QgsSymbol` (QgsMarkerSymbol, QgsLineSymbol, QgsFillSymbol)
- `MapObject` → `QgsFeature` with geometry and attributes
- Parameters → feature attributes

### 5.5 DMFImporter

Orchestrates the import process:
1. Open and validate DMF file
2. Parse all segments
3. Create QGIS layers
4. Add features to layers
5. Handle errors with rollback

---

## 6. Test Plan

### 6.1 Unit Tests

| Test | Description | Expected Result |
|------|-------------|-----------------|
| Test header parsing | Parse DMF file header, verify signature and fields | Correct MapHeader object with valid values |
| Test layer parsing | Parse layers segment, verify element count and fields | Correct list of Layer objects |
| Test parameter parsing | Parse parameters segment, verify type codes | Correct list of Parameter objects |
| Test symbol parsing | Parse symbol library, verify primitive count | Correct list of Symbol objects with primitives |
| Test object parsing | Parse objects segment, verify point count | Correct list of MapObject objects with coordinates |
| Test ShortString parsing | Parse length-prefixed strings | Correct string values |
| Test Real parsing | Parse 10-byte Real values | Correct floating-point values |

### 6.2 Integration Tests

| Test | Description | Expected Result |
|------|-------------|-----------------|
| Test full file import | Import complete DMF file | All segments parsed, QGIS layers created |
| Test layer visibility | Import file with visible/invisible layers | Correct layer visibility in QGIS |
| Test symbol rendering | Import file with symbols | Features rendered with correct symbols |
| Test parameter attributes | Import file with object parameters | Feature attributes populated correctly |
| Test object count | Import file with known object count | Correct number of features created |
| Test coordinate transform | Import file with known coordinates | Features placed at correct locations |

### 6.3 Edge Case Tests

| Test | Description | Expected Result |
|------|-------------|-----------------|
| Test empty layers | DMF file with 0 layers | No layers created, no error |
| Test empty objects | DMF file with 0 objects | Layers created with no features |
| Test missing segments | Truncated DMF file | Graceful error handling |
| Test invalid signature | Non-DMF file | Rejected with clear error |
| Test large coordinate values | File with extreme coordinate values | No overflow or crash |
| Test special characters in names | Layer/object names with Cyrillic | Correctly decoded strings |

### 6.4 Real DMF File Verification

Before finalizing the importer, the following must be verified against real DMF files:

1. Byte order (little-endian vs big-endian)
2. Real type 10-byte encoding
3. Coordinate system and units
4. Text encoding (cp1251 vs other)
5. Status flag bit positions
6. Service layer content and purpose

**Test files needed:** At least 3 real DMF files of varying complexity (simple, medium, complex).

---

## 7. Implementation Notes

### 7.1 No Plugin Code Changes at This Stage

Per requirements, no changes to Topo UA plugin code will be made during this design phase. The DMF importer will be implemented as a separate module when approved.

### 7.2 Dependencies

No new external dependencies required. Uses:
- Python standard library (`struct`, `pathlib`)
- QGIS Python API (`qgis.core`, `qgis.PyQt`)
- Existing plugin infrastructure

### 7.3 Error Handling Strategy

- Invalid signature → reject file immediately
- Truncated segment → log warning, import what's possible
- Unknown layer/parameter type → skip with warning
- Invalid Real value → log warning, use default
- All errors collected and reported to user, not silently ignored

---

## 8. References

- `C:\Digitals\Docs\DMF.doc` — DMF 1.10 format specification (Microsoft Word for Windows 95 binary document)
- QGIS 4.2.0 Python API documentation
- Qt 6 documentation

---

**Document Version:** 1.0  
**Created:** 2026-12-04  
**Next Steps:** Verify uncertain moments against real DMF files, then implement importer module
