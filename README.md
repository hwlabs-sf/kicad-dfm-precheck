# kicad-dfm-precheck

A pre-fab linter for KiCad boards and schematics, in one file of standard-library Python.

It reads `.kicad_pcb` and `.kicad_sch` S-expressions directly — no KiCad install, no `pcbnew`
Python module, no file conversion — and reports the three mistakes that most often survive design
review and only appear after the boards are on the bench:

| Code | Severity | Check |
| :--- | :--- | :--- |
| `DFM001` | error | via annular ring below the fab minimum (default 0.13 mm) |
| `DFM002` | error | through-hole pad annular ring below the minimum |
| `DFM010` | error | placeholder symbol value left in the schematic (`R_US`, `C_US`, `?`, `TBD`) |
| `DFM011` | error / warning | pad still on an `unconnected-*` net (error on active parts) |

The default annular limit is 0.13 mm because that is where cheap prototype fabs start charging more
or drilling worse. Set your own with `--min-annular`.

## Usage

```bash
python dfm_check.py board.kicad_pcb schematic.kicad_sch
```

```
dfm_check: 2 file(s), 3 via(s), 2 through-hole pad(s), 6 symbol(s)

ERROR   DFM001  via at (30, 40): annular ring 0.100 mm is below the 0.13 mm minimum (size 0.6 mm, drill 0.4 mm)
ERROR   DFM002  U2 pad A1 at (-4.5, 3): through-hole annular ring 0.100 mm is below the 0.13 mm minimum (size 1.2 mm, drill 1 mm)
ERROR   DFM010  C5: placeholder value 'C_US' left in the schematic
ERROR   DFM010  R3: placeholder value 'R_US' left in the schematic
ERROR   DFM010  R4: placeholder value 'TBD' left in the schematic
ERROR   DFM011  U2 pad A1: pad still on net 'unconnected-(U2-PadA1)' - an active part pin left floating
WARNING DFM011  R1 pad 2: pad still on net 'unconnected-(R1-Pad2)' - check whether this pin is intentionally unused

6 error(s), 1 warning(s) - fix before ordering
```

| Flag | Default | Meaning |
| :--- | :--- | :--- |
| `--min-annular` | `0.13` | minimum annular ring, millimetres |
| `--json` | off | machine-readable report |
| `--strict` | off | warnings also fail the run |

Exit codes: `0` clean, `1` findings, `2` unreadable or unparseable file.

The fixtures in `fixtures/` are the two files the output above came from. Run it, then change a
number and watch the finding appear or disappear.

## Why these three checks

**Annular ring.** A via at 0.6 mm / 0.4 mm drill has 0.10 mm of copper around the hole. It passes
DRC because DRC compares against the board's own design rules, not the fab's capability. The board
etches, drills, and then breaks at temperature cycling. This is a one-line arithmetic check that
nobody runs because the tool asks for the wrong number.

**Placeholder values.** `R_US` is what KiCad's symbol picker inserts when you choose the US symbol
style of `Device:R`. It looks like a real value, it satisfies ERC, and it survives to the BOM.
The BOM then orders nothing, or someone orders a guess.

**`unconnected-*` nets.** KiCad names a floating pin's net `unconnected-(U2-PadA1)`. That is a
useful signal: on a resistor it may be deliberate, on a USB connector or a charger IC it is usually a
pin you forgot to tie off. The checker splits those two cases by reference prefix rather than
treating every unconnected pin as an error.

## How it parses

A small recursive-descent reader for S-expressions: atoms, quoted strings with backslash escapes,
nested lists, and the ability to say which line failed. KiCad's format is regular enough that this
stays around 40 lines, and it avoids depending on `sexpdata` or a KiCad Python environment that is
different on every machine.

Annular ring is computed as `(size - drill) / 2`. For a circular through-hole pad, `size` may carry
two numbers; the smaller one is used, which is the conservative reading for an oblong pad.

## Limits, stated plainly

- It reads geometry, not intent. A 0.10 mm ring on a via that the fab has explicitly approved is
  still reported.
- It does not check clearances, current capacity, stack-up, impedance, or the silkscreen over pads.
  KiCad's own DRC does some of that better.
- It does not follow hierarchical sheets: it checks the symbol properties present in the file it was
  given, so a project should pass every `.kicad_sch` in the tree.
- Version coverage is KiCad 6 and later, where `(property "Reference" ...)` is used; `fp_text
  reference` from KiCad 5 is also read.

## Tests

```bash
python -m unittest -v
```

21 tests: the S-expression reader against escaped quotes, unbalanced input and unterminated strings;
each rule against the fixtures, including a limit tight enough to catch a passing via; the clean
board path; and the CLI exit codes.

## License

MIT. See [LICENSE](LICENSE).
