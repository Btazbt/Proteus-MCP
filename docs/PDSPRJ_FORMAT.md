# Proteus 8 (`.pdsprj`) Binary Format Specification

Reverse-engineered specification for Labcenter Proteus 8 project files, verified against a 43-project Proteus 8.16 SP3 (`RELEASE="816" FILEVER="847"`) corpus including single-sheet samples, multi-sheet hierarchical designs (`RPi Circuits CDR_v2-pnppro8.pdsprj`, 12–13 sheets), and incremental GUI-edit diffs.

## Attribution & Open-Source References Checked

| Repository | License | What it provided |
|---|---|---|
| [Fretzzz/proteus-mcp](https://github.com/Fretzzz/proteus-mcp) | **MIT** | `docs/FORMAT.md`, `src/format/dsn.ts`, `src/format/cdb.ts`, `src/format/edit.ts` — verified 634-sample layout for `ROOT.DSN` labels/components/wires/terminals/junctions, `ROOT.CDB` pin lists & part records, property newline rules, and pointer-relocation safety. |
| [Xedygen/proteus-mcp](https://github.com/Xedygen/proteus-mcp) | **MIT** | `docs/FORMAT.md`, `src/proteus_mcp/dsn.py`, `src/proteus_mcp/devices.py` — complete object-stream round-tripper for Proteus 8.6, wire **first-holder orientation rule**, **second-holder ordering rule**, instrument records, and pin connection-point calculation. |
| [maneeshacooray/proteus-veiwer](https://github.com/maneeshacooray/proteus-veiwer) | **None** | `src/dsn.js` — used **strictly as a read-only format reference** (no code copied); documented the embedded symbol/device 8-word/4-word headers, graphics primitives, and subcircuit `0x05` structure. |
| `shfylqlby/Proteus-MCP` | Unverified (GitHub API returned HTTP 403) | Not used. |

## Confidence Tags

- **[V-CORPUS]**: Verified byte-for-byte across our 43-project Proteus 8.16 corpus (43/43 byte-identical round-trip for both `ROOT.DSN` and `ROOT.CDB`, and verified with Proteus-MCP 1.0.5's headless `proteus_read_project`).
- **[V-EXT]**: Verified in real Proteus 8.6/8.13 by Xedygen/Fretzzz and structurally identical in Proteus 8.16; pending live Proteus 8.16 GUI open test.
- **[I]**: Inferred from incremental diffs; consistent across all 43 corpus files.

---

## 1. Units & Conventions [V-CORPUS]

- All integers are **little-endian** (`u8`, `u16`, `u32`, `i16`, `i32`).
- `pstr`: `u8 length` followed by `length` Latin-1 bytes.
- `cstr`: NUL-terminated Latin-1 string.
- **Coordinates**: signed `i32` in units of **10 nm**:
  - `1 inch = 2,540,000`
  - `1 thou (mil) = 2,540`
  - `0.1 inch (default schematic grid) = 254,000`
  - **+X** points right, **+Y** points **up**. Sheet is centered on `(0, 0)`.
- **Transforms** (4 bytes): `i16 rotation` (tenths of a degree CCW, e.g. `900 = 90°`) + `u16 mirror` (`1 = mirror X`, `2 = mirror Y`).

---

## 2. `.pdsprj` ZIP Container [V-CORPUS]

Standard deflate ZIP archive. Typical entries:

| Entry | Role |
|---|---|
| `PROJECT.XML` | Plain XML: `<TIMESTAMP RELEASE="816" FILEVER="847" MODIFIED="..." CREATED="..."/>`, `<TITLE>`, scripts, variants |
| `ROOT.DSN` | Binary ISIS schematic (all sheets, embedded library, objects, sheet directory, SPICE options) |
| `ROOT.CDB` | Binary component/sheet database (hierarchy tree, sheet titles/order, pin lists, part records) |
| `GRAPHS.DAT` | Simulation graph definitions/data (optional; preserved verbatim) |
| `ROOT.LYT` | PCB layout (optional; preserved verbatim) |
| `SCRIPTS/PWRRAILS.DAT`, `SCRIPTS/REQUIRES.DAT`, `SCRIPTS/DSNNOTES.TXT` | Power rail bindings & notes (optional; preserved verbatim) |
| `PROJNOTES.PN`, `PREVIEW/ROOT.SVG`, `FIRMWARE*` | Project notes, thumbnail, VSM firmware (optional; preserved verbatim) |

---

## 3. `ROOT.DSN` Layout [V-CORPUS]

```
0x0000: "ISIS SCHEMATIC FILE\x1a" + header (title, author, dates, ~0x104 bytes)
        "DESIGN CONFIGURATION DATA\x1a" + graphic styles, colors, fonts
        Embedded Library Section:
          0xFE 0xFF                        (Symbol table: $MKR..., $PIN..., $TER..., probes, active frames)
            repeat: pstr name, u32 timestamp, u32 size (includes itself), (size - 4) bytes
          0x00                             (end of symbol table)
          0xFE 0xFF                        (Device table: RES, CAP, AND, BAT42, PC817, ...)
            repeat: pstr name, u32 timestamp, u32 size (includes itself), (size - 4) bytes
          0x00                             (end of device table)
        u32 dir_ptr                        (absolute file offset of sheet directory, 4 bytes before 1st section)
        repeat per sheet / sub-circuit:
          "ISIS CIRCUIT FILE\x1a"
          7 bytes flags (00 09/01 00 01 00 01 00)
          i32 width, i32 height
          2 bytes (00 00)
          "OBJECT DATA\x00"
          <object records...>
          0xFF                             (end of object stream)
@dir_ptr: Sheet Directory:
          u16 count
          repeat count:
            u32 uid                        (matches ROOT.CDB sheet table dsn_uid!)
            pstr name                      ("CCT000", "CCT001", ..., "__DEFAULT__", or subckt name)
            u16 flags                      (0x0000 for root/default/subckt, 0x0002 for additional root sheets)
            u32 section_offset             (absolute file offset of "ISIS CIRCUIT FILE\x1a")
        Trailer: SPICE simulation options (ABSTOL, RELTOL, etc.)
```

### 3.1 Absolute Pointers & Wire Ordering Rules [V-CORPUS / V-EXT]

- **Every wire reference** in components, terminals, junctions, and instruments is an **absolute `u32` file offset** pointing to the first byte (the `flags` byte) of that wire record (`0` = unconnected).
- **Sheet directory offsets** and `dir_ptr` are also absolute file offsets.
- **First-holder orientation rule [V-EXT]**: A wire's `points[0]` MUST lie at whichever of its two holders appears **earlier** in the object stream (or earlier pointer slot on the same object); `points[-1]` lies at the second holder. Reversed points draw diagonal ratsnests in Proteus.
- **Second-holder ordering rule [V-EXT]**: Each wire record MUST be serialized immediately after the object that holds its **second** reference, in that holder's pointer slot order.

### 3.2 Embedded Library & Pin Tables [V-CORPUS]

- Both library tables are self-contained (zero internal file offsets) and sorted alphabetically by name.
- Transplanting a device from a donor `.pdsprj` copies its raw entry from `table[1]` plus any missing `$PIN...` glyph entries from `table[0]`; transplanting a terminal copies `$TER...` from `table[0]`.
- Device entry header (after `pstr name`): 8 `u32` words `[ts, size, size2, pin_count, 0x10001, unk, gfx_count, 1]`, followed by `gfx_count` length-prefixed graphics records, followed by `pin_count` packed pin records:
  `4B flags, i32 x, i32 y, i16 angle(0.1°), u16 mirror, cstr glyph, cstr name, cstr number`.
  Connection point = `(x, y)` + glyph length (`254000` for `$PINSHORT`, `508000` otherwise) along pin direction.

### 3.3 Object Records (inside `OBJECT DATA\x00` ... `0xFF`)

#### Text Label Sub-Record [V-CORPUS]
```
0xFF, pstr text, i32 x, i32 y, 6B transform/justification,
u32 style_len (includes itself), (style_len - 4) bytes style
```
Style tail contains `0x01 0x20 0xFF <u8 visible> cstr font cstr LABEL_KIND 4B 0x00`.

#### Property Storage Rule [V-CORPUS]
After a `PROPERTIES` (or `SCRIPT`) text label comes `u32 full_len`:
- If `len(label.text) == full_len`: text is stored **inline** inside the label; no extra bytes follow.
- Otherwise: `full_len` raw Latin-1 bytes follow immediately (**block** storage). Never pad shortened blocks with extra `\n`.

#### Component (`kind` in `0x00, 0x08`, followed by `0xFF`) [V-CORPUS]
```
u8 kind
4 × TextLabel (COMPONENT ID, COMPONENT VALUE, SUBCKT NAME / 2nd VALUE, PROPERTIES)
u32 props_len [+ props_bytes if not inline]
u16 pin_count
pstr device_name
i32 x, i32 y
4B transform (i16 rot_tenths, u16 mirror)
u32 identity                   (unique objectIndex matching ROOT.CDB)
pin_header                     (9 bytes in Proteus 8.6-8.16; 5 bytes in older 8.0; 13 bytes in some newer variants)
pin_count × u32 wire_offset    (in symbol pin order)
```

#### Wire / Bus Wire (`flags` in `0x00, 0x01`, style ending in `"WIRE\x00"`) [V-CORPUS]
```
u8 flags                       (0 = wire, 1 = bus wire)
u32 style_len, (style_len - 4)B style  (ends with "WIRE\x00" or "BUS WIRE\x00")
u16 label_count, label_count × TextLabel ("WIRE LABEL")
u16 point_count, point_count × (i32 x, i32 y)
```

#### Junction / Connection Node (`kind == 0x01`) [V-CORPUS]
```
0x01, i32 x, i32 y, 4 × u32 wire_offset  (used slots first, 0s last)
```

#### Terminal (`kind == 0x10`) [V-CORPUS]
```
0x10, i32 x, i32 y, 4B transform, pstr device ("$TERGROUND", "$TERPOWER", "$TERINPUT", "$TEROUTPUT", "$TERDEFAULT", ...),
6B attributes, TextLabel ("TERMINAL LABEL"), u32 wire_offset
```

#### Other Decoded Object Kinds [V-CORPUS]
- **Instrument** (generators `M...` / probes `P...`): `kind, xy, transform, u16, pstr id, pstr device, 2×TextLabel, props, u16 flags, u32 wire1, u32 wire2_or_tail` (+ `u8, u32 n, (n-4)B` for `M*`).
- **2D Graphic** (`0x20, 0x21`): `kind, xy, transform, u32 len, (len-4)B body`.
- **Script / Notes Block** (`0x02`): `0x02, xy, transform, TextLabel ("SCRIPT"), u32 text_len [+ bytes if not inline]`.
- **Sub-circuit Block** (`0x05`): `0x05, 16B bbox, u16, 3×TextLabel (SUBCKT ID, SUBCKT NAME, PROPERTIES), props`.
- **Active Region** (`0x22`): `0x22, 16B bbox, TextLabel`.
- **Region / View Marker** (`0x23`): fixed 21 bytes (`0x23, u32 id, 16B bbox`).
- **Undecoded in 15/43 graph/legacy samples**: `0x28` (on-sheet simulation graphs) and length-prefixed `0x00` simulation probe records. `pdsprj.py` preserves undecoded sections verbatim and refuses to shift them if they contain wires.

---

## 4. `ROOT.CDB` Layout [V-CORPUS]

```
u32 version                    (7 in Proteus 8.16, 2 in legacy 8.0)
u32 n_nodes
repeat n_nodes:                (hierarchy tree: ROOT + sub-circuit instances)
  u32 node_id, u32 parent_id, pstr name, u8 node_flag, u32 f1, u32 f2
u32 unknown_one                (always 1)
u32 n_sheets
repeat n_sheets:               (sheet / page table!)
  u32 cdb_sheet_id
  u32 dsn_uid                  (links to ROOT.DSN sheet directory entry uid)
  u32 parent_node_id           (1 = ROOT sheet, 0 = __DEFAULT__)
  pstr title                   (sheet display title, e.g. "Alt A - Schottky Clamp")
  u32 page_order               (10, 20, 30, ...)
  u32 flags                    (0)
tail:
  pin lists:  <u32 objectIndex> <pstr ref> <u32 pinCount> pinCount × (<pstr pinName> <pstr pinNum>)
  parts:      <pstr ref> <pstr value> <pstr device> <pstr package> <u32 propsLen> <propsText>
```

### CDB version 7 component tables

An added component must also be registered in ROOT.CDB. Otherwise Proteus 8.16 treats it as unannotated and assigns a new reference (for example, R99 became R1).

```
u32 instance_count
repeat instance_count:
  u32 instance_id, u32 cdb_sheet_id, u32 0, u32 dsn_component_identity
  pstr ref
  u32 pin_count
  repeat pin_count: pstr pin_name, pstr pin_number
  u32 0, u32 linked_part_id, u32 flags
14 bytes: 01 00 00 00 01 00 00 00 00 00 01 00 00 00
u32 part_count
repeat part_count:
  5 × u32 header (first is part_id)
  pstr ref, pstr value, pstr device, pstr package
  u32 (length(properties) + 5), properties, u8 0
4 trailing zero bytes (in the basic test projects)
```

Live validation of the nine editing operations in Proteus 8.16 SP3 is recorded in [validation/REPORT.md](validation/REPORT.md).

**Key finding on multi-sheet naming**: Sheet display titles live in the `ROOT.CDB` sheet table (keyed by `dsn_uid`), NOT in the hierarchy node `"ROOT"`. Editing the node name renames the root hierarchy (which caused PR #12's root-rename bug); editing `CdbSheet.title` sets the sheet's title cleanly.
