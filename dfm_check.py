#!/usr/bin/env python3
"""dfm_check - a pre-fab sanity linter for KiCad schematics and boards.

It reads KiCad S-expression files directly (no KiCad install, no pcbnew Python
module) and reports the three classes of mistake that most often survive design
review and only show up after the boards are on the bench:

  DFM001  via annular ring below the fab's minimum (default 0.13 mm)
  DFM002  through-hole pad annular ring below the minimum
  DFM010  placeholder symbol value left in the schematic (R_US, C_US, ?, TBD)
  DFM011  a pad still on an ``unconnected-*`` net

Pure standard library. MIT licensed.

    python dfm_check.py board.kicad_pcb schematic.kicad_sch
    python dfm_check.py --json --min-annular 0.15 board.kicad_pcb
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

DEFAULT_MIN_ANNULAR_MM = 0.13

PLACEHOLDER_VALUES = {"R_US", "C_US", "L_US", "D_US", "?", "??", "TBD", "TODO", "VAL", "VALUE"}
PLACEHOLDER_PATTERN = re.compile(r"^[RCLD]_US$")
UNCONNECTED_PATTERN = re.compile(r"^unconnected-\(", re.IGNORECASE)
ACTIVE_REF_PREFIXES = ("U", "Q", "J", "CN", "P")
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


class SexprError(ValueError):
    """Raised when a file is not balanced S-expressions."""


@dataclass
class Finding:
    code: str
    severity: str
    where: str
    message: str
    source: str = ""

    def as_dict(self) -> Dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "where": self.where,
            "message": self.message,
            "source": self.source,
        }


@dataclass
class CheckResult:
    findings: List[Finding] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    vias: int = 0
    through_hole_pads: int = 0
    symbols: int = 0

    @property
    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def sorted_findings(self) -> List[Finding]:
        return sorted(
            self.findings,
            key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.code, f.where, f.message),
        )


def parse_sexp(text: str) -> List[list]:
    """Parse one or more top-level S-expression nodes into nested lists."""
    stack: List[list] = [[]]
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "(":
            stack.append([])
            index += 1
        elif char == ")":
            if len(stack) == 1:
                raise SexprError(f"unexpected ')' at offset {index}")
            node = stack.pop()
            stack[-1].append(node)
            index += 1
        elif char == '"':
            index += 1
            buffer: List[str] = []
            closed = False
            while index < length:
                current = text[index]
                if current == "\\" and index + 1 < length:
                    buffer.append(text[index + 1])
                    index += 2
                    continue
                if current == '"':
                    closed = True
                    index += 1
                    break
                buffer.append(current)
                index += 1
            if not closed:
                raise SexprError("unterminated quoted string")
            stack[-1].append("".join(buffer))
        elif char.isspace():
            index += 1
        else:
            start = index
            while index < length and not text[index].isspace() and text[index] not in '()"':
                index += 1
            stack[-1].append(text[start:index])
    if len(stack) != 1:
        raise SexprError("unbalanced parentheses: %d node(s) left open" % (len(stack) - 1))
    return stack[0]


def head(node: object) -> str:
    if isinstance(node, list) and node and isinstance(node[0], str):
        return node[0]
    return ""


def walk(node: object, name: str) -> Iterator[list]:
    """Yield every descendant node whose head equals ``name``."""
    if isinstance(node, list):
        if head(node) == name:
            yield node
        for child in node:
            yield from walk(child, name)


def walk_all(node: object) -> Iterator[list]:
    if isinstance(node, list):
        if node:
            yield node
        for child in node[1:]:
            yield from walk_all(child)


def child(node: list, name: str) -> Optional[list]:
    for item in node[1:]:
        if isinstance(item, list) and head(item) == name:
            return item
    return None


def numbers(node: Optional[list]) -> List[float]:
    if not node:
        return []
    out: List[float] = []
    for item in node[1:]:
        if isinstance(item, str):
            try:
                out.append(float(item))
            except ValueError:
                continue
    return out


def first_string(node: Optional[list]) -> Optional[str]:
    if not node:
        return None
    for item in node[1:]:
        if isinstance(item, str):
            return item
    return None


def footprint_reference(fp: list) -> str:
    prop = child(fp, "property")
    for node in walk(fp, "property"):
        values = [v for v in node[1:] if isinstance(v, str)]
        if len(values) >= 2 and values[0] == "Reference":
            return values[1]
    for node in walk(fp, "fp_text"):
        values = [v for v in node[1:] if isinstance(v, str)]
        if len(values) >= 2 and values[0] == "reference":
            return values[1]
    if prop:
        return "?"
    return "?"


def pad_net_name(pad: list) -> Optional[str]:
    net = child(pad, "net")
    if not net:
        return None
    for item in net[1:]:
        if isinstance(item, str):
            try:
                float(item)
            except ValueError:
                return item
    return None


def fmt_point(coords: Sequence[float]) -> str:
    if len(coords) >= 2:
        return f"({coords[0]:g}, {coords[1]:g})"
    return "(unknown)"


def check_vias(root: list, min_annular: float, source: str, result: CheckResult) -> None:
    for via in walk(root, "via"):
        size = numbers(child(via, "size"))
        drill = numbers(child(via, "drill"))
        if not size or not drill:
            continue
        result.vias += 1
        annular = (size[0] - drill[0]) / 2.0
        if annular < min_annular - 1e-9:
            at = numbers(child(via, "at"))
            result.findings.append(
                Finding(
                    code="DFM001",
                    severity="error",
                    where=f"via at {fmt_point(at)}",
                    message=(
                        f"annular ring {annular:.3f} mm is below the {min_annular:.2f} mm "
                        f"minimum (size {size[0]:g} mm, drill {drill[0]:g} mm)"
                    ),
                    source=source,
                )
            )


def check_pads(root: list, min_annular: float, source: str, result: CheckResult) -> None:
    for fp in walk(root, "footprint"):
        ref = footprint_reference(fp)
        for pad in walk(fp, "pad"):
            pad_type = pad[2] if len(pad) > 2 and isinstance(pad[2], str) else ""
            pad_number = pad[1] if len(pad) > 1 and isinstance(pad[1], str) else "?"
            if pad_type == "thru_hole":
                size = numbers(child(pad, "size"))
                drill = numbers(child(pad, "drill"))
                if size and drill:
                    result.through_hole_pads += 1
                    annular = (min(size) - drill[0]) / 2.0
                    if annular < min_annular - 1e-9:
                        at = numbers(child(pad, "at"))
                        result.findings.append(
                            Finding(
                                code="DFM002",
                                severity="error",
                                where=f"{ref} pad {pad_number} at {fmt_point(at)}",
                                message=(
                                    f"through-hole annular ring {annular:.3f} mm is below the "
                                    f"{min_annular:.2f} mm minimum "
                                    f"(size {min(size):g} mm, drill {drill[0]:g} mm)"
                                ),
                                source=source,
                            )
                        )

            net_name = pad_net_name(pad)
            if net_name and UNCONNECTED_PATTERN.match(net_name):
                is_active = ref.upper().startswith(ACTIVE_REF_PREFIXES)
                result.findings.append(
                    Finding(
                        code="DFM011",
                        severity="error" if is_active else "warning",
                        where=f"{ref} pad {pad_number}",
                        message=(
                            f"pad still on net '{net_name}'"
                            + (
                                " - an active part pin left floating"
                                if is_active
                                else " - check whether this pin is intentionally unused"
                            )
                        ),
                        source=source,
                    )
                )


def check_symbols(root: list, source: str, result: CheckResult) -> None:
    for symbol in walk(root, "symbol"):
        if head(symbol) != "symbol":
            continue
        properties: Dict[str, str] = {}
        for node in walk(symbol, "property"):
            values = [v for v in node[1:] if isinstance(v, str)]
            if len(values) >= 2:
                properties[values[0]] = values[1]
        if "Reference" not in properties and "Value" not in properties:
            continue
        result.symbols += 1
        ref = properties.get("Reference", "?")
        value = properties.get("Value", "").strip()
        if not value:
            continue
        upper = value.upper()
        if upper in PLACEHOLDER_VALUES or PLACEHOLDER_PATTERN.match(upper):
            result.findings.append(
                Finding(
                    code="DFM010",
                    severity="error",
                    where=ref,
                    message=f"placeholder value '{value}' left in the schematic",
                    source=source,
                )
            )


def check_file(path: str, min_annular: float = DEFAULT_MIN_ANNULAR_MM) -> CheckResult:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    root = parse_sexp(text)
    result = CheckResult(files=[path])

    kinds = {head(node) for node in root if isinstance(node, list)}
    if "kicad_pcb" in kinds:
        for node in root:
            if head(node) == "kicad_pcb":
                check_vias(node, min_annular, path, result)
                check_pads(node, min_annular, path, result)
    if "kicad_sch" in kinds:
        for node in root:
            if head(node) == "kicad_sch":
                check_symbols(node, path, result)
    if not kinds & {"kicad_pcb", "kicad_sch"}:
        raise SexprError("not a KiCad board or schematic (no kicad_pcb / kicad_sch node)")
    return result


def merge(results: Iterable[CheckResult]) -> CheckResult:
    merged = CheckResult()
    for result in results:
        merged.findings.extend(result.findings)
        merged.files.extend(result.files)
        merged.vias += result.vias
        merged.through_hole_pads += result.through_hole_pads
        merged.symbols += result.symbols
    return merged


def render(result: CheckResult) -> str:
    out: List[str] = []
    out.append(
        f"dfm_check: {len(result.files)} file(s), {result.vias} via(s), "
        f"{result.through_hole_pads} through-hole pad(s), {result.symbols} symbol(s)"
    )
    findings = result.sorted_findings()
    if not findings:
        out.append("")
        out.append("no findings")
    else:
        out.append("")
        for finding in findings:
            out.append(
                f"{finding.severity.upper():<8}{finding.code:<8}{finding.where}: {finding.message}"
            )
    out.append("")
    out.append(
        f"{len(result.errors)} error(s), {len(result.warnings)} warning(s) - "
        + ("ready for fab review" if result.ok else "fix before ordering")
    )
    return "\n".join(out)


def render_json(result: CheckResult) -> str:
    return json.dumps(
        {
            "files": result.files,
            "counts": {
                "vias": result.vias,
                "through_hole_pads": result.through_hole_pads,
                "symbols": result.symbols,
                "errors": len(result.errors),
                "warnings": len(result.warnings),
            },
            "findings": [f.as_dict() for f in result.sorted_findings()],
            "verdict": "pass" if result.ok else "fail",
        },
        indent=2,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dfm_check",
        description="Pre-fab checks for KiCad .kicad_pcb / .kicad_sch files.",
    )
    parser.add_argument("files", nargs="+", help="KiCad board or schematic files")
    parser.add_argument(
        "--min-annular",
        type=float,
        default=DEFAULT_MIN_ANNULAR_MM,
        help=f"minimum annular ring in mm (default {DEFAULT_MIN_ANNULAR_MM})",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="treat warnings as failures too (exit 1)",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    results: List[CheckResult] = []
    for path in args.files:
        try:
            results.append(check_file(path, min_annular=args.min_annular))
        except OSError as exc:
            print(f"dfm_check: cannot read {path}: {exc}", file=sys.stderr)
            return 2
        except SexprError as exc:
            print(f"dfm_check: {path}: {exc}", file=sys.stderr)
            return 2

    merged = merge(results)
    print(render_json(merged) if args.json else render(merged))
    if merged.ok and not (args.strict and merged.warnings):
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
