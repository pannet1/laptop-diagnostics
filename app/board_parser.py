"""Boardview parser for .brd, .brd2, .asc, .bdv, and .bvr files.

Extracts nets, components (parts), pins, board sides, and automatically
classifies power rails and key diagnostic components (ICs, coils, fuses, FETs, connectors).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any


POWER_NET_PATTERNS = [
    re.compile(r"^\+"),
    re.compile(r"^PP[0-9A-Z_]+", re.IGNORECASE),
    re.compile(r"^V(CC|DD|CORE|BAT|IN|BUS|SYS|GFX|SA|IO|TT|REF|REG|BL\d*)", re.IGNORECASE),
    re.compile(r"^(DCIN|ACIN|DCBATOUT|AD\+|SDC_IN|B\+|ALW|SUS|S0|S3|S5|BKLT|LED|EDP|LCD)", re.IGNORECASE),
    re.compile(r"(PWR|RAIL|VBUS|3V3|3D3V|5V|1V8|1D8V|1V2|1D2V|1D35V|1V05|1D05V|0D85V|2V5|19V|20V|BKLT|BL_|LED_)", re.IGNORECASE),
]

CONTROL_NET_PATTERNS = [
    re.compile(r"(EN|ON|PGOOD|POK|PWRGD|SLP_S[345]|RESET|RST|ACOK|LID|CTRL|EC_|SMC_|PM_|VR_)", re.IGNORECASE),
]


def _base_net(name: str) -> str:
    return re.sub(r"-\d+$", "", name.strip())


def _is_power_net(name: str) -> bool:
    if not name:
        return False
    base = _base_net(name)
    upper = base.upper()
    if upper in {"GND", "AGND", "DGND", "PGND", "NC", "UNCONNECTED"}:
        return False
    # Exclude enable / powergood / reset / ctrl logic signals from power-rail classification
    if re.search(r"(_EN\d*|_ON\d*|PGOOD|PWRGD|POK|RST#|_DET|_HPD|_PWM|_CTRL|_DRV)$", upper) or re.match(
        r"^(DCIN_EN|DCIN_DRV|EN_|BKLT_EN|BL_EN|SLP_)", upper
    ):
        return False
    return any(p.search(base) for p in POWER_NET_PATTERNS)


def _is_control_net(name: str) -> bool:
    if not name:
        return False
    base = _base_net(name)
    if base.upper() in {"GND", "AGND", "DGND", "PGND", "NC", "UNCONNECTED"}:
        return False
    return any(p.search(base) for p in CONTROL_NET_PATTERNS)


def _classify_part(name: str) -> str:
    upper = _base_net(name).upper()
    if re.match(r"^(PU|PUB|PUS|UE|UV|UC|U)\d+", upper):
        return "ic"
    if re.match(r"^(PLB|PL|L|FB|FL)\d+", upper):
        return "inductor"
    if re.match(r"^(PF|FV|F)\d+", upper):
        return "fuse"
    if re.match(r"^(PJP|PJ|JP)[A-Z]*\d+", upper):
        return "jumper"
    if re.match(r"^(PQB|PQ|QV|Q|MOS)\d+", upper):
        return "mosfet"
    if re.match(r"^(PDB|PD|DV|D)\d+", upper):
        return "diode"
    if re.match(r"^(PRS|PRB|PR|RV|R)\d+", upper):
        return "resistor"
    if re.match(r"^(PCB|PCZ|PC|CD|CV|C)\d+", upper):
        return "capacitor"
    if re.match(r"^(JEDP|JDC|JIO|JDP|JSSD|JDIM|CN|CON|LCD|EDP|J)[A-Z0-9]*$", upper):
        return "connector"
    return "other"


@dataclass
class ParsedBoard:
    filename: str
    format_name: str
    parts: dict[str, dict[str, Any]] = field(default_factory=dict)
    nets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    outline: list[list[float]] = field(default_factory=list)
    bounds: list[float] = field(default_factory=lambda: [0.0, 0.0, 1000.0, 1000.0])
    power_rails: list[dict[str, Any]] = field(default_factory=list)
    control_signals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "format": self.format_name,
            "parts_count": len(self.parts),
            "nets_count": len(self.nets),
            "power_rails_count": len(self.power_rails),
            "power_rails": self.power_rails[:120],
            "control_signals": self.control_signals[:120],
            "warnings": self.warnings,
        }

    def to_geometry(self) -> dict[str, Any]:
        """Compact physical geometry payload for rendering real boardview SVG."""
        compact_parts = []
        for p in self.parts.values():
            x1 = float(p.get("x1", p.get("x", 0)))
            y1 = float(p.get("y1", p.get("y", 0)))
            x2 = float(p.get("x2", p.get("x", 0)))
            y2 = float(p.get("y2", p.get("y", 0)))
            compact_parts.append(
                {
                    "n": p["name"],
                    "k": p["kind"],
                    "s": p["side"],
                    "x1": round(min(x1, x2), 1),
                    "y1": round(min(y1, y2), 1),
                    "x2": round(max(x1, x2), 1),
                    "y2": round(max(y1, y2), 1),
                    "cx": round(float(p.get("x", (x1 + x2) / 2)), 1),
                    "cy": round(float(p.get("y", (y1 + y2) / 2)), 1),
                }
            )
        return {
            "bounds": self.bounds,
            "outline": self.outline,
            "parts": compact_parts,
        }


def _decode_encoded_brd(raw: bytes) -> str:
    """Decode obfuscated .brd format (magic header 0x23 0xE2 0x63 0x28)."""
    if len(raw) >= 4 and raw[:4] == b"\x23\xe2\x63\x28":
        out = bytearray(len(raw))
        for i, c in enumerate(raw):
            if c not in (10, 13, 0):
                c = (~(((c >> 6) & 3) | (c << 2))) & 0xFF
            out[i] = c
        return out.decode("latin-1", errors="replace")
    return raw.decode("latin-1", errors="replace")


def _parse_brd2_text(text: str, filename: str) -> ParsedBoard:
    """Parse BRD2 format (BRDOUT / NETS / PARTS / PINS / NAILS)."""
    board = ParsedBoard(filename=filename, format_name="BRD2")
    lines = [ln.strip() for ln in text.splitlines()]

    section = None
    net_map: dict[int, str] = {}
    parts_list: list[dict[str, Any]] = []
    pins_raw: list[tuple[int, int, int, int]] = []

    for ln in lines:
        if not ln:
            continue
        upper = ln.upper()
        if upper.startswith("BRDOUT:"):
            section = "BRDOUT"
            continue
        if upper.startswith("NETS:"):
            section = "NETS"
            continue
        if upper.startswith("PARTS:"):
            section = "PARTS"
            continue
        if upper.startswith("PINS:"):
            section = "PINS"
            continue
        if upper.startswith("NAILS:"):
            section = "NAILS"
            continue

        toks = ln.split()
        if section == "BRDOUT" and len(toks) == 2:
            try:
                board.outline.append([float(toks[0]), float(toks[1])])
            except ValueError:
                continue
        elif section == "NETS" and len(toks) >= 2:
            try:
                nid = int(toks[0])
                net_map[nid] = toks[1]
            except ValueError:
                continue
        elif section == "PARTS" and len(toks) >= 7:
            try:
                name = toks[0]
                x1, y1, x2, y2 = int(toks[1]), int(toks[2]), int(toks[3]), int(toks[4])
                end_of_pins = int(toks[5])
                side_num = int(toks[6])
                side = "Top" if side_num == 1 else "Bottom" if side_num == 2 else "Both"
                parts_list.append(
                    {
                        "name": name,
                        "kind": _classify_part(name),
                        "side": side,
                        "x1": min(x1, x2),
                        "y1": min(y1, y2),
                        "x2": max(x1, x2),
                        "y2": max(y1, y2),
                        "x": (x1 + x2) // 2,
                        "y": (y1 + y2) // 2,
                        "start_pin": end_of_pins,
                        "pins": [],
                    }
                )
            except ValueError:
                continue
        elif section == "PINS" and len(toks) >= 4:
            try:
                px, py, net_id, side_num = int(toks[0]), int(toks[1]), int(toks[2]), int(toks[3])
                pins_raw.append((px, py, net_id, side_num))
            except ValueError:
                continue

    # Map pins to parts using start_pin boundaries
    total_pins = len(pins_raw)
    for idx, part in enumerate(parts_list):
        start_idx = part["start_pin"]
        end_idx = parts_list[idx + 1]["start_pin"] if idx + 1 < len(parts_list) else total_pins
        if start_idx > total_pins:
            continue
        end_idx = min(end_idx, total_pins)
        for p_offset, pin_idx in enumerate(range(start_idx, end_idx), start=1):
            px, py, net_id, side_num = pins_raw[pin_idx]
            net_name = net_map.get(net_id, f"NET_{net_id}")
            pin_info = {
                "pin": str(p_offset),
                "net": net_name,
                "x": px,
                "y": py,
                "side": "Top" if side_num == 1 else "Bottom" if side_num == 2 else part["side"],
            }
            part["pins"].append(pin_info)
            board.nets.setdefault(net_name, []).append(
                {
                    "part": part["name"],
                    "kind": part["kind"],
                    "pin": str(p_offset),
                    "side": pin_info["side"],
                    "x": px,
                    "y": py,
                }
            )
        part.pop("start_pin", None)
        if part["pins"]:
            xs = [p["x"] for p in part["pins"]] + [part["x1"], part["x2"]]
            ys = [p["y"] for p in part["pins"]] + [part["y1"], part["y2"]]
            part["x1"], part["x2"] = min(xs), max(xs)
            part["y1"], part["y2"] = min(ys), max(ys)
        board.parts[part["name"]] = part

    _finalize_board_geometry(board)
    _build_rail_index(board)
    return board


def _parse_brd1_text(text: str, filename: str) -> ParsedBoard:
    """Parse classic BRD format (str_length / var_data / Format / Parts / Pins / Nails)."""
    board = ParsedBoard(filename=filename, format_name="BRD")
    lines = [ln.strip() for ln in text.splitlines()]
    block = None
    parts_list: list[dict[str, Any]] = []
    pins_raw: list[tuple[int, int, int, int, str]] = []
    nails_to_net: dict[int, str] = {}

    for ln in lines:
        if not ln:
            continue
        low = ln.lower()
        if low in {"str_length:", "var_data:", "format:", "parts:", "pins1:", "pins:", "pins2:", "nails:"}:
            block = low.rstrip(":")
            continue

        toks = ln.split()
        if block in {"parts", "pins1"} and len(toks) >= 3:
            try:
                name = toks[0]
                side_raw = int(toks[1])
                end_pin = int(toks[2])
                side = "Bottom" if (side_raw == 2 or side_raw >= 8) else "Top"
                parts_list.append(
                    {
                        "name": name,
                        "kind": _classify_part(name),
                        "side": side,
                        "x": 0,
                        "y": 0,
                        "end_pin": end_pin,
                        "pins": [],
                    }
                )
            except ValueError:
                continue
        elif block in {"pins", "pins2"} and len(toks) >= 4:
            try:
                px, py, probe, part_idx = int(toks[0]), int(toks[1]), int(toks[2]), int(toks[3])
                net_name = toks[4] if len(toks) >= 5 else ""
                pins_raw.append((px, py, probe, part_idx, net_name))
            except ValueError:
                continue
        elif block == "nails" and len(toks) >= 5:
            try:
                probe = int(toks[0])
                nails_to_net[probe] = toks[4]
            except ValueError:
                continue

    for part in parts_list:
        part.pop("end_pin", None)
        board.parts[part["name"]] = part

    pin_counters: dict[int, int] = {}
    for px, py, probe, part_idx, net_name in pins_raw:
        if not net_name and probe in nails_to_net:
            net_name = nails_to_net[probe]
        if not net_name:
            net_name = f"PROBE_{probe}"
        p_idx = part_idx - 1
        if 0 <= p_idx < len(parts_list):
            part = parts_list[p_idx]
            pin_counters[p_idx] = pin_counters.get(p_idx, 0) + 1
            pin_num = str(pin_counters[p_idx])
            pin_info = {
                "pin": pin_num,
                "net": net_name,
                "x": px,
                "y": py,
                "side": part["side"],
            }
            part["pins"].append(pin_info)
            if part["x"] == 0 and part["y"] == 0:
                part["x"], part["y"] = px, py
            board.nets.setdefault(net_name, []).append(
                {
                    "part": part["name"],
                    "kind": part["kind"],
                    "pin": pin_num,
                    "side": part["side"],
                    "x": px,
                    "y": py,
                }
            )

    for part in parts_list:
        if part["pins"]:
            xs = [p["x"] for p in part["pins"]]
            ys = [p["y"] for p in part["pins"]]
            part["x1"], part["x2"] = min(xs), max(xs)
            part["y1"], part["y2"] = min(ys), max(ys)
            part["x"] = (part["x1"] + part["x2"]) / 2
            part["y"] = (part["y1"] + part["y2"]) / 2

    _finalize_board_geometry(board)
    _build_rail_index(board)
    return board


def _finalize_board_geometry(board: ParsedBoard) -> None:
    """Compute overall board bounds and fallback outline if none was explicitly provided."""
    xs: list[float] = [pt[0] for pt in board.outline]
    ys: list[float] = [pt[1] for pt in board.outline]
    for p in board.parts.values():
        for k in ("x1", "x2", "x"):
            if k in p and p[k] is not None:
                xs.append(float(p[k]))
        for k in ("y1", "y2", "y"):
            if k in p and p[k] is not None:
                ys.append(float(p[k]))
        for pin in p.get("pins", []):
            xs.append(float(pin["x"]))
            ys.append(float(pin["y"]))

    if xs and ys:
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        board.bounds = [min_x, min_y, max_x, max_y]
        if len(board.outline) < 3:
            pad_x = max(10.0, (max_x - min_x) * 0.02)
            pad_y = max(10.0, (max_y - min_y) * 0.02)
            board.outline = [
                [min_x - pad_x, min_y - pad_y],
                [max_x + pad_x, min_y - pad_y],
                [max_x + pad_x, max_y + pad_y],
                [min_x - pad_x, max_y + pad_y],
                [min_x - pad_x, min_y - pad_y],
            ]


def _parse_gencad_text(text: str, filename: str) -> ParsedBoard:
    """Parse GenCAD 1.4 (.cad) files ($SHAPES / $COMPONENTS / $SIGNALS) with physical footprints."""
    board = ParsedBoard(filename=filename, format_name="GenCAD")
    section = None
    shapes: dict[str, list[tuple[str, float, float]]] = {}
    current_shape: str | None = None
    current_part: dict[str, Any] | None = None
    part_meta: dict[str, tuple[str, float, bool, bool]] = {}
    current_signal: str | None = None

    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        upper = ln.upper()
        if upper.startswith("$"):
            if upper.startswith("$END"):
                section = None
                current_shape = None
                current_part = None
                current_signal = None
            else:
                section = upper[1:]
            continue

        if section == "SHAPES":
            if upper.startswith("SHAPE "):
                current_shape = ln.split(None, 1)[1].strip()
                shapes.setdefault(current_shape, [])
            elif current_shape and upper.startswith("PIN "):
                toks = ln.split()
                if len(toks) >= 5:
                    try:
                        pin_name = toks[1]
                        dx, dy = float(toks[3]), float(toks[4])
                        shapes[current_shape].append((pin_name, dx, dy))
                    except ValueError:
                        continue

        elif section == "COMPONENTS":
            if upper.startswith("COMPONENT "):
                name = ln.split(None, 1)[1].strip()
                current_part = board.parts.setdefault(
                    name,
                    {
                        "name": name,
                        "kind": _classify_part(name),
                        "side": "Top",
                        "x": 0.0,
                        "y": 0.0,
                        "x1": 0.0,
                        "y1": 0.0,
                        "x2": 0.0,
                        "y2": 0.0,
                        "pins": [],
                    },
                )
            elif current_part is not None:
                if upper.startswith("PLACE "):
                    toks = ln.split()
                    if len(toks) >= 3:
                        try:
                            px, py = float(toks[1]), float(toks[2])
                            current_part["x"] = px
                            current_part["y"] = py
                            current_part["x1"] = px
                            current_part["y1"] = py
                            current_part["x2"] = px
                            current_part["y2"] = py
                        except ValueError:
                            pass
                elif upper.startswith("LAYER "):
                    layer = ln.split(None, 1)[1].strip().upper()
                    current_part["side"] = "Bottom" if "BOT" in layer else "Top"
                elif upper.startswith("ROTATION "):
                    try:
                        rot = float(ln.split(None, 1)[1].strip())
                        prev = part_meta.get(current_part["name"], ("", 0.0, False, False))
                        part_meta[current_part["name"]] = (prev[0], rot, prev[2], prev[3])
                    except ValueError:
                        pass
                elif upper.startswith("SHAPE "):
                    toks = ln.split()
                    if len(toks) >= 2:
                        s_name = toks[1]
                        mx = "MIRRORX" in upper
                        my = "MIRRORY" in upper
                        prev = part_meta.get(current_part["name"], ("", 0.0, False, False))
                        part_meta[current_part["name"]] = (s_name, prev[1], mx, my)

        elif section == "SIGNALS":
            if upper.startswith("SIGNAL "):
                current_signal = ln.split(None, 1)[1].strip().lstrip("/")
            elif current_signal and upper.startswith("NODE "):
                toks = ln.split()
                if len(toks) >= 3:
                    part_name, pin_name = toks[1], toks[2]
                    part = board.parts.setdefault(
                        part_name,
                        {
                            "name": part_name,
                            "kind": _classify_part(part_name),
                            "side": "Top",
                            "x": 0.0,
                            "y": 0.0,
                            "x1": 0.0,
                            "y1": 0.0,
                            "x2": 0.0,
                            "y2": 0.0,
                            "pins": [],
                        },
                    )
                    pin_info = {
                        "pin": pin_name,
                        "net": current_signal,
                        "x": part["x"],
                        "y": part["y"],
                        "side": part["side"],
                    }
                    part["pins"].append(pin_info)
                    board.nets.setdefault(current_signal, []).append(
                        {
                            "part": part_name,
                            "kind": part["kind"],
                            "pin": pin_name,
                            "side": part["side"],
                            "x": part["x"],
                            "y": part["y"],
                        }
                    )

    # Project rotated GenCAD shape pins to exact board coordinates & component bounding boxes
    for pname, part in board.parts.items():
        s_name, rot_deg, mx, my = part_meta.get(pname, ("", 0.0, False, False))
        shape_pins = shapes.get(s_name)
        if not shape_pins:
            continue
        rad = math.radians(rot_deg)
        sx = -1.0 if mx else 1.0
        sy = -1.0 if my else 1.0
        if sx * sy < 0:
            rad = math.pi - rad
        cos_a, sin_a = math.cos(rad), math.sin(rad)

        pin_abs: dict[str, tuple[float, float]] = {}
        pxs: list[float] = []
        pys: list[float] = []
        for sp_name, dx, dy in shape_pins:
            ax = part["x"] + sx * (dx * cos_a - dy * sin_a)
            ay = part["y"] + sy * (dx * sin_a + dy * cos_a)
            pin_abs[sp_name] = (ax, ay)
            pxs.append(ax)
            pys.append(ay)

        if pxs and pys:
            part["x1"], part["x2"] = min(pxs), max(pxs)
            part["y1"], part["y2"] = min(pys), max(pys)
            part["x"] = (part["x1"] + part["x2"]) / 2.0
            part["y"] = (part["y1"] + part["y2"]) / 2.0

        for p_info in part["pins"]:
            if p_info["pin"] in pin_abs:
                p_info["x"], p_info["y"] = pin_abs[p_info["pin"]]

    # Sync updated pin coordinates into board.nets
    for net_pins in board.nets.values():
        for np_item in net_pins:
            p_obj = board.parts.get(np_item["part"])
            if not p_obj:
                continue
            for p_info in p_obj["pins"]:
                if p_info["pin"] == np_item["pin"]:
                    np_item["x"], np_item["y"] = p_info["x"], p_info["y"]
                    break

    _finalize_board_geometry(board)
    _build_rail_index(board)
    return board


def _parse_asc_bdv_text(text: str, filename: str) -> ParsedBoard:
    """Best-effort parser for .asc / .bdv / .bvr text-based boardview formats."""
    board = ParsedBoard(filename=filename, format_name="ASC/BDV")
    lines = [ln.strip() for ln in text.splitlines()]
    current_part: str | None = None
    section = None

    for ln in lines:
        if not ln:
            continue
        if ln.startswith("<<") and ln.endswith(">>"):
            section = ln.strip("<>").lower()
            continue

        # BVR / BDV style PART_NAME
        if ln.startswith("PART_NAME ") or ln.startswith("PART "):
            toks = ln.split()
            if len(toks) >= 2:
                current_part = toks[1]
                board.parts.setdefault(
                    current_part,
                    {
                        "name": current_part,
                        "kind": _classify_part(current_part),
                        "side": "Top",
                        "x": 0,
                        "y": 0,
                        "pins": [],
                    },
                )
            continue

        # ASC pins: Part Pin X Y Layer Net
        if section == "pins" or (current_part and ln.startswith("PIN_")):
            toks = ln.split()
            if current_part and ln.startswith("PIN_"):
                pin_num = toks[1] if len(toks) > 1 else "?"
                net_name = toks[-1] if len(toks) > 2 else "NC"
                part = board.parts[current_part]
                part["pins"].append({"pin": pin_num, "net": net_name, "x": 0, "y": 0, "side": part["side"]})
                board.nets.setdefault(net_name, []).append(
                    {"part": current_part, "kind": part["kind"], "pin": pin_num, "side": part["side"], "x": 0, "y": 0}
                )
            elif len(toks) >= 6:
                part_name, pin_num = toks[0], toks[1]
                net_name = toks[5]
                part = board.parts.setdefault(
                    part_name,
                    {
                        "name": part_name,
                        "kind": _classify_part(part_name),
                        "side": "Top" if toks[4] in {"1", "T", "TOP"} else "Bottom",
                        "x": 0,
                        "y": 0,
                        "pins": [],
                    },
                )
                part["pins"].append({"pin": pin_num, "net": net_name, "x": 0, "y": 0, "side": part["side"]})
                board.nets.setdefault(net_name, []).append(
                    {"part": part_name, "kind": part["kind"], "pin": pin_num, "side": part["side"], "x": 0, "y": 0}
                )

    if not board.parts and not board.nets:
        board.warnings.append(
            "Boardview format parsed minimally on backend; full geometry renders inside PCBView WASM."
        )

    _finalize_board_geometry(board)
    _build_rail_index(board)
    return board


def _build_rail_index(board: ParsedBoard) -> None:
    """Populate sorted power_rails and control_signals from parsed nets."""
    rails: list[dict[str, Any]] = []
    controls: list[str] = []

    for net_name, pins in board.nets.items():
        if _is_power_net(net_name):
            ics = sorted({p["part"] for p in pins if p["kind"] == "ic"})
            inductors = sorted({p["part"] for p in pins if p["kind"] == "inductor"})
            fuses = sorted({p["part"] for p in pins if p["kind"] == "fuse"})
            jumpers = sorted({p["part"] for p in pins if p["kind"] == "jumper"})
            mosfets = sorted({p["part"] for p in pins if p["kind"] == "mosfet"})
            resistors = sorted({p["part"] for p in pins if p["kind"] == "resistor"})
            capacitors = sorted({p["part"] for p in pins if p["kind"] == "capacitor"})
            diodes = sorted({p["part"] for p in pins if p["kind"] == "diode"})
            connectors = sorted({p["part"] for p in pins if p["kind"] == "connector"})
            route_hops = _build_net_route(pins)
            rails.append(
                {
                    "net": net_name,
                    "pin_count": len(pins),
                    "ics": ics[:8],
                    "inductors": inductors[:6],
                    "fuses": fuses[:6],
                    "jumpers": jumpers[:6],
                    "mosfets": mosfets[:8],
                    "resistors": resistors[:8],
                    "capacitors": capacitors[:12],
                    "capacitors_total": len(capacitors),
                    "diodes": diodes[:4],
                    "connectors": connectors[:6],
                    "route_hops": route_hops,
                    "sample_pins": pins[:16],
                }
            )
        elif _is_control_net(net_name):
            controls.append(net_name)

    rails.sort(key=lambda r: (-(len(r["inductors"]) + len(r["ics"]) + len(r["fuses"]) + len(r["jumpers"])), -r["pin_count"], r["net"]))
    board.power_rails = rails
    board.control_signals = sorted(set(controls))


def _build_net_route(pins: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order components on a power rail along physical bench trace path (Pins -> Fuse/Coil -> FET -> PSR -> Caps -> IC)."""
    role_order = {
        "connector": 1,
        "jumper": 2,
        "fuse": 3,
        "diode": 4,
        "inductor": 5,
        "mosfet": 6,
        "resistor": 7,
        "capacitor": 8,
        "ic": 9,
        "other": 10,
    }
    seen_parts: dict[str, dict[str, Any]] = {}
    for p in pins:
        pname = p["part"]
        if pname not in seen_parts:
            seen_parts[pname] = {
                "part": pname,
                "pin": p["pin"],
                "side": p["side"],
                "kind": p["kind"],
                "x": p.get("x", 0),
                "y": p.get("y", 0),
            }

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in seen_parts.values():
        grouped.setdefault(item["kind"], []).append(item)

    route: list[dict[str, Any]] = []
    for kind in sorted(grouped, key=lambda k: role_order.get(k, 99)):
        items = sorted(grouped[kind], key=lambda it: it["part"])
        # Prioritize PRS* (Power Sense Resistors) ahead of plain PR*
        if kind == "resistor":
            items.sort(key=lambda it: (0 if it["part"].upper().startswith("PRS") else 1, it["part"]))
        limit = 5 if kind == "capacitor" else 4
        route.extend(items[:limit])
    return route


def parse_boardview_bytes(raw: bytes, filename: str) -> ParsedBoard:
    """Parse boardview file bytes into a structured ParsedBoard."""
    text = _decode_encoded_brd(raw)
    head = text[:1024].upper()

    if "$HEADER" in head or "GENCAD" in head or ("$COMPONENTS" in text[:500000].upper()):
        return _parse_gencad_text(text, filename)
    if "BRDOUT:" in head or ("NETS:" in head and "PARTS:" in head):
        return _parse_brd2_text(text, filename)
    if "STR_LENGTH:" in head or "VAR_DATA:" in head:
        return _parse_brd1_text(text, filename)
    return _parse_asc_bdv_text(text, filename)
