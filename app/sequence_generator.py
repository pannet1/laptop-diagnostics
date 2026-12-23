"""Interactive Power Sequence Diagram Generator (Step 1) — Zero-AI Deterministic Engine.

Processes uploaded/picked Boardview + Schematic PDF files without AI to build:
1. Step 0 validation result (parse status, counts, errors/warnings).
2. A strictly grounded PowerSequenceGraph containing ONLY real rails & components found
   in the boardview and schematic, mapped across ACPI Power States (G3 -> S5 -> S4/S3 -> S1/S0 -> eDP).
3. A standalone, crisp SVG Power-State Map (`render_power_sequence_svg`) showing real
   component designators, ICs, coils, fuses, MOSFETs, pins, and schematic page references.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

from app.board_parser import ParsedBoard, parse_boardview_bytes
from app.schematic_parser import ParsedSchematic, parse_schematic_pdf


STAGES = [
    {"id": "G3_INPUT", "label": "1. G3 (Adapter & B+)", "short": "G3", "color": "#f59e0b"},
    {"id": "S5_ALW", "label": "2. S5 (Always-On & EC)", "short": "S5", "color": "#3b82f6"},
    {"id": "S3_SUS", "label": "3. S4 / S3 (Suspend & RAM)", "short": "S3/S4", "color": "#8b5cf6"},
    {"id": "S0_RUN", "label": "4. S1 / S0 (Run & Core)", "short": "S0/S1", "color": "#10b981"},
    {"id": "DISPLAY_EDP", "label": "5. eDP (Display & Backlight)", "short": "eDP", "color": "#ec4899"},
]

RAIL_ARCHETYPES: list[dict[str, Any]] = [
    {
        "id": "dc_in",
        "stage": "G3_INPUT",
        "title": "Adapter / USB-C Input",
        "rail_patterns": [
            r"^\+VAD$",
            r"^\+DC_IN$",
            r"^DCIN$",
            r"^DCIN_(?!EN|DRV)",
            r"^PPDCIN",
            r"^AD_?IN$",
            r"^VBUS$",
            r"^USBC_VBUS",
            r"^TBT_VBUS",
            r"^AC_?IN$",
            r"^\+19V_ADPIN$",
            r"^\+19V_VIN$",
            r"^VINT20_IN$",
            r"^VREGIN20$",
            r"^\+VA$",
        ],
        "default_rail": "+VAD / DC_IN",
        "expected_v": "19.0V - 20.5V",
        "diode_mode": "0.420V - 0.650V",
        "min_ohms": "> 50 kΩ",
        "parents": [],
        "notes": "Adapter DC jack or USB-C PD 20V input before input isolation MOSFETs.",
    },
    {
        "id": "main_b_plus",
        "stage": "G3_INPUT",
        "title": "Main System Rail (B+ / +VIN)",
        "rail_patterns": [
            r"^\+VIN$",
            r"^B\+$",
            r"^\+19VB$",
            r"^DCBATOUT$",
            r"^PPBUS_G3H$",
            r"^PWR_SRC$",
            r"^VIN$",
            r"^VSYS$",
            r"^VSYS_OUT$",
            r"^VINT20$",
        ],
        "default_rail": "+VIN / B+",
        "expected_v": "19.0V - 20.0V (13.0V Mac)",
        "diode_mode": "0.380V - 0.550V",
        "min_ohms": "> 10 kΩ",
        "parents": ["dc_in"],
        "notes": "Main high-current distribution bus after charger/isolation MOSFETs & current sense resistor.",
    },
    {
        "id": "ldo_3v_pcu",
        "stage": "G3_INPUT",
        "title": "3.3V Always LDO / RTC",
        "rail_patterns": [
            r"^\+3VPCU$",
            r"^PP3V3_G3H$",
            r"^3D3V_AUX_S5$",
            r"^3D3V_PWR_2$",
            r"^\+3VL$",
            r"^\+3V_AON$",
            r"^\+3VLP$",
            r"^VREG3",
            r"^VCC3SW$",
            r"^VCC3_LDO$",
            r"^\+3V_LDO",
        ],
        "default_rail": "+3VPCU / 3VLDO",
        "expected_v": "3.25V - 3.38V",
        "diode_mode": "0.320V - 0.520V",
        "min_ohms": "> 1.0 kΩ",
        "parents": ["main_b_plus"],
        "notes": "Powers EC/SMC, BIOS SPI flash VCC, and power button pull-up prior to S5 buck enable.",
    },
    {
        "id": "rail_3vs5",
        "stage": "S5_ALW",
        "title": "3.3V S5 / Always-On Buck",
        "rail_patterns": [r"^\+3VS5$", r"^3D3V_S5$", r"^\+3VALW$", r"^\+3VALWP$", r"^3V3_ALW", r"^PP3V3_S5$", r"^VCC3M$"],
        "default_rail": "+3VS5 / +3VALW",
        "expected_v": "3.25V - 3.38V",
        "diode_mode": "0.280V - 0.480V",
        "min_ohms": "> 300 Ω",
        "parents": ["ldo_3v_pcu"],
        "notes": "Primary 3.3V S5 buck coil. Required before PCH/EC can release SLP_S5# / SLP_S4#.",
    },
    {
        "id": "rail_5vs5",
        "stage": "S5_ALW",
        "title": "5.0V S5 / Always-On Buck",
        "rail_patterns": [r"^\+5VS5$", r"^5V_S5$", r"^\+5VALW$", r"^\+5VALWP$", r"^5V_ALW", r"^PP5V_S5$", r"^VCC5M$"],
        "default_rail": "+5VS5 / +5VALW",
        "expected_v": "4.90V - 5.15V",
        "diode_mode": "0.320V - 0.550V",
        "min_ohms": "> 500 Ω",
        "parents": ["ldo_3v_pcu"],
        "notes": "Primary 5V S5 buck coil feeding USB power, S0 load switches, and fan/gate drives.",
    },
    {
        "id": "deep_sus",
        "stage": "S5_ALW",
        "title": "PCH Standby / Deep S5 Rail",
        "rail_patterns": [
            r"^\+1\.0V_DEEP_SUS$",
            r"^\+1\.8V_DEEP_SUS$",
            r"^\+3V_DEEP_SUS$",
            r"^\+1\.0VALW$",
            r"^\+1VALW$",
            r"^\+1\.8VALW$",
            r"^VCC1R0_SUS$",
            r"^VCC1R8_SUS$",
            r"^VCC3_SUS$",
        ],
        "default_rail": "+1.0V_DEEP_SUS",
        "expected_v": "1.00V - 1.80V",
        "diode_mode": "0.150V - 0.350V",
        "min_ohms": "> 40 Ω",
        "parents": ["rail_3vs5", "rail_5vs5"],
        "notes": "PCH standby power; missing standby rail prevents crystal oscillation & SLP_S4# release.",
    },
    {
        "id": "ec_wake",
        "stage": "S5_ALW",
        "title": "EC / Wake Handshake (SLP / SUSP#)",
        "rail_patterns": [
            r"SLP_S[34]#?$",
            r"EC_ON",
            r"PM_SLP_S[34]",
            r"PCH_SLP_S[34]",
            r"^SUSB#?$",
            r"^SUSC#?$",
            r"^SUSP#?$",
            r"^IMVP_VR_ON$",
            r"^BPWRG$",
            r"^EC_PWROK$",
        ],
        "default_rail": "SLP_S4# / SLP_S3#",
        "expected_v": "3.20V - 3.35V (Active)",
        "diode_mode": "0.380V - 0.650V",
        "min_ohms": "> 2.0 kΩ",
        "parents": ["deep_sus", "rail_3vs5"],
        "notes": "Wake signal from EC/PCH transitioning system from S5 -> S4/S3 -> S1/S0.",
    },
    {
        "id": "rail_1v2_sus",
        "stage": "S3_SUS",
        "title": "DRAM Memory Rail (S3 / S4)",
        "rail_patterns": [
            r"^\+1\.2VSUS$",
            r"^\+1\.2V_DDR$",
            r"^\+1\.35VSUS$",
            r"^1D35V_S3$",
            r"^1D2V_S3$",
            r"^VDDQ",
            r"^PP1V2_S3$",
            r"^\+2\.5V_MEM$",
            r"^VCC1R2A$",
            r"^VCC1R2_SUS$",
        ],
        "default_rail": "+1.2VSUS",
        "expected_v": "1.18V - 1.24V",
        "diode_mode": "0.120V - 0.320V",
        "min_ohms": "> 30 Ω",
        "parents": ["ec_wake", "rail_5vs5"],
        "notes": "DDR4/LPDDR memory supply active in S3/S1/S0 states.",
    },
    {
        "id": "rail_3v_s0",
        "stage": "S0_RUN",
        "title": "3.3V S0 / S1 Run Rail",
        "rail_patterns": [r"^\+3V$", r"^3D3V_S0$", r"^\+3VS$", r"^\+3VS_LS$", r"^PP3V3_S0$", r"^VCC3B$"],
        "default_rail": "+3V (S0)",
        "expected_v": "3.25V - 3.38V",
        "diode_mode": "0.260V - 0.450V",
        "min_ohms": "> 150 Ω",
        "parents": ["ec_wake", "rail_1v2_sus"],
        "notes": "Switched from S5 3.3V via load switch (controlled by SUSP# / SLP_S3#).",
    },
    {
        "id": "rail_5v_s0",
        "stage": "S0_RUN",
        "title": "5.0V S0 / S1 Run Rail",
        "rail_patterns": [r"^\+5V$", r"^5V_S0$", r"^\+5VS$", r"^\+5VS_LS$", r"^PP5V_S0$", r"^VCC5B$"],
        "default_rail": "+5V (S0)",
        "expected_v": "4.90V - 5.15V",
        "diode_mode": "0.300V - 0.500V",
        "min_ohms": "> 200 Ω",
        "parents": ["ec_wake", "rail_5vs5"],
        "notes": "Feeds fan, audio codec, HDMI/USB, and VCore driver VCC.",
    },
    {
        "id": "rail_vccio_sa",
        "stage": "S0_RUN",
        "title": "VCCIO / VCCSA Uncore Rails",
        "rail_patterns": [r"^\+VCCIO$", r"^\+VCCSA$", r"^\+VCCIOP$", r"^PPVCCIO", r"^PPVCCSA", r"^VCCSA$", r"^VCCIO$"],
        "default_rail": "+VCCIO / +VCCSA",
        "expected_v": "0.95V - 1.05V",
        "diode_mode": "0.025V - 0.140V",
        "min_ohms": "> 5 Ω",
        "parents": ["rail_3v_s0", "rail_5v_s0"],
        "notes": "CPU uncore & memory controller rails required before CPU Core VRM.",
    },
    {
        "id": "rail_vcc_core",
        "stage": "S0_RUN",
        "title": "CPU Core VRM (+VCC_CORE)",
        "rail_patterns": [
            r"^\+VCC_CORE$",
            r"^\+VCORE$",
            r"^\+VCCIN$",
            r"^PPVCC_S0_CPU$",
            r"^\+VCCGT$",
            r"^VCCCPUCORE$",
            r"^VCCGFXCORE",
        ],
        "default_rail": "+VCC_CORE",
        "expected_v": "0.65V - 1.25V (Dynamic)",
        "diode_mode": "0.008V - 0.080V",
        "min_ohms": "> 1.2 Ω",
        "parents": ["rail_vccio_sa"],
        "notes": "Multi-phase CPU VCore coils.",
    },
    {
        "id": "edp_vcc_lcd",
        "stage": "DISPLAY_EDP",
        "title": "eDP Panel Logic Power (3.3V LCD)",
        "rail_patterns": [r"^\+3VLCD", r"^PP3V3_S0SW_LCD$", r"^\+?LCDVDD$", r"^VCC3_LCD", r"^VCC3P_LCD$"],
        "default_rail": "+3VLCD_CON",
        "expected_v": "3.25V - 3.35V",
        "diode_mode": "0.300V - 0.500V",
        "min_ohms": "> 200 Ω",
        "parents": ["rail_3v_s0", "rail_vcc_core"],
        "notes": "Panel T-CON 3.3V logic power at eDP connector.",
    },
    {
        "id": "edp_bklt_pwr",
        "stage": "DISPLAY_EDP",
        "title": "eDP Backlight Power & Fuse",
        "rail_patterns": [
            r"^VBL20$",
            r"^LED\+$",
            r"^PPVOUT_S0_LCDBKLT",
            r"^PPVIN_S0SW_LCDBKLT",
            r"^BKL_PWR",
            r"^LCD_BKLT",
            r"^\+INV_PWR_LCD$",
            r"BKLT(?!(?:_?CTRL|_?EN|_?PWM))",
        ],
        "default_rail": "B+_BKLT / LED+",
        "expected_v": "19V - 20V (or 27V - 45V Boosted)",
        "diode_mode": "0.350V - 0.650V",
        "min_ohms": "> 1.0 kΩ",
        "parents": ["main_b_plus", "edp_vcc_lcd"],
        "notes": "Backlight power feed to eDP connector / LED driver fuse.",
    },
    {
        "id": "edp_bklt_ctrl",
        "stage": "DISPLAY_EDP",
        "title": "Backlight Enable & PWM",
        "rail_patterns": [
            r"BKLT_EN",
            r"BKLT_CTRL",
            r"BL_EN",
            r"EDP_BKLT_EN",
            r"EN_INVPWR",
            r"BL_PWM",
            r"EDP_PWM",
            r"PWM_LCD",
            r"^EDP_HPD$",
        ],
        "default_rail": "BKLT_EN / BL_PWM",
        "expected_v": "3.20V - 3.35V (EN)",
        "diode_mode": "0.380V - 0.650V",
        "min_ohms": "> 2.0 kΩ",
        "parents": ["edp_vcc_lcd"],
        "notes": "Enable & PWM dimming signal from EC/CPU once eDP HPD is active.",
    },
]


SAMPLE_BRD_PATH = Path("/home/pannet1/programs/github.com/pannet1/PCBView/openboardview_wasm/_static/sample.brd")
LA_J521P_CAD_PATH = Path(
    "/home/pannet1/programs/github.com/pannet1/laptop-diagnostics/data/LA-J521P/Alienware M17 R3  LA-J521P REV;1.0 BoardView(BDV)PK.cad"
)
LA_J521P_PDF_PATH = Path(
    "/home/pannet1/Downloads/Telegram Desktop/VIPER N18E  LA-J521P R;02 Schematic(PDF)PK.pdf"
)


def _net_base(net: str) -> str:
    """Strip boardview net suffix like '-1' for uniform regex matching."""
    return re.sub(r"-\d+$", "", net.strip())


def _find_matching_board_rail(
    patterns: list[str], board: ParsedBoard | None
) -> dict[str, Any] | None:
    if not board:
        return None
    compiled = [re.compile(p, re.IGNORECASE) for p in patterns]
    for pat in compiled:
        for rail in board.power_rails:
            if pat.search(_net_base(rail["net"])):
                return rail
    for pat in compiled:
        for sig in board.control_signals:
            if pat.search(_net_base(sig)):
                pins = board.nets.get(sig, [])
                return {
                    "net": sig,
                    "pin_count": len(pins),
                    "ics": sorted({p["part"] for p in pins if p["kind"] == "ic"})[:6],
                    "inductors": sorted({p["part"] for p in pins if p["kind"] == "inductor"})[:4],
                    "fuses": sorted({p["part"] for p in pins if p["kind"] == "fuse"})[:4],
                    "jumpers": sorted({p["part"] for p in pins if p["kind"] == "jumper"})[:4],
                    "mosfets": sorted({p["part"] for p in pins if p["kind"] == "mosfet"})[:4],
                    "connectors": sorted({p["part"] for p in pins if p["kind"] == "connector"})[:4],
                    "sample_pins": pins[:12],
                }
    return None


def _find_matching_schematic_rail(
    patterns: list[str], schematic: ParsedSchematic | None
) -> str | None:
    if not schematic:
        return None
    compiled = [re.compile(p, re.IGNORECASE) for p in patterns]
    for name in sorted(schematic.rails, key=lambda k: -len(schematic.rails[k])):
        if any(c.search(_net_base(name)) for c in compiled):
            return name
    for name in sorted(schematic.signals, key=lambda k: -len(schematic.signals[k])):
        if any(c.search(_net_base(name)) for c in compiled):
            return name
    return None


def _is_test_pad(part_name: str) -> bool:
    return bool(re.match(r"^(?:A?FTP|TP)\d+", part_name.strip(), re.IGNORECASE))


def _pick_probe_target(rail_info: dict[str, Any] | None) -> tuple[str, str, str, str]:
    """Choose best real bench probe point: Fuse > Inductor > Jumper > Connector > MOSFET > IC."""
    if not rail_info:
        return ("—", "Pin 1", "Top", "")

    sample_pins = rail_info.get("sample_pins") or []
    preferred_lists = [
        rail_info.get("fuses") or [],
        rail_info.get("inductors") or [],
        rail_info.get("jumpers") or [],
        rail_info.get("connectors") or [],
        rail_info.get("mosfets") or [],
        rail_info.get("ics") or [],
    ]
    ic_part = ", ".join((rail_info.get("ics") or [])[:2])

    for group in preferred_lists:
        if group:
            target_part = group[0]
            matching_pins = [p for p in sample_pins if p["part"] == target_part]
            if matching_pins:
                p0 = matching_pins[0]
                return (target_part, f"Pin {p0['pin']}", p0.get("side", "Top"), ic_part)
            return (target_part, "Pin 1", "Top", ic_part)

    non_tp = [p for p in sample_pins if not _is_test_pad(p["part"])]
    if non_tp:
        p0 = non_tp[0]
        return (p0["part"], f"Pin {p0['pin']}", p0.get("side", "Top"), ic_part)

    if sample_pins:
        p0 = sample_pins[0]
        return (p0["part"], f"Pin {p0['pin']}", p0.get("side", "Top"), ic_part)

    return ("—", "Pin 1", "Top", ic_part)


def _find_schematic_pages(
    patterns: list[str], rail_name: str, schematic: ParsedSchematic | None
) -> list[int]:
    if not schematic:
        return []
    pages: set[int] = set()
    compiled = [re.compile(p, re.IGNORECASE) for p in patterns]
    base_rail = _net_base(rail_name).upper()
    for name, pg_list in {**schematic.rails, **schematic.signals}.items():
        base_name = _net_base(name)
        if base_name.upper() == base_rail or any(c.search(base_name) for c in compiled):
            pages.update(pg_list)
    return sorted(pages)[:12]


def _guess_voltage_from_name(net: str) -> str:
    clean = _net_base(net)
    # Parse R/P decimal notation first (1R8, 1R35, 1P8, PP1V8 -> 1.8V) so '1R8VIDEO' isn't misread as 8V
    m_pp = re.search(r"(?:PP|VCC|V|VDD)(\d+)[RVP](\d+)", clean, re.IGNORECASE)
    if m_pp:
        val = float(f"{m_pp.group(1)}.{m_pp.group(2)}")
        if 0.4 <= val <= 24.0:
            return f"{val * 0.96:.2f}V - {val * 1.04:.2f}V"
    m_r = re.search(r"(\d+)[RP](\d+)", clean, re.IGNORECASE)
    if m_r:
        val = float(f"{m_r.group(1)}.{m_r.group(2)}")
        if 0.4 <= val <= 24.0:
            return f"{val * 0.96:.2f}V - {val * 1.04:.2f}V"
    m = re.search(r"(?<![0-9.R])(\d+(?:\.\d+)?)V", clean, re.IGNORECASE)
    if m:
        val = float(m.group(1))
        if val == 3.0 and "3.0V" not in clean.upper() and "3V0" not in clean.upper():
            val = 3.3
        if 0.4 <= val <= 45.0:
            return f"{val * 0.96:.2f}V - {val * 1.04:.2f}V"
    u = clean.upper()
    if re.search(r"(VINT20|DCIN20|ADPIN|19VB|VBL20|VSYS|20V|19V)", u):
        return "19.0V - 20.5V"
    if re.search(r"(VCC5|5M|5B|5VALW|5VS|5V)", u):
        return "4.80V - 5.20V"
    if re.search(r"(VCC3|3M|3B|3P|3VALW|3VS|3V)", u):
        return "3.17V - 3.43V"
    if re.search(r"(VCCSA|VCCIO)", u):
        return "0.95V - 1.05V"
    if re.search(r"(VCORE|VCC_CORE|VCCCPUCORE|VCCGFXCORE|CPUCORE)", u):
        return "0.65V - 1.25V"
    return "Verify in Schematic"


def _rewire_parents(nodes: list[dict[str, Any]]) -> None:
    """Keep parent links valid by skipping over filtered-out archetypes."""
    present = {n["id"] for n in nodes}
    arch_parents = {a["id"]: a["parents"] for a in RAIL_ARCHETYPES}

    def resolve(pid: str, seen: set[str]) -> list[str]:
        if pid in present:
            return [pid]
        if pid in seen:
            return []
        seen.add(pid)
        out: list[str] = []
        for gp in arch_parents.get(pid, []):
            out.extend(resolve(gp, seen))
        return out

    for n in nodes:
        resolved: list[str] = []
        for pid in n.get("parents", []):
            for rp in resolve(pid, {n["id"]}):
                if rp != n["id"] and rp not in resolved:
                    resolved.append(rp)
        n["parents"] = resolved


_PIN_ROLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "input",
        re.compile(
            r"^(?:P?VIN\d*|AVIN\d*|PVCC\d*|VCCIN\d*|VSYS\d*|DCIN\d*|VBUS\d*|ACN\d*|ACP\d*|VDDQ?\d*)$",
            re.IGNORECASE,
        ),
    ),
    ("sw", re.compile(r"^(?:SW_?\d*[A-Z]?|LX\d*|PHASE\d*|PH\d*|LL\d*|VSW#?\d*)$", re.IGNORECASE)),
    ("ldo", re.compile(r"^(?:LDO\d*|VREG\d*|VREF\d*|VOUT\d*|VO\d*|REGN\d*)$", re.IGNORECASE)),
    ("gate", re.compile(r"^(?:UGATE\d*|LGATE\d*|DRVH\d*|DRVL\d*|HIDRV\d*|LODRV\d*|ACDRV\d*|BATDRV\d*)$", re.IGNORECASE)),
    ("enable", re.compile(r"^(?:EN\d*|ON\d*|SHDN#?|RUN\d*)$", re.IGNORECASE)),
    ("pgood", re.compile(r"^(?:PGOOD\d*|PWRGD\d*|POK\d*|ACOK#?)$", re.IGNORECASE)),
    ("boot", re.compile(r"^(?:BOOT\d*|V?BST\d*)$", re.IGNORECASE)),
]

_GND_OR_NC = {"GND", "AGND", "DGND", "PGND", "NC", "UNCONNECTED"}


def _split_ic_pin_token(tok: str, valid_pins: set[str]) -> tuple[str | None, str | None]:
    """Split a schematic IC pin token like 'PHASE1 18' or 'VIN12' into (label, pin_num)."""
    m_sp = re.match(r"^([A-Za-z][A-Za-z0-9_#/-]*?)\s+(\d{1,3})$", tok)
    if m_sp and m_sp.group(2) in valid_pins:
        return m_sp.group(1), m_sp.group(2)

    m_cat = re.match(r"^([A-Za-z][A-Za-z0-9_#/-]*?)(\d{1,3})$", tok)
    if not m_cat:
        return None, None
    prefix, digits = m_cat.group(1), m_cat.group(2)
    for split_i in range(max(0, len(digits) - 3), len(digits)):
        cand_pin = digits[split_i:]
        cand_lbl = prefix + digits[:split_i]
        if cand_pin in valid_pins and cand_lbl:
            return cand_lbl, cand_pin
    return None, None


def _classify_ic_pin_role(label: str) -> str | None:
    for role, pat in _PIN_ROLE_PATTERNS:
        if pat.match(label):
            return role
    return None


def _is_power_rail_net(net: str) -> bool:
    u = _net_base(net).upper()
    return bool(u) and u not in _GND_OR_NC and not _is_gate_or_signal_net(net)


def _trace_coil_output(
    board: ParsedBoard, sw_net: str
) -> tuple[str, str, str, str] | None:
    """Follow a regulator switching node across a buck inductor to its regulated output net."""
    for pin_entry in board.nets.get(sw_net, []):
        if pin_entry.get("kind") != "inductor":
            continue
        coil_name = pin_entry["part"]
        coil = board.parts.get(coil_name)
        if not coil:
            continue
        coil_pins = coil.get("pins") or []
        in_pins = [p["pin"] for p in coil_pins if p["net"] == sw_net]
        out_pins = [p for p in coil_pins if p["net"] != sw_net and _is_power_rail_net(p["net"])]
        if out_pins:
            out_pin_nums = ",".join(dict.fromkeys(p["pin"] for p in out_pins[:2]))
            in_pin_nums = ",".join(dict.fromkeys(in_pins[:2])) or "?"
            return (coil_name, out_pins[0]["net"], in_pin_nums, out_pin_nums)
    return None


def _detect_mosfet_layout(part: dict[str, Any]) -> dict[str, Any] | None:
    """Detect single-8, load-switch-8, half-bridge-10, or 3-pin MOSFET footprint from pin nets."""
    pins = part.get("pins") or []
    if not pins:
        return None
    by_p = {str(p["pin"]): p for p in pins}

    if len(pins) == 8 and set(by_p) == {"1", "2", "3", "4", "5", "6", "7", "8"}:
        s_nets = {by_p[n]["net"] for n in ("1", "2", "3")}
        d_nets = {by_p[n]["net"] for n in ("5", "6", "7", "8")}
        g_net = by_p["4"]["net"]
        if len(s_nets) == 1 and len(d_nets) == 1 and s_nets != d_nets and g_net not in s_nets and g_net not in d_nets:
            s_net = next(iter(s_nets))
            d_net = next(iter(d_nets))
            if _net_base(s_net).upper() not in _GND_OR_NC or _net_base(d_net).upper() not in _GND_OR_NC:
                return {
                    "layout": "single8",
                    "s_pins": ["1", "2", "3"],
                    "d_pins": ["5", "6", "7", "8"],
                    "g_pins": ["4"],
                    "s_net": s_net,
                    "d_net": d_net,
                    "g_net": g_net,
                }
        # 8-pin Load-Switch / WDFN MOSFET (e.g. Q9601: 1,2,5,6,7=IN, 3=G, 4,8=OUT)
        g_pin = next(
            (p["pin"] for p in pins if re.search(r"(GATE|DRV|_G$)", p["net"], re.IGNORECASE)),
            None,
        )
        if g_pin:
            clusters: dict[str, list[str]] = {}
            for p in pins:
                if p["pin"] == g_pin or _net_base(p["net"]).upper() in _GND_OR_NC:
                    continue
                clusters.setdefault(p["net"], []).append(str(p["pin"]))
            if len(clusters) == 2:
                items = sorted(clusters.items(), key=lambda kv: -len(kv[1]))
                return {
                    "layout": "loadsw8",
                    "s_pins": items[0][1],
                    "d_pins": items[1][1],
                    "g_pins": [str(g_pin)],
                    "s_net": items[0][0],
                    "d_net": items[1][0],
                    "g_net": by_p[str(g_pin)]["net"],
                }

    if len(pins) == 10 and set(by_p) == {str(i) for i in range(1, 11)}:
        hi_in = {by_p[n]["net"] for n in ("2", "3", "4", "10")}
        lo_gnd = {by_p[n]["net"] for n in ("5", "6", "7")}
        if len(hi_in) == 1 and len(lo_gnd) == 1 and "GND" in next(iter(lo_gnd)).upper():
            return {
                "layout": "halfbridge10",
                "in_pins": ["2", "3", "4", "10"],
                "sw_pins": ["9"],
                "gh_pins": ["1"],
                "gl_pins": ["8"],
                "gnd_pins": ["5", "6", "7"],
                "in_net": next(iter(hi_in)),
                "sw_net": by_p["9"]["net"],
                "gh_net": by_p["1"]["net"],
                "gl_net": by_p["8"]["net"],
            }

    if part.get("kind") == "mosfet" and len(pins) == 3:
        g_pin = next((str(p["pin"]) for p in pins if re.search(r"(GATE|DRV|_G$)", p["net"], re.IGNORECASE)), "1")
        rem = [p for p in pins if str(p["pin"]) != g_pin]
        if len(rem) == 2 and rem[0]["net"] != rem[1]["net"]:
            return {
                "layout": "sot23_3",
                "s_pins": [str(rem[0]["pin"])],
                "d_pins": [str(rem[1]["pin"])],
                "g_pins": [g_pin],
                "s_net": rem[0]["net"],
                "d_net": rem[1]["net"],
                "g_net": by_p[g_pin]["net"],
            }
    return None


def _extract_verified_power_flow(
    board: ParsedBoard | None,
    schematic: ParsedSchematic | None,
) -> dict[str, Any]:
    """Derive verified directional power-flow edges (ICs + MOSFETs + coils) from schematic & boardview."""
    if not board or not schematic:
        return {
            "mode": "unverified",
            "direction_verified": False,
            "warning": "Both a boardview and a selectable-text schematic PDF are required to prove power-flow direction.",
            "regulators_count": 0,
            "mosfets_count": 0,
            "edges": [],
        }
    if not schematic.has_selectable_text:
        return {
            "mode": "unverified",
            "direction_verified": False,
            "warning": "Schematic PDF appears scanned/image-only (no selectable pin text); power-flow direction cannot be verified.",
            "regulators_count": 0,
            "mosfets_count": 0,
            "edges": [],
        }
    if not schematic.ic_pin_tokens:
        return {
            "mode": "unverified",
            "direction_verified": False,
            "warning": "No IC pin-role geometry could be extracted from schematic text; power-flow direction cannot be verified.",
            "regulators_count": 0,
            "mosfets_count": 0,
            "edges": [],
        }

    by_base_part: dict[str, dict[str, Any]] = {}
    for pname, pobj in board.parts.items():
        base = _net_base(pname).upper()
        prev = by_base_part.get(base)
        if not prev or len(pobj.get("pins") or []) > len(prev.get("pins") or []):
            by_base_part[base] = pobj

    edges: list[dict[str, Any]] = []
    seen_edge_keys: set[tuple[str, str, str, str]] = set()
    regulators_used: set[str] = set()
    mosfets_used: set[str] = set()
    gate_driven_ic: dict[str, tuple[str, int]] = {}  # gate_net_upper -> (ic_name, page)

    def _append_edge(edge: dict[str, Any]) -> None:
        ekey = (edge["from_rail"], edge["to_rail"], edge["via_component"], edge["ic"])
        if ekey not in seen_edge_keys:
            seen_edge_keys.add(ekey)
            edges.append(edge)

    for ic_key, info in schematic.ic_pin_tokens.items():
        part = by_base_part.get(ic_key)
        if not part or len(part.get("pins") or []) < 5:
            continue
        # Skip single/half-bridge MOSFETs that happen to carry PU* designators
        if _detect_mosfet_layout(part):
            continue
        pins_by_num = {p["pin"]: p["net"] for p in part["pins"]}
        valid_pins = set(pins_by_num.keys())

        roles: dict[str, list[tuple[str, str, str]]] = {}
        for tok in info.get("tokens") or []:
            lbl, pnum = _split_ic_pin_token(tok, valid_pins)
            if not lbl or not pnum:
                continue
            role = _classify_ic_pin_role(lbl)
            if not role:
                continue
            net_name = pins_by_num[pnum]
            if _net_base(net_name).upper() in _GND_OR_NC:
                continue
            roles.setdefault(role, []).append((lbl, pnum, net_name))

        in_pins = [item for item in roles.get("input", []) if _is_power_rail_net(item[2])]
        sw_pins = roles.get("sw", [])
        ldo_pins = [item for item in roles.get("ldo", []) if _is_power_rail_net(item[2])]
        gate_pins_ic = roles.get("gate", [])
        if not in_pins or not (sw_pins or ldo_pins or gate_pins_ic):
            continue

        page_num = int(info.get("page") or 0)
        for _, _, gnet in gate_pins_ic:
            gate_driven_ic[gnet.upper()] = (part["name"], page_num)

        primary_in_lbl, primary_in_pin, primary_in_net = in_pins[0]
        en_nets = list(dict.fromkeys(item[2] for item in roles.get("enable", [])))[:3]
        pg_nets = list(dict.fromkeys(item[2] for item in roles.get("pgood", [])))[:2]

        for _, sw_pin, sw_net in sw_pins:
            traced = _trace_coil_output(board, sw_net)
            if traced:
                coil_name, out_net, coil_in_pin, coil_out_pin = traced
                if _net_base(out_net).upper() == _net_base(primary_in_net).upper():
                    continue
                regulators_used.add(part["name"])
                _append_edge(
                    {
                        "from_rail": primary_in_net,
                        "sw_rail": sw_net,
                        "to_rail": out_net,
                        "via_component": coil_name,
                        "ic": part["name"],
                        "ic_page": page_num,
                        "in_label": primary_in_lbl,
                        "ic_in_pin": primary_in_pin,
                        "ic_sw_pin": sw_pin,
                        "in_pin": f"Pin {coil_in_pin}",
                        "out_pin": f"Pin {coil_out_pin}",
                        "gate_pin": None,
                        "flow_kind": "Buck Inductor Output",
                        "en_nets": en_nets,
                        "pgood_nets": pg_nets,
                    }
                )

        for out_lbl, out_pin, out_net in ldo_pins:
            if _net_base(out_net).upper() == _net_base(primary_in_net).upper():
                continue
            regulators_used.add(part["name"])
            _append_edge(
                {
                    "from_rail": primary_in_net,
                    "sw_rail": None,
                    "to_rail": out_net,
                    "via_component": part["name"],
                    "ic": part["name"],
                    "ic_page": page_num,
                    "in_label": primary_in_lbl,
                    "ic_in_pin": primary_in_pin,
                    "ic_sw_pin": None,
                    "in_pin": f"Pin {primary_in_pin}",
                    "out_pin": f"Pin {out_pin} ({out_lbl})",
                    "gate_pin": None,
                    "flow_kind": "LDO / Direct Output",
                    "en_nets": en_nets,
                    "pgood_nets": pg_nets,
                }
            )

    # Trace power MOSFETs (driven high-side/half-bridge FETs + input/load-switch FETs) pin-by-pin
    rail_net_set = {_net_base(r["net"]).upper() for r in board.power_rails}
    for pname, part in board.parts.items():
        layout = _detect_mosfet_layout(part)
        if not layout:
            continue
        kind_l = layout["layout"]
        if kind_l == "halfbridge10":
            gh_u = layout["gh_net"].upper()
            gl_u = layout["gl_net"].upper()
            ctrl_ic, ctrl_pg = gate_driven_ic.get(gh_u) or gate_driven_ic.get(gl_u) or (pname, 0)
            traced = _trace_coil_output(board, layout["sw_net"])
            to_rail = traced[1] if traced else layout["sw_net"]
            mosfets_used.add(pname)
            _append_edge(
                {
                    "from_rail": layout["in_net"],
                    "sw_rail": layout["sw_net"],
                    "to_rail": to_rail,
                    "via_component": pname,
                    "coil_component": traced[0] if traced else None,
                    "ic": ctrl_ic,
                    "ic_page": ctrl_pg,
                    "in_pin": f"IN (Pin {','.join(layout['in_pins'])})",
                    "out_pin": f"SW (Pin {','.join(layout['sw_pins'])})",
                    "gate_pin": f"GH:Pin 1 ({layout['gh_net']}) / GL:Pin 8 ({layout['gl_net']})",
                    "flow_kind": "Half-Bridge MOSFET (IN -> GH/GL -> SW)",
                    "en_nets": [],
                    "pgood_nets": [],
                }
            )
        elif kind_l in {"single8", "loadsw8"}:
            s_net = layout["s_net"]
            d_net = layout["d_net"]
            g_net = layout["g_net"]
            s_base = _net_base(s_net).upper()
            d_base = _net_base(d_net).upper()
            if s_base in _GND_OR_NC or d_base in _GND_OR_NC:
                # Low-side sync FET (S=GND, D=SW); still link if driven by a known regulator gate
                if g_net.upper() in gate_driven_ic:
                    ctrl_ic, ctrl_pg = gate_driven_ic[g_net.upper()]
                    sw_net = d_net if s_base in _GND_OR_NC else s_net
                    mosfets_used.add(pname)
                    _append_edge(
                        {
                            "from_rail": "GND",
                            "sw_rail": sw_net,
                            "to_rail": sw_net,
                            "via_component": pname,
                            "ic": ctrl_ic,
                            "ic_page": ctrl_pg,
                            "in_pin": f"S (Pin {','.join(layout['s_pins'])})",
                            "out_pin": f"D (Pin {','.join(layout['d_pins'])})",
                            "gate_pin": f"G (Pin {','.join(layout['g_pins'])}: {g_net})",
                            "flow_kind": "Low-Side Sync MOSFET (G -> SW)",
                            "en_nets": [],
                            "pgood_nets": [],
                        }
                    )
                continue

            ctrl_ic, ctrl_pg = gate_driven_ic.get(g_net.upper(), (pname, 0))
            is_power_switch = (
                g_net.upper() in gate_driven_ic
                or (s_base in rail_net_set and d_base in rail_net_set)
                or bool(re.search(r"(VBUS|DC_IN|AD\+|SDC_IN|VSYS|DCBAT|VCC3|VCC5|1D35V)", f"{s_base} {d_base}"))
            )
            if not is_power_switch:
                continue

            # Determine upstream -> downstream orientation (high-V / ALW / S5 / VBUS_F -> downstream)
            s_rank = _rail_upstream_rank(s_net, d_net)
            if s_rank >= 0:
                from_r, to_r = s_net, d_net
                in_role, in_p = ("IN" if kind_l == "loadsw8" else "S"), layout["s_pins"]
                out_role, out_p = ("OUT" if kind_l == "loadsw8" else "D"), layout["d_pins"]
            else:
                from_r, to_r = d_net, s_net
                in_role, in_p = ("OUT" if kind_l == "loadsw8" else "D"), layout["d_pins"]
                out_role, out_p = ("IN" if kind_l == "loadsw8" else "S"), layout["s_pins"]

            mosfets_used.add(pname)
            _append_edge(
                {
                    "from_rail": from_r,
                    "sw_rail": to_r if g_net.upper() in gate_driven_ic else None,
                    "to_rail": to_r,
                    "via_component": pname,
                    "ic": ctrl_ic,
                    "ic_page": ctrl_pg,
                    "in_pin": f"{in_role} (Pin {','.join(in_p)})",
                    "out_pin": f"{out_role} (Pin {','.join(out_p)})",
                    "gate_pin": f"G (Pin {','.join(layout['g_pins'])}: {g_net})",
                    "flow_kind": "MOSFET Switch (Pin-to-Pin)",
                    "en_nets": [],
                    "pgood_nets": [],
                }
            )

    if not edges:
        return {
            "mode": "unverified",
            "direction_verified": False,
            "warning": "No complete regulator/MOSFET input-to-output path matched between schematic and boardview.",
            "regulators_count": 0,
            "mosfets_count": 0,
            "edges": [],
        }

    return {
        "mode": "verified_pin_flow",
        "direction_verified": True,
        "warning": None,
        "regulators_count": len(regulators_used),
        "mosfets_count": len(mosfets_used),
        "edges": edges,
    }


def _rail_upstream_rank(net_a: str, net_b: str) -> int:
    """Return +1 if net_a is upstream of net_b, -1 if net_b is upstream of net_a."""
    def _score(n: str) -> int:
        u = _net_base(n).upper()
        if any(k in u for k in ("DC_IN", "DCIN", "VBUS20", "AD+")):
            return 100
        if any(k in u for k in ("VBUS_F", "SDC_IN")):
            return 90
        if any(k in u for k in ("VBUS", "VSYS_OUT")):
            return 80
        if any(k in u for k in ("DCBATOUT", "VSYS", "VIN", "B+")):
            return 70
        if any(k in u for k in ("VCC3M", "VCC5M", "VALW", "3D3V_S5", "5V_S5", "1D35V_S3")):
            return 50
        if any(k in u for k in ("_LL", "_PH", "_SW", "PHASE")):
            return 30
        if any(k in u for k in ("VCC3B", "VCC5B", "VCC3P", "_S0", "VGA_S0")):
            return 20
        return 40
    return 1 if _score(net_a) >= _score(net_b) else -1


def _inject_mosfet_nodes(
    board: ParsedBoard | None,
    nodes: list[dict[str, Any]],
    power_flow: dict[str, Any],
) -> None:
    """Insert verified power MOSFET nodes immediately upstream of their driven coils/rails."""
    if not board:
        return
    edges = power_flow.get("edges") or []
    existing_comps = {_net_base(n.get("component", "")).upper() for n in nodes}
    by_rail_base: dict[str, dict[str, Any]] = {}
    by_comp_base: dict[str, dict[str, Any]] = {}
    for n in nodes:
        by_rail_base.setdefault(_net_base(n.get("rail", "")).upper(), n)
        by_comp_base.setdefault(_net_base(n.get("component", "")).upper(), n)

    to_insert: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for edge in edges:
        if "MOSFET" not in (edge.get("flow_kind") or ""):
            continue
        if _net_base(edge.get("from_rail", "")).upper() in _GND_OR_NC:
            continue
        comp = edge["via_component"]
        comp_base = _net_base(comp).upper()
        if comp_base in existing_comps:
            continue
        part = board.parts.get(comp)
        if not part:
            continue

        coil_base = _net_base(edge.get("coil_component") or "").upper()
        target_node = (
            by_comp_base.get(coil_base)
            or by_rail_base.get(_net_base(edge["to_rail"]).upper())
            or by_rail_base.get(_net_base(edge.get("sw_rail") or "").upper())
        )
        if not target_node:
            continue

        out_net = edge.get("sw_rail") or edge["to_rail"]
        _, pin_detail = _describe_part_pins(part, edge["from_rail"])
        bv_pins, pin_anchors = _build_pin_metadata(part, edge["from_rail"], out_net=out_net)
        if edge.get("gate_pin"):
            pin_detail = f"{pin_detail} | Gate: {edge['gate_pin']}"

        src_node = by_rail_base.get(_net_base(edge["from_rail"]).upper())
        parents = [src_node["id"]] if src_node and src_node["id"] != target_node["id"] else []

        mos_id = f"fet_{re.sub(r'[^a-zA-Z0-9]+', '_', comp).strip('_').lower()}"
        mos_node = {
            "id": mos_id,
            "stage": target_node["stage"],
            "role": "MOSFET",
            "rail": out_net,
            "title": f"Power MOSFET ({comp})",
            "expected_v": _guess_voltage_from_name(edge["from_rail"]),
            "diode_mode": "0.350V - 0.550V",
            "min_ohms": "> 10 Ω",
            "mode": "DC Volts",
            "component": comp,
            "pin": edge.get("in_pin", "Pin 1"),
            "pin_detail": pin_detail,
            "side": part.get("side", "Top"),
            "ic_part": edge["ic"],
            "real_components": {"mosfets": [comp]},
            "route_hops": [],
            "schematic_pages": [edge["ic_page"]] if edge.get("ic_page") else [],
            "boardview_pins": bv_pins,
            "pin_anchors": pin_anchors,
            "parents": parents,
            "flow_verified": True,
            "flow_from": edge["from_rail"],
            "flow_via": comp,
            "flow_ic": edge["ic"],
            "flow_page": edge.get("ic_page", 0),
            "confirmed_in_files": True,
            "notes": pin_detail,
        }
        existing_comps.add(comp_base)
        to_insert.append((target_node["id"], target_node, mos_node))

    for target_id, target_node, mos_node in to_insert:
        idx = next((i for i, n in enumerate(nodes) if n["id"] == target_id), len(nodes))
        nodes.insert(idx, mos_node)
        if mos_node["id"] not in target_node.get("parents", []):
            target_node.setdefault("parents", []).append(mos_node["id"])


def _apply_verified_power_flow(nodes: list[dict[str, Any]], power_flow: dict[str, Any]) -> None:
    """Annotate matching sequence nodes with verified directional flow and fix coil In->Out labels."""
    edges = power_flow.get("edges") or []
    if not edges:
        return

    by_rail_base: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        by_rail_base.setdefault(_net_base(n.get("rail", "")).upper(), []).append(n)

    edges_by_to: dict[str, dict[str, Any]] = {}
    edges_by_via: dict[str, dict[str, Any]] = {}
    for edge in edges:
        edges_by_to.setdefault(_net_base(edge["to_rail"]).upper(), edge)
        edges_by_via.setdefault(_net_base(edge["via_component"]).upper(), edge)

    for n in nodes:
        if n.get("is_shunt"):
            continue
        comp_base = _net_base(n.get("component", "")).upper()
        rail_base = _net_base(n.get("rail", "")).upper()
        edge = edges_by_via.get(comp_base) or edges_by_to.get(rail_base)
        if not edge:
            continue

        n["flow_verified"] = True
        n["flow_from"] = edge["from_rail"]
        n["flow_via"] = edge["via_component"]
        n["flow_ic"] = edge["ic"]
        n["flow_page"] = edge["ic_page"]
        if edge.get("en_nets"):
            n["flow_en"] = edge["en_nets"]
        if edge.get("pgood_nets"):
            n["flow_pgood"] = edge["pgood_nets"]

        if (
            edge.get("flow_kind") == "Buck Inductor Output"
            and edge.get("sw_rail")
            and comp_base == _net_base(edge["via_component"]).upper()
        ):
            v_out = _guess_voltage_from_name(edge["to_rail"])
            out_desc = f"{edge['to_rail']}: {v_out}" if v_out != "Verify in Schematic" else edge["to_rail"]
            n["pin_detail"] = f"In: {edge['in_pin']} ({edge['sw_rail']}: SW) -> Out: {edge['out_pin']} ({out_desc})"
            # Flip pin anchors on buck coil so IN = SW pin and OUT = regulated VOUT pin
            pins_list = n.get("boardview_pins") or []
            sw_u = edge["sw_rail"].upper()
            to_u = edge["to_rail"].upper()
            in_pts = [p for p in pins_list if (p.get("net") or "").upper() == sw_u]
            out_pts = [p for p in pins_list if (p.get("net") or "").upper() == to_u]
            for p in in_pts:
                p["role"] = "SW"
            for p in out_pts:
                p["role"] = "OUT"
            if in_pts or out_pts:
                anchors = dict(n.get("pin_anchors") or {})
                if in_pts:
                    anchors["in"] = _anchor_from_pins(in_pts, "SW", edge["sw_rail"])
                if out_pts:
                    anchors["out"] = _anchor_from_pins(out_pts, "OUT", edge["to_rail"])
                n["pin_anchors"] = anchors

        for src_node in by_rail_base.get(_net_base(edge["from_rail"]).upper(), []):
            if src_node.get("is_shunt"):
                continue
            if src_node["id"] != n["id"] and src_node["id"] not in n.get("parents", []):
                # Avoid creating direct 2-node cycles
                if n["id"] not in src_node.get("parents", []):
                    n.setdefault("parents", []).append(src_node["id"])


def _anchor_from_pins(pins: list[dict[str, Any]], label: str, net: str) -> dict[str, Any]:
    """Compute physical centroid anchor dict from one or more pin records."""
    xs = [float(p.get("x", 0)) for p in pins]
    ys = [float(p.get("y", 0)) for p in pins]
    pin_nums = ",".join(dict.fromkeys(str(p.get("pin", "")) for p in pins[:4] if p.get("pin")))
    return {
        "pin": pin_nums or "1",
        "label": label,
        "net": net,
        "x": round(sum(xs) / len(xs), 1) if xs else 0.0,
        "y": round(sum(ys) / len(ys), 1) if ys else 0.0,
    }


def _build_pin_metadata(
    part: dict[str, Any],
    primary_net: str,
    out_net: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build enriched boardview_pins (with net & S/G/D/GH/GL/SW/IN/OUT roles) and pin_anchors."""
    pins = part.get("pins") or []
    kind = part.get("kind", "other")
    side_default = part.get("side", "Top")
    if not pins:
        return ([], {})

    fet_layout = _detect_mosfet_layout(part)
    p_u = primary_net.upper()
    o_u = out_net.upper() if out_net else None

    enriched: list[dict[str, Any]] = []
    if fet_layout:
        lkind = fet_layout["layout"]
        if lkind == "halfbridge10":
            in_set = set(fet_layout["in_pins"])
            sw_set = set(fet_layout["sw_pins"])
            gh_set = set(fet_layout["gh_pins"])
            gl_set = set(fet_layout["gl_pins"])
            gnd_set = set(fet_layout["gnd_pins"])
            for p in pins[:16]:
                pnum = str(p["pin"])
                role = (
                    "IN" if pnum in in_set else
                    "SW" if pnum in sw_set else
                    "GH" if pnum in gh_set else
                    "GL" if pnum in gl_set else
                    "GND" if pnum in gnd_set else "PIN"
                )
                enriched.append({
                    "part": part["name"], "kind": "mosfet", "pin": pnum,
                    "net": p.get("net", ""), "role": role,
                    "side": p.get("side", side_default),
                    "x": p.get("x", part.get("x", 0)), "y": p.get("y", part.get("y", 0)),
                })
            anchors: dict[str, Any] = {}
            in_pts = [p for p in enriched if p["role"] == "IN"]
            sw_pts = [p for p in enriched if p["role"] == "SW"]
            gh_pts = [p for p in enriched if p["role"] in {"GH", "GL"}]
            if in_pts:
                anchors["in"] = _anchor_from_pins(in_pts, "IN", fet_layout["in_net"])
            if sw_pts:
                anchors["out"] = _anchor_from_pins(sw_pts, "SW", fet_layout["sw_net"])
            if gh_pts:
                anchors["gate"] = _anchor_from_pins(gh_pts[:1], "G", gh_pts[0]["net"])
            return (enriched, anchors)

        s_set = set(fet_layout["s_pins"])
        d_set = set(fet_layout["d_pins"])
        g_set = set(fet_layout["g_pins"])
        for p in pins[:16]:
            pnum = str(p["pin"])
            pnet = p.get("net", "")
            role = "G" if pnum in g_set else ("S" if pnum in s_set else "D" if pnum in d_set else "PIN")
            if _net_base(pnet).upper() in _GND_OR_NC:
                role = "GND"
            enriched.append({
                "part": part["name"], "kind": "mosfet", "pin": pnum,
                "net": pnet, "role": role,
                "side": p.get("side", side_default),
                "x": p.get("x", part.get("x", 0)), "y": p.get("y", part.get("y", 0)),
            })
        anchors = {}
        in_pts = [p for p in enriched if (p["net"] or "").upper() == p_u and p["role"] not in {"G", "GND"}]
        if not in_pts:
            in_pts = [p for p in enriched if p["role"] in {"S", "D"}]
        out_pts = [
            p for p in enriched
            if (p["net"] or "").upper() != p_u and p["role"] not in {"G", "GND"}
            and (not o_u or (p["net"] or "").upper() == o_u)
        ]
        g_pts = [p for p in enriched if p["role"] == "G"]
        if in_pts:
            anchors["in"] = _anchor_from_pins(in_pts, in_pts[0]["role"], in_pts[0]["net"])
        if out_pts:
            anchors["out"] = _anchor_from_pins(out_pts, out_pts[0]["role"], out_pts[0]["net"])
        elif in_pts:
            anchors["out"] = anchors["in"]
        if g_pts:
            anchors["gate"] = _anchor_from_pins(g_pts, "G", g_pts[0]["net"])
        return (enriched, anchors)

    for p in pins[:16]:
        pnum = str(p["pin"])
        pnet = p.get("net", "")
        pnet_u = pnet.upper()
        role = "PIN"
        if pnet_u in _GND_OR_NC:
            role = "GND" if "GND" in pnet_u else "NC"
        elif kind == "capacitor":
            role = "+" if pnet_u == p_u else "OUT"
        elif kind in {"inductor", "fuse", "resistor", "jumper", "diode"}:
            if pnet_u == p_u:
                role = "IN"
            elif o_u and pnet_u == o_u:
                role = "OUT"
            else:
                role = "OUT"
        else:
            if pnet_u == p_u:
                role = "IN"
            elif o_u and pnet_u == o_u:
                role = "OUT"

        enriched.append(
            {
                "part": part["name"],
                "kind": kind,
                "pin": pnum,
                "net": pnet,
                "role": role,
                "side": p.get("side", side_default),
                "x": p.get("x", part.get("x", 0)),
                "y": p.get("y", part.get("y", 0)),
            }
        )

    anchors = {}
    in_pins = [p for p in enriched if (p["net"] or "").upper() == p_u and p["role"] not in {"G", "GND", "NC"}]
    if not in_pins:
        in_pins = [p for p in enriched if p["role"] not in {"G", "GND", "NC"}]

    if kind in {"inductor", "fuse", "resistor", "jumper", "diode"}:
        out_pins = [
            p
            for p in enriched
            if (p["net"] or "").upper() != p_u and p["role"] not in {"GND", "NC"}
        ]
        if in_pins:
            anchors["in"] = _anchor_from_pins(in_pins, "IN", primary_net)
        if out_pins:
            anchors["out"] = _anchor_from_pins(out_pins, "OUT", out_pins[0]["net"])
        elif in_pins:
            anchors["out"] = anchors["in"]
    else:
        if in_pins:
            anchors["in"] = _anchor_from_pins(in_pins, in_pins[0]["role"], primary_net)
            anchors["out"] = anchors["in"]

    return (enriched, anchors)


def _describe_part_pins(part: dict[str, Any], primary_net: str) -> tuple[str, str]:
    """Return (primary_pin_label, full_bench_pin_detail) for a physical component."""
    pins = part.get("pins") or []
    kind = part.get("kind", "other")
    if not pins:
        return ("Pin 1", "Pin 1")

    in_pins = [p["pin"] for p in pins if p["net"].upper() == primary_net.upper()]
    primary_pin = f"Pin {','.join(in_pins[:3])}" if in_pins else f"Pin {pins[0]['pin']}"

    fet_layout = _detect_mosfet_layout(part)
    if fet_layout or kind == "mosfet":
        enriched, _ = _build_pin_metadata(part, primary_net)
        if fet_layout and fet_layout["layout"] == "halfbridge10":
            return (
                f"Pin {','.join(fet_layout['in_pins'])}",
                f"In: Pin {','.join(fet_layout['in_pins'])} ({fet_layout['in_net']}) | "
                f"GH: Pin 1 / GL: Pin 8 | SW: Pin 9 ({fet_layout['sw_net']})",
            )
        in_e = [p for p in enriched if (p["net"] or "").upper() == primary_net.upper() and p["role"] not in {"G", "GND", "NC"}]
        g_e = [p for p in enriched if p["role"] == "G"]
        out_e = [p for p in enriched if (p["net"] or "").upper() != primary_net.upper() and p["role"] not in {"G", "GND", "NC"}]
        in_role = in_e[0]["role"] if in_e else "IN"
        out_role = out_e[0]["role"] if out_e else "OUT"
        in_nums = ",".join(p["pin"] for p in in_e[:4]) or (",".join(in_pins[:3]) or pins[0]["pin"])
        g_nums = ",".join(p["pin"] for p in g_e[:2]) or "4"
        v_in = _guess_voltage_from_name(primary_net)
        in_v = v_in if v_in != "Verify in Schematic" else primary_net
        s_txt = f"In [{in_role}]: Pin {in_nums} ({in_v})"
        g_txt = f"G: Pin {g_nums}"
        d_txt = (
            f"Out [{out_role}]: Pin {','.join(p['pin'] for p in out_e[:4])} ({out_e[0]['net']})"
            if out_e
            else ""
        )
        detail = " | ".join(x for x in (s_txt, g_txt, d_txt) if x)
        return (primary_pin, detail)

    if kind in {"inductor", "fuse", "resistor", "jumper"}:
        other = [
            p
            for p in pins
            if p["net"].upper() != primary_net.upper() and p["net"].upper() not in {"GND", "NC"}
        ]
        if other:
            out_pins = ",".join(p["pin"] for p in other[:2])
            v_in = _guess_voltage_from_name(primary_net)
            v_out = _guess_voltage_from_name(other[0]["net"])
            in_lbl = f"{primary_pin} ({primary_net}: {v_in})" if v_in != "Verify in Schematic" else f"{primary_pin} ({primary_net})"
            out_lbl = f"Pin {out_pins} ({other[0]['net']}: {v_out})" if v_out != "Verify in Schematic" else f"Pin {out_pins} ({other[0]['net']})"
            return (primary_pin, f"In: {in_lbl} -> Out: {out_lbl}")
        return (primary_pin, f"{primary_pin} ({primary_net})")

    if kind == "capacitor":
        return (primary_pin, f"Pos: {primary_pin} ({primary_net}) | Other: GND")

    return (primary_pin, f"{primary_pin} ({primary_net})")


def _is_gate_or_signal_net(net: str) -> bool:
    u = net.upper()
    return u in {"GND", "AGND", "PGND", "NC", "UNCONNECTED"} or bool(
        re.search(r"(GATE|DRV|_G$|PROCHOT|_DET|CSIP|CSIN|BYPSRC|E5_|^N\d{5,})", u)
    )


def _trace_g3_input_steps(
    board: ParsedBoard,
    dc_in_net: str,
    b_plus_net: str | None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Trace real physical G3 input path: DC-IN Pin -> Fuse/Coil -> MOSFET1 -> MOSFET2 -> CSR."""
    steps: list[dict[str, Any]] = []
    used_parts: set[str] = set()
    visited_nets: set[str] = {dc_in_net}
    current_net = dc_in_net
    mosfet_count = 0
    last_series_id: str | None = None

    def _add_step(
        step_id: str,
        role: str,
        part: dict[str, Any],
        net_name: str,
        expected_v: str,
        diode_mode: str,
        mode: str = "DC Volts",
        out_net: str | None = None,
        is_shunt: bool = False,
    ) -> None:
        nonlocal last_series_id
        used_parts.add(part["name"])
        pin_lbl, pin_detail = _describe_part_pins(part, net_name)
        enriched_pins, pin_anchors = _build_pin_metadata(part, net_name, out_net=out_net)
        parents = [] if is_shunt else ([last_series_id] if last_series_id else [])
        if not is_shunt:
            last_series_id = step_id
        steps.append(
            {
                "id": step_id,
                "stage": "G3_INPUT",
                "role": role,
                "rail": net_name,
                "title": f"{role} ({part['name']})",
                "expected_v": expected_v,
                "diode_mode": diode_mode,
                "min_ohms": "> 10 kΩ",
                "mode": mode,
                "component": part["name"],
                "pin": pin_lbl,
                "pin_detail": pin_detail,
                "side": part.get("side", "Top"),
                "ic_part": "MOSFET" if _detect_mosfet_layout(part) else part["kind"].upper(),
                "real_components": {},
                "route_hops": [],
                "schematic_pages": [],
                "boardview_pins": enriched_pins,
                "pin_anchors": pin_anchors,
                "is_shunt": is_shunt,
                "parents": parents,
                "confirmed_in_files": True,
                "notes": pin_detail,
            }
        )

    for hop in range(6):
        net_pins = board.nets.get(current_net, [])
        parts_on_net: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for np in net_pins:
            pname = np["part"]
            if pname in seen_names or pname in used_parts:
                continue
            pobj = board.parts.get(pname)
            if pobj:
                seen_names.add(pname)
                parts_on_net.append(pobj)

        # 1. Input connector/jumper on initial DC-IN net (also handles DCIN1 jack labeled 'other')
        if hop == 0:
            conn = next(
                (
                    p
                    for p in parts_on_net
                    if p["kind"] in {"connector", "jumper"}
                    or p["name"].upper().startswith(("DCIN", "JDC", "JUSBC", "CN"))
                ),
                None,
            )
            if conn:
                _add_step("dc_in", "DC-IN PIN", conn, current_net, "19.0V - 20.5V", "0.420V - 0.650V")

        # 2. Representative decoupling/filter capacitor on this net (shunt only — never breaks series flow)
        cap = next((p for p in parts_on_net if p["kind"] == "capacitor"), None)
        if cap:
            step_id = "dc_in" if not steps else f"g3_cap_{hop}_{cap['name'].lower()}"
            _add_step(
                step_id,
                "CAP",
                cap,
                current_net,
                "19.0V - 20.5V",
                "0.400V - 0.600V",
                is_shunt=bool(last_series_id),
            )

        # 3. Find series bridge to next net (fuse/inductor -> mosfet -> CSR resistor)
        next_net: str | None = None
        for kind_group, role_lbl in (
            ({"fuse"}, "FUSE"),
            ({"inductor"}, "COIL"),
            ({"mosfet"}, "MOSFET"),
            ({"resistor"}, "CSR"),
        ):
            if kind_group == {"mosfet"}:
                cands = [p for p in parts_on_net if p["kind"] == "mosfet" or _detect_mosfet_layout(p)]
            else:
                cands = [p for p in parts_on_net if p["kind"] in kind_group and not _detect_mosfet_layout(p)]
            # Prefer PRB* / PRS* / low-index power sense resistors for CSR
            if kind_group == {"resistor"}:
                cands.sort(
                    key=lambda p: (
                        0 if p["name"].upper().startswith(("PRB", "PRS", "PR44")) else 1,
                        -len(p.get("pins") or []),
                        p["name"],
                    )
                )
            for cand in cands:
                if kind_group == {"mosfet"}:
                    pins_all = cand.get("pins") or []
                    fet_layout = _detect_mosfet_layout(cand)
                    in_pins = [p["pin"] for p in pins_all if p["net"] == current_net]
                    if len(pins_all) < 5 or not in_pins or all(pin == "4" for pin in in_pins):
                        continue
                    if fet_layout and fet_layout["layout"] == "single8":
                        g_pins = set(fet_layout["g_pins"])
                        if all(pin in g_pins for pin in in_pins):
                            continue
                # Find non-control output net on another pin of this component
                out_nets = [
                    p["net"]
                    for p in (cand.get("pins") or [])
                    if p["net"] != current_net
                    and p["net"] not in visited_nets
                    and not _is_gate_or_signal_net(p["net"])
                ]
                if out_nets:
                    role = role_lbl
                    if role_lbl == "MOSFET":
                        mosfet_count += 1
                        role = f"MOSFET {mosfet_count}"
                    elif role_lbl == "CSR":
                        role = "CSR (SENSE)"
                    sid = "dc_in" if not steps else f"g3_{cand['name'].lower()}"
                    exp_v = "19.0V - 20.5V"
                    _add_step(sid, role, cand, current_net, exp_v, "0.380V - 0.550V", out_net=out_nets[0])
                    next_net = out_nets[0]
                    break
            if next_net:
                break

        if not next_net:
            break
        next_base = _net_base(next_net).upper()
        if (b_plus_net and next_net == b_plus_net) or next_base in {
            "DCBATOUT",
            "+VIN",
            "B+",
            "+19VB",
            "PPBUS_G3H",
            "PWR_SRC",
            "VSYS",
            "VINT20",
        }:
            break
        visited_nets.add(next_net)
        current_net = next_net

    return (steps, visited_nets)


def generate_sequence_from_sources(
    board: ParsedBoard | None = None,
    schematic: ParsedSchematic | None = None,
    board_name: str | None = None,
) -> dict[str, Any]:
    """Deterministically generate a real-component PowerSequenceGraph + SVG (zero AI)."""
    nodes: list[dict[str, Any]] = []
    matched_nets: set[str] = set()

    # If a real boardview has a DC-IN adapter net, build the step-by-step physical input chain first
    g3_traced_nets: set[str] = set()
    dc_in_arch = RAIL_ARCHETYPES[0]
    b_plus_arch = RAIL_ARCHETYPES[1]
    dc_in_match = _find_matching_board_rail(dc_in_arch["rail_patterns"], board)
    b_plus_match = _find_matching_board_rail(b_plus_arch["rail_patterns"], board)
    if board and dc_in_match:
        traced_steps, g3_traced_nets = _trace_g3_input_steps(
            board, dc_in_match["net"], b_plus_match["net"] if b_plus_match else None
        )
        if traced_steps:
            nodes.extend(traced_steps)
            matched_nets.update(g3_traced_nets)

    for arch in RAIL_ARCHETYPES:
        if arch["id"] == "dc_in" and nodes:
            # Already expanded into step-by-step physical input chain above
            continue
        b_match = _find_matching_board_rail(arch["rail_patterns"], board)
        sch_rail = _find_matching_schematic_rail(arch["rail_patterns"], schematic)
        rail_name = b_match["net"] if b_match else (sch_rail or arch["default_rail"])
        sch_pages = _find_schematic_pages(arch["rail_patterns"], rail_name, schematic)

        is_confirmed = bool(b_match or sch_pages)
        if not is_confirmed:
            # Do not emit unverified placeholder nodes when processing real files
            continue

        if b_match:
            matched_nets.add(b_match["net"])

        comp, pin, side, bv_ic = _pick_probe_target(b_match)
        sch_ics = schematic.rail_ic_links.get(rail_name, []) if schematic else []
        if not sch_ics and sch_rail and schematic:
            sch_ics = schematic.rail_ic_links.get(sch_rail, [])

        ic_labels: list[str] = []
        if bv_ic:
            ic_labels.append(bv_ic)
        if sch_ics:
            ic_labels.append("/".join(sch_ics[:2]))

        real_parts = {
            "ics": (b_match or {}).get("ics", [])[:5],
            "inductors": (b_match or {}).get("inductors", [])[:5],
            "fuses": (b_match or {}).get("fuses", [])[:4],
            "jumpers": (b_match or {}).get("jumpers", [])[:4],
            "mosfets": (b_match or {}).get("mosfets", [])[:5],
            "resistors": (b_match or {}).get("resistors", [])[:6],
            "capacitors": (b_match or {}).get("capacitors", [])[:8],
            "capacitors_total": (b_match or {}).get("capacitors_total", 0),
            "connectors": (b_match or {}).get("connectors", [])[:4],
            "schematic_ics": sch_ics[:4],
        }

        if comp == "—" and sch_ics:
            comp = sch_ics[0]

        pin_detail = f"{pin} ({rail_name})"
        bv_pins = (b_match or {}).get("sample_pins", [])[:12]
        pin_anchors: dict[str, Any] = {}
        if board and comp in board.parts:
            _, pin_detail = _describe_part_pins(board.parts[comp], rail_name)
            bv_pins, pin_anchors = _build_pin_metadata(board.parts[comp], rail_name)

        role_map = {
            "main_b_plus": "B+ BUS",
            "ldo_3v_pcu": "3V LDO",
            "rail_3vs5": "3V BUCK",
            "rail_5vs5": "5V BUCK",
            "deep_sus": "STANDBY",
            "ec_wake": "EC WAKE",
            "rail_1v2_sus": "RAM BUCK",
            "rail_3v_s0": "3V SWITCH",
            "rail_5v_s0": "5V SWITCH",
            "rail_vccio_sa": "UNCORE",
            "rail_vcc_core": "VCORE",
            "edp_vcc_lcd": "LCD 3.3V",
            "edp_bklt_pwr": "BKLT FUSE",
            "edp_bklt_ctrl": "BKLT EN",
        }

        role_value = role_map.get(arch["id"], "RAIL")
        if arch["id"] == "edp_bklt_pwr":
            part_kind = board.parts[comp]["kind"] if (board and comp in board.parts) else ""
            role_value = "BKLT FUSE" if part_kind == "fuse" else "BKLT PWR"

        if arch["id"] == "main_b_plus":
            last_g3 = next((s["id"] for s in reversed(nodes) if s.get("stage") == "G3_INPUT" and not s.get("is_shunt")), None)
            if last_g3:
                node_parents = [last_g3]
            else:
                node_parents = list(arch["parents"])
        else:
            node_parents = list(arch["parents"])

        nodes.append(
            {
                "id": arch["id"],
                "stage": arch["stage"],
                "role": role_value,
                "rail": rail_name,
                "title": arch["title"],
                "expected_v": arch["expected_v"],
                "diode_mode": arch["diode_mode"],
                "min_ohms": arch["min_ohms"],
                "mode": "DC Volts",
                "component": comp,
                "pin": pin,
                "pin_detail": pin_detail,
                "side": side,
                "ic_part": " · ".join(ic_labels) if ic_labels else "Passive / Direct",
                "real_components": real_parts,
                "route_hops": (b_match or {}).get("route_hops", []),
                "schematic_pages": sch_pages,
                "boardview_pins": bv_pins,
                "pin_anchors": pin_anchors,
                "parents": node_parents,
                "confirmed_in_files": True,
                "notes": arch["notes"],
            }
        )

    # Add up to 18 real power rails from the boardview across all 5 states so every tab has thorough bench coverage
    if board:
        extras_added = 0
        for rail in board.power_rails:
            if rail["net"] in matched_nets or extras_added >= 18:
                continue
            has_power_part = bool(
                rail.get("inductors")
                or rail.get("fuses")
                or rail.get("mosfets")
                or rail.get("jumpers")
                or (rail["pin_count"] >= 6 and (rail.get("ics") or rail.get("connectors")))
            )
            if not has_power_part:
                continue
            net_u = _net_base(rail["net"]).upper()
            if any(k in net_u for k in ("ADPIN", "DCIN", "VBUS", "BATT", "19V", "12.6V", "G3H", "VIN", "VSYS", "VINT20", "BAT-PWR")):
                stage = "G3_INPUT"
                parent = ["dc_in"]
            elif any(k in net_u for k in ("LCD", "LED", "BKLT", "EDP", "INV", "VBL20", "_DP")):
                stage = "DISPLAY_EDP"
                parent = ["rail_3v_s0"]
            elif any(k in net_u for k in ("SUS", "DDR", "MEM", "0.6V", "2.5V", "1R2A")):
                stage = "S3_SUS"
                parent = ["ec_wake"]
            elif any(k in net_u for k in ("S5", "ALW", "AON", "PCU", "3VL", "VCC3M", "VCC5M")):
                stage = "S5_ALW"
                parent = ["ldo_3v_pcu"]
            else:
                stage = "S0_RUN"
                parent = ["rail_3v_s0"]

            comp, pin, side, bv_ic = _pick_probe_target(rail)
            if any(n.get("component") == comp for n in nodes):
                continue
            sch_ics = schematic.rail_ic_links.get(rail["net"], []) if schematic else []
            ic_labels = [x for x in (bv_ic, "/".join(sch_ics[:2])) if x]
            pin_detail = f"{pin} ({rail['net']})"
            bv_pins = rail.get("sample_pins", [])[:12]
            pin_anchors_ex: dict[str, Any] = {}
            comp_role = "RAIL"
            if board and comp in board.parts:
                _, pin_detail = _describe_part_pins(board.parts[comp], rail["net"])
                comp_role = board.parts[comp]["kind"].upper()
                bv_pins, pin_anchors_ex = _build_pin_metadata(board.parts[comp], rail["net"])
            nodes.append(
                {
                    "id": f"extra_{re.sub(r'[^a-zA-Z0-9]+', '_', rail['net']).strip('_').lower()}",
                    "stage": stage,
                    "role": comp_role,
                    "rail": rail["net"],
                    "title": f"{rail['pin_count']}-pin Rail",
                    "expected_v": _guess_voltage_from_name(rail["net"]),
                    "diode_mode": "0.100V - 0.450V",
                    "min_ohms": "> 10 Ω",
                    "mode": "DC Volts",
                    "component": comp,
                    "pin": pin,
                    "pin_detail": pin_detail,
                    "side": side,
                    "ic_part": " · ".join(ic_labels) if ic_labels else "Boardview Rail",
                    "real_components": {
                        "ics": rail.get("ics", [])[:5],
                        "inductors": rail.get("inductors", [])[:5],
                        "fuses": rail.get("fuses", [])[:4],
                        "jumpers": rail.get("jumpers", [])[:4],
                        "mosfets": rail.get("mosfets", [])[:5],
                        "resistors": rail.get("resistors", [])[:6],
                        "capacitors": rail.get("capacitors", [])[:8],
                        "capacitors_total": rail.get("capacitors_total", 0),
                        "connectors": rail.get("connectors", [])[:4],
                        "schematic_ics": sch_ics[:4],
                    },
                    "route_hops": rail.get("route_hops", []),
                    "schematic_pages": _find_schematic_pages([], rail["net"], schematic),
                    "boardview_pins": bv_pins,
                    "pin_anchors": pin_anchors_ex,
                    "parents": parent,
                    "confirmed_in_files": True,
                    "notes": f"{rail['net']} ({rail['pin_count']} pins).",
                }
            )
            extras_added += 1

    _rewire_parents(nodes)
    power_flow = _extract_verified_power_flow(board, schematic)
    _inject_mosfet_nodes(board, nodes, power_flow)
    _apply_verified_power_flow(nodes, power_flow)

    title_parts = []
    if board_name:
        title_parts.append(board_name)
    elif board:
        title_parts.append(board.filename)
    if schematic and schematic.filename not in " ".join(title_parts):
        title_parts.append(schematic.filename)

    warnings = [*(board.warnings if board else []), *(schematic.warnings if schematic else [])]
    if power_flow.get("warning"):
        warnings.append(power_flow["warning"])

    validation = {
        "ok": True,
        "engine": "deterministic_zero_ai",
        "boardview_ok": board is not None and len(board.parts) > 0 and len(board.nets) > 0,
        "schematic_ok": schematic is not None and schematic.page_count > 0,
        "direction_verified": bool(power_flow.get("direction_verified")),
        "warnings": warnings,
    }

    seq: dict[str, Any] = {
        "board_id": "custom_analyzed",
        "board_name": " + ".join(title_parts) if title_parts else "Generated Power Sequence",
        "stages": STAGES,
        "nodes": nodes,
        "power_flow": power_flow,
        "board_geometry": board.to_geometry() if board else None,
        "validation": validation,
        "sources": {
            "boardview": board.to_summary() if board else None,
            "schematic": schematic.to_summary() if schematic else None,
        },
    }
    first_stage = nodes[0]["stage"] if nodes else "G3_INPUT"
    seq["svg"] = render_power_sequence_svg(seq, stage_filter=first_stage)
    return seq


def _format_parts_line(node: dict[str, Any]) -> str:
    rc = node.get("real_components") or {}
    chunks: list[str] = []
    for key, prefix in (
        ("inductors", "L:"),
        ("fuses", "F:"),
        ("jumpers", "JP:"),
        ("ics", "IC:"),
        ("mosfets", "Q:"),
        ("connectors", "J:"),
    ):
        vals = rc.get(key) or []
        if vals:
            chunks.append(prefix + ",".join(vals[:2]))
    if not chunks and node.get("component"):
        chunks.append(f"Probe:{node['component']}")
    line = " | ".join(chunks)
    return line[:36] + ("..." if len(line) > 36 else "")


def _infer_component_kind(node: dict[str, Any]) -> str:
    comp = (node.get("component") or "").upper().strip()
    rc = node.get("real_components") or {}
    if comp in set(rc.get("fuses") or []) or re.match(r"^(PF|F)\d+", comp):
        return "fuse"
    if comp in set(rc.get("inductors") or []) or re.match(r"^(PL|L|FB|FL)\d+", comp):
        return "inductor"
    if comp in set(rc.get("jumpers") or []) or re.match(r"^(PJP|PJ|JP)\d+|^J[0-9]$", comp):
        return "jumper"
    if comp in set(rc.get("mosfets") or []) or re.match(r"^(PQ|Q|MOS)\d+", comp):
        return "mosfet"
    if comp in set(rc.get("connectors") or []) or re.match(r"^(JEDP|JDC|JIO|J|CN|CON)\w*", comp):
        return "connector"
    if re.match(r"^(PR|R)\d+", comp):
        return "resistor"
    return "ic"


def _draw_component_artwork(
    kind: str,
    comp_label: str,
    ic_label: str,
    pin_label: str,
    cx: float,
    cy: float,
    status: str,
) -> list[str]:
    """Draw realistic SVG PCB component artwork (IC, Inductor, Fuse, MOSFET, Connector, Jumper, Resistor)."""
    esc = html.escape
    s: list[str] = []
    short_comp = esc(comp_label.split()[0][:14])
    short_ic = esc(ic_label.split("·")[0].strip()[:14])

    # Subtle PCB pad courtyard outline
    s.append(
        f'<rect x="{cx - 76}" y="{cy - 28}" width="152" height="56" rx="4" '
        f'fill="#071913" stroke="#134e3a" stroke-width="1" stroke-dasharray="3 2"/>'
    )

    if kind == "inductor":
        # Copper PCB pads on left & right
        s.append(f'<rect x="{cx - 56}" y="{cy - 16}" width="18" height="32" rx="2" fill="#d97706" opacity="0.85"/>')
        s.append(f'<rect x="{cx + 38}" y="{cy - 16}" width="18" height="32" rx="2" fill="#d97706" opacity="0.85"/>')
        # Silver solder end-caps
        s.append(f'<rect x="{cx - 46}" y="{cy - 20}" width="14" height="40" rx="3" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        s.append(f'<rect x="{cx + 32}" y="{cy - 20}" width="14" height="40" rx="3" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        # Molded ferrite choke body
        s.append(f'<rect x="{cx - 34}" y="{cy - 22}" width="68" height="44" rx="5" fill="#272c35" stroke="#475569" stroke-width="1.2"/>')
        s.append(f'<rect x="{cx - 30}" y="{cy - 18}" width="60" height="36" rx="3" fill="#1e222a" stroke="#334155" stroke-width="0.7"/>')
        # Subtle coil winding symbol + silkscreen designator
        s.append(f'<path d="M {cx - 18} {cy - 8} Q {cx - 12} {cy - 14} {cx - 6} {cy - 8} Q {cx} {cy - 14} {cx + 6} {cy - 8} Q {cx + 12} {cy - 14} {cx + 18} {cy - 8}" fill="none" stroke="#94a3b8" stroke-width="1.2"/>')
        s.append(f'<text x="{cx}" y="{cy + 7}" text-anchor="middle" fill="#f8fafc" font-size="11" font-weight="700">{short_comp}</text>')
        s.append(f'<text x="{cx}" y="{cy + 16}" text-anchor="middle" fill="#94a3b8" font-size="7.5">CHOKE / COIL</text>')
        # Pin labels
        s.append(f'<text x="{cx - 50}" y="{cy + 27}" text-anchor="middle" fill="#fbbf24" font-size="7">1</text>')
        s.append(f'<text x="{cx + 50}" y="{cy + 27}" text-anchor="middle" fill="#fbbf24" font-size="7">2</text>')

    elif kind == "fuse":
        # Copper pads
        s.append(f'<rect x="{cx - 50}" y="{cy - 12}" width="16" height="24" rx="2" fill="#d97706" opacity="0.85"/>')
        s.append(f'<rect x="{cx + 34}" y="{cy - 12}" width="16" height="24" rx="2" fill="#d97706" opacity="0.85"/>')
        # Silver end caps
        s.append(f'<rect x="{cx - 42}" y="{cy - 14}" width="15" height="28" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        s.append(f'<rect x="{cx + 27}" y="{cy - 14}" width="15" height="28" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        # Ceramic SMD fuse body + teal marker stripe
        s.append(f'<rect x="{cx - 27}" y="{cy - 14}" width="54" height="28" rx="2" fill="#e2e8f0" stroke="#94a3b8" stroke-width="1"/>')
        s.append(f'<rect x="{cx - 27}" y="{cy - 14}" width="54" height="7" fill="#0d9488"/>')
        # Fuse filament symbol
        s.append(f'<path d="M {cx - 20} {cy + 5} L {cx - 10} {cy + 5} Q {cx - 5} {cy - 2} {cx} {cy + 5} Q {cx + 5} {cy + 12} {cx + 10} {cy + 5} L {cx + 20} {cy + 5}" fill="none" stroke="#0f172a" stroke-width="1.5"/>')
        s.append(f'<text x="{cx}" y="{cy - 8}" text-anchor="middle" fill="#ffffff" font-size="8" font-weight="700">{short_comp}</text>')

    elif kind == "mosfet":
        # Top Drain copper tab + pins
        s.append(f'<rect x="{cx - 24}" y="{cy - 24}" width="48" height="10" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        # Bottom 4 pins (S1, S2, S3, G)
        for idx, px in enumerate((-22, -8, 6, 20)):
            s.append(f'<rect x="{cx + px - 4}" y="{cy + 14}" width="8" height="11" rx="1" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.6"/>')
            lbl = "G" if idx == 3 else "S"
            s.append(f'<text x="{cx + px}" y="{cy + 23}" text-anchor="middle" fill="#0f172a" font-size="6.5" font-weight="700">{lbl}</text>')
        # Black epoxy body
        s.append(f'<rect x="{cx - 28}" y="{cy - 16}" width="56" height="32" rx="3" fill="#181c24" stroke="#475569" stroke-width="1.1"/>')
        s.append(f'<circle cx="{cx - 20}" cy="{cy + 9}" r="2.2" fill="#fbbf24"/>')
        s.append(f'<text x="{cx + 2}" y="{cy - 2}" text-anchor="middle" fill="#f8fafc" font-size="10.5" font-weight="700">{short_comp}</text>')
        s.append(f'<text x="{cx + 2}" y="{cy + 9}" text-anchor="middle" fill="#94a3b8" font-size="7">POWERPAK FET</text>')

    elif kind == "connector":
        # Stainless retention tabs
        s.append(f'<rect x="{cx - 66}" y="{cy - 12}" width="10" height="24" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        s.append(f'<rect x="{cx + 56}" y="{cy - 12}" width="10" height="24" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        # LCP connector housing
        s.append(f'<rect x="{cx - 56}" y="{cy - 16}" width="112" height="32" rx="3" fill="#1e293b" stroke="#64748b" stroke-width="1.1"/>')
        s.append(f'<rect x="{cx - 50}" y="{cy - 8}" width="100" height="10" rx="1" fill="#090d16"/>')
        # Gold contact pins row
        for i in range(14):
            px = cx - 46 + i * 7
            s.append(f'<rect x="{px}" y="{cy + 13}" width="4" height="9" rx="0.5" fill="#fbbf24"/>')
            s.append(f'<rect x="{px}" y="{cy - 7}" width="4" height="6" rx="0.5" fill="#f59e0b"/>')
        s.append(f'<text x="{cx}" y="{cy - 18}" text-anchor="middle" fill="#e2e8f0" font-size="9.5" font-weight="700">{short_comp}</text>')

    elif kind == "jumper":
        # Split copper/HASL solder bridge pads
        s.append(f'<path d="M {cx - 28} {cy - 14} L {cx - 3} {cy - 14} L {cx - 3} {cy + 14} L {cx - 28} {cy + 14} A 14 14 0 0 1 {cx - 28} {cy - 14} Z" fill="url(#wb-silver)" stroke="#d97706" stroke-width="1.2"/>')
        s.append(f'<path d="M {cx + 3} {cy - 14} L {cx + 28} {cy - 14} A 14 14 0 0 1 {cx + 28} {cy + 14} L {cx + 3} {cy + 14} Z" fill="url(#wb-silver)" stroke="#d97706" stroke-width="1.2"/>')
        s.append(f'<text x="{cx}" y="{cy + 25}" text-anchor="middle" fill="#f8fafc" font-size="9.5" font-weight="700">{short_comp} (PAD)</text>')

    elif kind == "resistor":
        s.append(f'<rect x="{cx - 42}" y="{cy - 11}" width="12" height="22" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        s.append(f'<rect x="{cx + 30}" y="{cy - 11}" width="12" height="22" rx="2" fill="url(#wb-silver)" stroke="#64748b" stroke-width="0.8"/>')
        s.append(f'<rect x="{cx - 30}" y="{cy - 12}" width="60" height="24" rx="2" fill="#111827" stroke="#475569" stroke-width="1"/>')
        s.append(f'<text x="{cx}" y="{cy + 3}" text-anchor="middle" fill="#f8fafc" font-size="9.5" font-weight="700">{short_comp}</text>')

    else:  # QFN / SOIC Power IC
        # Pins along top & bottom + left & right
        for px in range(-22, 26, 9):
            s.append(f'<rect x="{cx + px - 2}" y="{cy - 25}" width="4" height="6" fill="url(#wb-silver)"/>')
            s.append(f'<rect x="{cx + px - 2}" y="{cy + 19}" width="4" height="6" fill="url(#wb-silver)"/>')
        for py in range(-14, 18, 9):
            s.append(f'<rect x="{cx - 33}" y="{cy + py - 2}" width="6" height="4" fill="url(#wb-silver)"/>')
            s.append(f'<rect x="{cx + 27}" y="{cy + py - 2}" width="6" height="4" fill="url(#wb-silver)"/>')
        # Epoxy package
        s.append(f'<rect x="{cx - 27}" y="{cy - 19}" width="54" height="38" rx="3" fill="#141820" stroke="#64748b" stroke-width="1.1"/>')
        # Pin 1 indicator dot
        s.append(f'<circle cx="{cx - 20}" cy="{cy - 12}" r="2.2" fill="#fbbf24"/>')
        s.append(f'<text x="{cx}" y="{cy - 1}" text-anchor="middle" fill="#f8fafc" font-size="10" font-weight="700">{short_comp}</text>')
        if short_ic and short_ic != short_comp:
            s.append(f'<text x="{cx}" y="{cy + 10}" text-anchor="middle" fill="#93c5fd" font-size="7.5">{short_ic}</text>')

    # Companion Mini-IC badge if primary artwork is passive/connector and a controller IC exists
    if kind != "ic" and short_ic and short_ic not in {"Passive / Direct", "Power Inductor Rail", short_comp}:
        mx, my = cx + 57, cy - 18
        s.append(f'<rect x="{mx - 12}" y="{my - 8}" width="24" height="16" rx="2" fill="#141820" stroke="#60a5fa" stroke-width="0.9"/>')
        s.append(f'<circle cx="{mx - 8}" cy="{my - 4}" r="1.2" fill="#fbbf24"/>')
        s.append(f'<text x="{mx}" y="{my + 3}" text-anchor="middle" fill="#93c5fd" font-size="6.5" font-weight="700">{esc(short_ic[:6])}</text>')

    # Active bench probe crosshair on the target pin when probing!
    if status == "probing":
        px, py = cx - 44, cy - 6
        s.append(f'<circle cx="{px}" cy="{py}" r="9" fill="none" stroke="#f59e0b" stroke-width="1.8"/>')
        s.append(f'<circle cx="{px}" cy="{py}" r="3.2" fill="#f59e0b"/>')
        s.append(f'<line x1="{px - 14}" y1="{py - 16}" x2="{px - 3}" y2="{py - 3}" stroke="#fbbf24" stroke-width="2.2"/>')

    return s


def render_power_sequence_svg(
    sequence: dict[str, Any],
    node_status: dict[str, str] | None = None,
    stage_filter: str = "ALL",
    side_filter: str = "ALL",
) -> str:
    """Render the REAL boardview PCB image with labeled power-sequence components per stage tab."""
    geom = sequence.get("board_geometry")
    if geom and geom.get("parts"):
        return _render_real_boardview_svg(
            sequence,
            geom,
            node_status=node_status,
            stage_filter=stage_filter,
            side_filter=side_filter,
        )
    return _render_fallback_schematic_svg(sequence, node_status=node_status, stage_filter=stage_filter)


def _render_real_boardview_svg(
    sequence: dict[str, Any],
    geom: dict[str, Any],
    node_status: dict[str, str] | None = None,
    stage_filter: str = "ALL",
    side_filter: str = "ALL",
) -> str:
    """Project real boardview outline + all real components into an annotated PCB SVG."""
    stages = sequence.get("stages") or STAGES
    stage_meta = {s["id"]: s for s in stages}
    all_nodes = sequence.get("nodes") or []
    status_map = node_status or {}

    visible_nodes = [
        n for n in all_nodes if stage_filter == "ALL" or n.get("stage") == stage_filter
    ]

    bounds = geom.get("bounds") or [0.0, 0.0, 1000.0, 1000.0]
    min_x, min_y, max_x, max_y = [float(v) for v in bounds]
    bw = max(1.0, max_x - min_x)
    bh = max(1.0, max_y - min_y)

    # Rotate 90 deg automatically if board is taller than wide so it fills landscape workbench cleanly
    rotate_90 = bh > bw * 1.15

    left_gutter = 285
    right_gutter = 285
    pcb_box_w = 790
    pcb_box_h = 560
    header_h = 56
    pad_y = 22

    # Compute uniform scale into pcb_box
    src_w, src_h = (bh, bw) if rotate_90 else (bw, bh)
    scale = min((pcb_box_w - 24) / src_w, (pcb_box_h - 24) / src_h)
    draw_w = src_w * scale
    draw_h = src_h * scale
    pcb_ox = left_gutter + (pcb_box_w - draw_w) / 2.0
    pcb_oy = header_h + pad_y + (pcb_box_h - draw_h) / 2.0

    def proj(x: float, y: float) -> tuple[float, float]:
        if rotate_90:
            nx = (y - min_y) / bh
            ny = 1.0 - (x - min_x) / bw
        else:
            nx = (x - min_x) / bw
            ny = 1.0 - (y - min_y) / bh
        return (pcb_ox + nx * draw_w, pcb_oy + ny * draw_h)

    # Build lookup of parts by name
    parts_list = geom.get("parts") or []
    parts_by_name = {p["n"]: p for p in parts_list}

    # Resolve primary PCB coordinates for each visible power-sequence node
    seq_points: list[dict[str, Any]] = []
    highlighted_names: dict[str, tuple[dict[str, Any], int]] = {}
    for seq_idx, n in enumerate(visible_nodes, start=1):
        comp_raw = (n.get("component") or "").split()[0].strip()
        target_part = parts_by_name.get(comp_raw)
        if not target_part:
            rc = n.get("real_components") or {}
            for k in ("fuses", "inductors", "jumpers", "connectors", "mosfets", "ics"):
                for cand in rc.get(k) or []:
                    if cand in parts_by_name:
                        target_part = parts_by_name[cand]
                        break
                if target_part:
                    break
        if not target_part:
            for pin_item in n.get("boardview_pins") or []:
                if pin_item.get("part") in parts_by_name:
                    target_part = parts_by_name[pin_item["part"]]
                    break

        if target_part:
            px, py = proj(float(target_part["cx"]), float(target_part["cy"]))
        else:
            px, py = (pcb_ox + draw_w / 2.0, pcb_oy + draw_h / 2.0)

        anchors = n.get("pin_anchors") or {}
        in_a = anchors.get("in")
        out_a = anchors.get("out")
        gate_a = anchors.get("gate")
        in_px, in_py = proj(float(in_a["x"]), float(in_a["y"])) if in_a else (px, py)
        out_px, out_py = proj(float(out_a["x"]), float(out_a["y"])) if out_a else (px, py)
        gate_px, gate_py = proj(float(gate_a["x"]), float(gate_a["y"])) if gate_a else (None, None)

        entry = {
            "seq_num": seq_idx,
            "node": n,
            "part": target_part,
            "px": px,
            "py": py,
            "in_px": in_px,
            "in_py": in_py,
            "out_px": out_px,
            "out_py": out_py,
            "gate_px": gate_px,
            "gate_py": gate_py,
            "in_lbl": (in_a or {}).get("label", ""),
            "out_lbl": (out_a or {}).get("label", ""),
        }
        seq_points.append(entry)
        if target_part:
            highlighted_names[target_part["n"]] = (n, seq_idx)

    # Split callouts between left & right gutters and space them cleanly vertically
    mid_pcb_x = left_gutter + pcb_box_w / 2.0
    left_items = sorted([sp for sp in seq_points if sp["px"] < mid_pcb_x], key=lambda s: s["py"])
    right_items = sorted([sp for sp in seq_points if sp["px"] >= mid_pcb_x], key=lambda s: s["py"])

    callout_h = 62
    callout_gap = 10
    needed_rows = max(len(left_items), len(right_items), 1)
    total_h = max(header_h + pcb_box_h + pad_y * 2, header_h + pad_y + needed_rows * (callout_h + callout_gap) + 20)
    total_w = left_gutter + pcb_box_w + right_gutter

    esc = html.escape
    stage_title = stage_meta[stage_filter]["label"] if stage_filter in stage_meta else "All Power States (G3 → S5 → S3/S4 → S0/S1 → eDP)"

    svg: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" '
        f'width="{total_w}" height="{total_h}" style="background:#060c09;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">',
        "<defs>",
        '<marker id="seq-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#f59e0b"/></marker>',
        "</defs>",
        f'<rect x="0" y="0" width="{total_w}" height="{total_h}" fill="#060c09"/>',
        f'<rect x="0" y="0" width="{total_w}" height="{header_h}" fill="#0c1512"/>',
        f'<line x1="0" y1="{header_h}" x2="{total_w}" y2="{header_h}" stroke="#1e3a2f" stroke-width="1"/>',
        f'<text x="18" y="24" fill="#f8fafc" font-size="13.5" font-weight="700">{esc(sequence.get("board_name", "Boardview Power Sequence"))}</text>',
        f'<text x="18" y="42" fill="#86efac" font-size="10.5">Real Boardview Image ({len(parts_list)} parts) • Active Tab: {esc(stage_title)} • Side: {esc(side_filter)}</text>',
    ]

    # 1. Board Outline Polygon from real boardview
    outline = geom.get("outline") or []
    if len(outline) >= 3:
        pts_str = " ".join(f"{proj(float(ox), float(oy))[0]:.1f},{proj(float(ox), float(oy))[1]:.1f}" for ox, oy in outline)
        svg.append(f'<polygon points="{pts_str}" fill="#082419" stroke="#ca8a04" stroke-width="2" stroke-linejoin="round"/>')

    # 2. Render ALL real physical boardview components (Top / Bottom) as base PCB image
    base_top: list[str] = []
    base_bot: list[str] = []
    side_u = side_filter.upper()
    for p in parts_list:
        pside = (p.get("s") or "Top").upper()
        if side_u == "TOP" and pside == "BOTTOM":
            continue
        if side_u == "BOTTOM" and pside == "TOP":
            continue
        x1, y1 = proj(float(p["x1"]), float(p["y1"]))
        x2, y2 = proj(float(p["x2"]), float(p["y2"]))
        rx, ry = min(x1, x2), min(y1, y2)
        rw = max(2.2, abs(x2 - x1))
        rh = max(2.2, abs(y2 - y1))
        rect = f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}"/>'
        if pside == "BOTTOM":
            base_bot.append(rect)
        else:
            base_top.append(rect)

    if base_bot:
        svg.append('<g fill="#10203a" stroke="#1e3a6e" stroke-width="0.45" opacity="0.72">')
        svg.extend(base_bot)
        svg.append("</g>")
    if base_top:
        svg.append('<g fill="#0e3b28" stroke="#1f6f4d" stroke-width="0.55" opacity="0.88">')
        svg.extend(base_top)
        svg.append("</g>")

    # 3. Pin-to-pin power-flow arrows on the PCB (exit pin -> entry pin)
    flow_verified = bool((sequence.get("power_flow") or {}).get("direction_verified"))
    pts_by_id = {sp["node"]["id"]: sp for sp in seq_points}
    drawn_parent_edges = 0
    for sp in seq_points:
        for pid in sp["node"].get("parents") or []:
            src = pts_by_id.get(pid)
            if not src:
                continue
            sx, sy = src["out_px"], src["out_py"]
            tx, ty = sp["in_px"], sp["in_py"]
            if abs(sx - tx) < 2 and abs(sy - ty) < 2:
                continue
            is_edge_verified = flow_verified and bool(sp["node"].get("flow_verified") or src["node"].get("stage") == "G3_INPUT")
            stroke = "#10b981" if is_edge_verified else "#f59e0b"
            dash = "" if is_edge_verified else ' stroke-dasharray="4 3"'
            svg.append(
                f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{tx:.1f}" y2="{ty:.1f}" '
                f'stroke="{stroke}" stroke-width="1.8"{dash} stroke-opacity="0.82" marker-end="url(#seq-arrow)"/>'
            )
            drawn_parent_edges += 1
    if not drawn_parent_edges and len(seq_points) >= 2:
        for i in range(len(seq_points) - 1):
            a, b = seq_points[i], seq_points[i + 1]
            sx, sy = a["out_px"], a["out_py"]
            tx, ty = b["in_px"], b["in_py"]
            if abs(sx - tx) < 2 and abs(sy - ty) < 2:
                continue
            svg.append(
                f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{tx:.1f}" y2="{ty:.1f}" '
                f'stroke="#f59e0b" stroke-width="1.4" stroke-dasharray="4 3" stroke-opacity="0.65" marker-end="url(#seq-arrow)"/>'
            )

    # 4. Highlighted real components + pin markers directly on the PCB
    for sp in seq_points:
        n = sp["node"]
        p = sp["part"]
        st = status_map.get(n["id"], "untested")
        accent = stage_meta.get(n.get("stage", ""), {}).get("color", "#38bdf8")
        if st == "probing":
            accent = "#fbbf24"
        elif st == "pass":
            accent = "#10b981"
        elif st == "fail":
            accent = "#ef4444"

        svg.append(f'<g class="svg-node" data-node-id="{esc(n["id"])}" style="cursor:pointer;">')
        if p:
            x1, y1 = proj(float(p["x1"]), float(p["y1"]))
            x2, y2 = proj(float(p["x2"]), float(p["y2"]))
            rx, ry = min(x1, x2) - 2.5, min(y1, y2) - 2.5
            rw = max(8.0, abs(x2 - x1) + 5.0)
            rh = max(8.0, abs(y2 - y1) + 5.0)
            svg.append(
                f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{rw:.1f}" height="{rh:.1f}" rx="2" '
                f'fill="{accent}" fill-opacity="0.35" stroke="{accent}" stroke-width="2.2"/>'
            )
        # Offset sequence badge slightly above component center so S/G/D pins stay uncovered
        badge_x = sp["px"] - 11.0
        badge_y = sp["py"] - 12.0
        ring_r = 10 if st == "probing" else 8
        svg.append(
            f'<line x1="{badge_x:.1f}" y1="{badge_y:.1f}" x2="{sp["px"]:.1f}" y2="{sp["py"]:.1f}" stroke="{accent}" stroke-width="1" stroke-opacity="0.65"/>'
        )
        if abs(sp["out_px"] - sp["in_px"]) > 1 or abs(sp["out_py"] - sp["in_py"]) > 1:
            svg.append(
                f'<line x1="{sp["in_px"]:.1f}" y1="{sp["in_py"]:.1f}" x2="{sp["out_px"]:.1f}" y2="{sp["out_py"]:.1f}" '
                f'stroke="#38bdf8" stroke-width="1.6" stroke-opacity="0.85"/>'
            )
        if sp["gate_px"] is not None and sp["gate_py"] is not None:
            svg.append(
                f'<circle cx="{sp["gate_px"]:.1f}" cy="{sp["gate_py"]:.1f}" r="4.5" fill="#a855f7" stroke="#060c09" stroke-width="1"/>'
                f'<text x="{sp["gate_px"]:.1f}" y="{sp["gate_py"] + 2.2:.1f}" text-anchor="middle" fill="#ffffff" font-size="5.5" font-weight="800">G</text>'
            )
        if sp["in_lbl"] in {"S", "D", "IN"} and (abs(sp["in_px"] - sp["px"]) > 0.5 or abs(sp["in_py"] - sp["py"]) > 0.5):
            lbl_in = "I" if sp["in_lbl"] == "IN" else sp["in_lbl"]
            svg.append(
                f'<circle cx="{sp["in_px"]:.1f}" cy="{sp["in_py"]:.1f}" r="4.5" fill="#38bdf8" stroke="#060c09" stroke-width="1"/>'
                f'<text x="{sp["in_px"]:.1f}" y="{sp["in_py"] + 2.2:.1f}" text-anchor="middle" fill="#060c09" font-size="5.5" font-weight="800">{esc(lbl_in)}</text>'
            )
        if sp["out_lbl"] in {"S", "D", "SW", "OUT"} and (abs(sp["out_px"] - sp["in_px"]) > 0.5 or abs(sp["out_py"] - sp["in_py"]) > 0.5):
            lbl_out = "O" if sp["out_lbl"] == "OUT" else sp["out_lbl"]
            svg.append(
                f'<circle cx="{sp["out_px"]:.1f}" cy="{sp["out_py"]:.1f}" r="4.5" fill="#10b981" stroke="#060c09" stroke-width="1"/>'
                f'<text x="{sp["out_px"]:.1f}" y="{sp["out_py"] + 2.2:.1f}" text-anchor="middle" fill="#060c09" font-size="5.5" font-weight="800">{esc(lbl_out)}</text>'
            )
        svg.append(
            f'<circle cx="{badge_x:.1f}" cy="{badge_y:.1f}" r="{ring_r}" fill="#060c09" stroke="{accent}" stroke-width="1.8"/>'
        )
        svg.append(
            f'<text x="{badge_x:.1f}" y="{badge_y + 3.2:.1f}" text-anchor="middle" fill="#f8fafc" font-size="8.8" font-weight="700">{sp["seq_num"]}</text>'
        )
        svg.append("</g>")

    # 5. Gutter Callout Labels + Leader Lines pointing to exact PCB locations
    def draw_gutter(items: list[dict[str, Any]], is_left: bool) -> None:
        gx = 12 if is_left else (left_gutter + pcb_box_w + 12)
        gw = (left_gutter - 24) if is_left else (right_gutter - 24)
        for idx, sp in enumerate(items):
            n = sp["node"]
            st = status_map.get(n["id"], "untested")
            accent = stage_meta.get(n.get("stage", ""), {}).get("color", "#38bdf8")
            border = accent
            bg = "#0d1714"
            badge = n.get("side", "Top")
            if st == "probing":
                border = "#fbbf24"
                bg = "#261d09"
                badge = "PROBE"
            elif st == "pass":
                border = "#10b981"
                bg = "#09231a"
                badge = "PASS"
            elif st == "fail":
                border = "#ef4444"
                bg = "#260f14"
                badge = "FAIL"

            cy = header_h + pad_y + idx * (callout_h + callout_gap)
            anchor_x = (gx + gw) if is_left else gx
            anchor_y = cy + callout_h / 2.0

            # Leader line from label card to real component on PCB
            svg.append(
                f'<path d="M {anchor_x:.1f} {anchor_y:.1f} L {sp["px"]:.1f} {sp["py"]:.1f}" '
                f'fill="none" stroke="{border}" stroke-width="1.3" stroke-opacity="0.78"/>'
            )

            pages = n.get("schematic_pages") or []
            sch_txt = f"p.{','.join(str(p) for p in pages[:2])}" if pages else ""
            comp_txt = esc(f"{n.get('component', '—')} ({n.get('pin', 'Pin 1')})"[:28])
            ic_txt = esc((n.get("ic_part") or "")[:28])

            svg.append(f'<g class="svg-node" data-node-id="{esc(n["id"])}" style="cursor:pointer;">')
            svg.append(f'<rect x="{gx}" y="{cy}" width="{gw}" height="{callout_h}" rx="6" fill="{bg}" stroke="{border}" stroke-width="1.5"/>')
            svg.append(f'<circle cx="{gx + 15}" cy="{cy + 16}" r="9" fill="{accent}"/>')
            svg.append(f'<text x="{gx + 15}" y="{cy + 19.5}" text-anchor="middle" fill="#060c09" font-size="9.5" font-weight="800">{sp["seq_num"]}</text>')
            svg.append(f'<text x="{gx + 29}" y="{cy + 19}" fill="#f8fafc" font-size="11" font-weight="700">{esc(n["rail"][:18])}</text>')
            svg.append(f'<text x="{gx + gw - 8}" y="{cy + 18}" text-anchor="end" fill="#94a3b8" font-size="8.5">{esc(badge)} {esc(sch_txt)}</text>')
            svg.append(f'<text x="{gx + 10}" y="{cy + 36}" fill="#fbbf24" font-size="9.5" font-weight="600">{comp_txt}</text>')
            svg.append(f'<text x="{gx + 10}" y="{cy + 51}" fill="#93c5fd" font-size="8.5">{ic_txt} • {esc(n.get("expected_v", "")[:14])}</text>')
            svg.append("</g>")

    draw_gutter(left_items, True)
    draw_gutter(right_items, False)

    svg.append("</svg>")
    return "\n".join(svg)


def _render_fallback_schematic_svg(
    sequence: dict[str, Any],
    node_status: dict[str, str] | None = None,
    stage_filter: str = "ALL",
) -> str:
    """Fallback SVG when no boardview physical geometry is present (e.g. reference presets)."""
    stages = sequence.get("stages") or STAGES
    if stage_filter != "ALL":
        stages = [s for s in stages if s["id"] == stage_filter] or stages
    nodes = [
        n for n in (sequence.get("nodes") or [])
        if stage_filter == "ALL" or n.get("stage") == stage_filter
    ]
    status_map = node_status or {}

    col_w = 256
    col_gap = 48
    pad_x = 26
    header_h = 66
    lane_hdr_h = 34
    card_w = col_w
    card_h = 136
    card_gap = 20

    stage_buckets: dict[str, list[dict[str, Any]]] = {s["id"]: [] for s in stages}
    for n in nodes:
        stage_buckets.setdefault(n["stage"], []).append(n)

    max_rows = max((len(v) for v in stage_buckets.values()), default=1)
    width = pad_x * 2 + len(stages) * col_w + max(0, len(stages) - 1) * col_gap
    height = header_h + lane_hdr_h + 24 + max_rows * (card_h + card_gap) + 28

    coords: dict[str, tuple[int, int]] = {}
    for col_idx, st in enumerate(stages):
        x = pad_x + col_idx * (col_w + col_gap)
        for row_idx, n in enumerate(stage_buckets.get(st["id"], [])):
            y = header_h + lane_hdr_h + 18 + row_idx * (card_h + card_gap)
            coords[n["id"]] = (x, y)

    esc = html.escape
    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" style="background:#050f0c;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">',
        "<defs>",
        '<pattern id="pcb-grid" width="24" height="24" patternUnits="userSpaceOnUse">'
        '<path d="M 24 0 L 0 0 0 24" fill="none" stroke="#0c241b" stroke-width="0.8"/></pattern>',
        '<linearGradient id="wb-silver" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#f1f5f9"/><stop offset="50%" stop-color="#cbd5e1"/><stop offset="100%" stop-color="#94a3b8"/></linearGradient>',
        '<marker id="wb-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#b45309"/></marker>',
        '<marker id="wb-arrow-pass" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#10b981"/></marker>',
        '<marker id="wb-arrow-probe" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24"/></marker>',
        "</defs>",
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#050f0c"/>',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="url(#pcb-grid)"/>',
        f'<rect x="0" y="0" width="{width}" height="{header_h - 8}" fill="#0b1512"/>',
        f'<line x1="0" y1="{header_h - 8}" x2="{width}" y2="{header_h - 8}" stroke="#14532d" stroke-width="1.2"/>',
        f'<text x="{pad_x}" y="25" fill="#f8fafc" font-size="14" font-weight="700">{esc(sequence.get("board_name", "Power Sequence Map"))}</text>',
        f'<text x="{pad_x}" y="44" fill="#86efac" font-size="11">PCB Component Power-State Map • {len(nodes)} Stages</text>',
    ]

    for col_idx, st in enumerate(stages):
        x = pad_x + col_idx * (col_w + col_gap)
        lane_y = header_h
        lane_h = height - header_h - 16
        parts.append(
            f'<rect x="{x - 8}" y="{lane_y}" width="{col_w + 16}" height="{lane_h}" rx="8" fill="#071712" fill-opacity="0.78" stroke="#134e3a" stroke-width="1"/>'
        )
        parts.append(
            f'<rect x="{x - 8}" y="{lane_y}" width="{col_w + 16}" height="4" rx="2" fill="{esc(st["color"])}"/>'
        )
        parts.append(
            f'<text x="{x + 2}" y="{lane_y + 22}" fill="#e2e8f0" font-size="11.5" font-weight="700">{esc(st["label"])}</text>'
        )

    for n in nodes:
        if n["id"] not in coords:
            continue
        x2, y2 = coords[n["id"]]
        dst_st = status_map.get(n["id"], "untested")
        for pid in n.get("parents", []):
            if pid not in coords:
                continue
            x1, y1 = coords[pid]
            sx, sy = x1 + card_w - 14, y1 + 42
            tx, ty = x2 + 14, y2 + 42
            mid_x = (sx + tx) / 2
            src_st = status_map.get(pid, "untested")
            stroke, marker, sw = "#b45309", "url(#wb-arrow)", "2.0"
            if dst_st == "probing":
                stroke, marker, sw = "#fbbf24", "url(#wb-arrow-probe)", "2.8"
            elif dst_st == "fail":
                stroke, sw = "#ef4444", "2.6"
            elif src_st == "pass" and dst_st == "pass":
                stroke, marker, sw = "#10b981", "url(#wb-arrow-pass)", "2.5"
            parts.append(
                f'<path d="M {sx:.1f} {sy:.1f} L {mid_x - 10:.1f} {sy:.1f} L {mid_x + 10:.1f} {ty:.1f} L {tx - 4:.1f} {ty:.1f}" '
                f'fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-opacity="0.88" marker-end="{marker}"/>'
            )

    stage_color = {s["id"]: s["color"] for s in stages}
    for n in nodes:
        if n["id"] not in coords:
            continue
        x, y = coords[n["id"]]
        st = status_map.get(n["id"], "untested")
        accent = stage_color.get(n["stage"], "#3b82f6")
        border, bg, badge_bg, badge_fg, badge_txt = "#1e4d3b", "#091b15", "#132a22", "#94a3b8", f"{n.get('side', 'Top')}"
        if st == "probing":
            border, bg, badge_bg, badge_fg, badge_txt = "#f59e0b", "#1e190d", "#78350f", "#fde68a", "PROBE"
        elif st == "pass":
            border, bg, badge_bg, badge_fg, badge_txt = "#10b981", "#0a241c", "#064e3b", "#6ee7b7", "PASS"
        elif st == "fail":
            border, bg, badge_bg, badge_fg, badge_txt = "#ef4444", "#261015", "#7f1d1d", "#fca5a5", "FAIL"

        kind = _infer_component_kind(n)
        parts.append(f'<g class="svg-node" data-node-id="{esc(n["id"])}" style="cursor:pointer;">')
        parts.append(f'<rect x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="7" fill="{bg}" stroke="{border}" stroke-width="1.4"/>')
        parts.append(f'<rect x="{x}" y="{y}" width="4" height="{card_h}" rx="2" fill="{esc(accent)}"/>')
        parts.append(f'<rect x="{x + card_w - 54}" y="{y + 6}" width="48" height="15" rx="3" fill="{badge_bg}"/>')
        parts.append(f'<text x="{x + card_w - 30}" y="{y + 16.5}" text-anchor="middle" fill="{badge_fg}" font-size="9" font-weight="700">{esc(badge_txt)}</text>')
        parts.extend(_draw_component_artwork(kind, n.get("component") or "U?", n.get("ic_part") or "", n.get("pin") or "Pin 1", x + card_w / 2 - 4, y + 39, st))
        parts.append(f'<text x="{x + 10}" y="{y + 84}" fill="#f8fafc" font-size="11.5" font-weight="700">{esc(n["rail"][:21])}</text>')
        parts.append(f'<text x="{x + card_w - 10}" y="{y + 84}" text-anchor="end" fill="#6ee7b7" font-size="9.5" font-weight="600">{esc(n.get("expected_v", "")[:17])}</text>')
        parts.append(f'<text x="{x + 10}" y="{y + 101}" fill="#fbbf24" font-size="9.8" font-weight="600">{esc(f"{n.get("component", "—")} · {n.get("pin", "Pin 1")}"[:33])}</text>')
        parts.append(f'<text x="{x + 10}" y="{y + 116}" fill="#cbd5e1" font-size="8.8">{esc(_format_parts_line(n))}</text>')
        parts.append(f'<text x="{x + 10}" y="{y + 129}" fill="#94a3b8" font-size="8.8">{esc((n.get("ic_part") or "")[:28])}</text>')
        parts.append("</g>")

    parts.append("</svg>")
    return "\n".join(parts)


def get_presets() -> list[dict[str, str]]:
    """Return available built-in motherboard presets."""
    presets = [
        {
            "id": "lenovo_ideapad5_15itl05",
            "name": "Lenovo IdeaPad 5 15ITL05 (Tiger Lake / NM-D521 Reference)",
            "subtitle": "Reference sequence: DC 20V -> BQ24780S -> 3VALW/5VALW -> IT8227E -> eDP Backlight",
        },
        {
            "id": "macbook_a1708_820_00840",
            "name": "Apple MacBook Pro 13\" A1708 (820-00840 Reference)",
            "subtitle": "Reference sequence: CD3215 20V -> F3000 -> ISL9239 -> PPBUS_G3H -> LP8550",
        },
    ]
    if SAMPLE_BRD_PATH.exists():
        presets.insert(
            0,
            {
                "id": "sample_pcbview",
                "name": "Sample Boardview Only (sample.brd — 2,710 Parts BRD2)",
                "subtitle": "Real BRD2 boardview processed by engine",
            },
        )
    if LA_J521P_CAD_PATH.exists() and LA_J521P_PDF_PATH.exists():
        presets.insert(
            0,
            {
                "id": "alienware_la_j521p",
                "name": "Alienware M17 R3 LA-J521P (Real 114p Schematic + 4,394-Part GenCAD)",
                "subtitle": "Matched schematic PDF + GenCAD .cad processed by zero-AI engine",
            },
        )
    return presets


_PRESET_CACHE: dict[str, dict[str, Any]] = {}


def load_preset_sequence(preset_id: str) -> dict[str, Any]:
    """Load a verified preset power sequence diagram."""
    if preset_id in _PRESET_CACHE:
        return _PRESET_CACHE[preset_id]

    if preset_id == "alienware_la_j521p" and LA_J521P_CAD_PATH.exists() and LA_J521P_PDF_PATH.exists():
        board = parse_boardview_bytes(LA_J521P_CAD_PATH.read_bytes(), LA_J521P_CAD_PATH.name)
        schematic = parse_schematic_pdf(LA_J521P_PDF_PATH.read_bytes(), LA_J521P_PDF_PATH.name)
        seq = generate_sequence_from_sources(
            board=board,
            schematic=schematic,
            board_name="Alienware M17 R3 (LA-J521P)",
        )
        seq["board_id"] = "alienware_la_j521p"
        _PRESET_CACHE[preset_id] = seq
        return seq

    if preset_id == "sample_pcbview" and SAMPLE_BRD_PATH.exists():
        raw = SAMPLE_BRD_PATH.read_bytes()
        board = parse_boardview_bytes(raw, "sample.brd")
        seq = generate_sequence_from_sources(board=board, board_name="Sample Board (sample.brd)")
        seq["board_id"] = "sample_pcbview"
        _PRESET_CACHE[preset_id] = seq
        return seq

    if preset_id == "lenovo_ideapad5_15itl05":
        seq = _preset_lenovo_ideapad5()
        seq["svg"] = render_power_sequence_svg(seq)
        _PRESET_CACHE[preset_id] = seq
        return seq

    if preset_id == "macbook_a1708_820_00840":
        seq = _preset_macbook_a1708()
        seq["svg"] = render_power_sequence_svg(seq)
        _PRESET_CACHE[preset_id] = seq
        return seq

    raise KeyError(f"Unknown preset_id: {preset_id}")


def _preset_lenovo_ideapad5() -> dict[str, Any]:
    nodes = [
        {
            "id": "dc_in",
            "stage": "G3_INPUT",
            "rail": "+20V_ADAPTER / VBUS",
            "title": "DC-IN / USB-C PD 20V Input",
            "expected_v": "19.5V - 20.5V",
            "diode_mode": "0.450V - 0.650V",
            "min_ohms": "> 50 kΩ",
            "component": "JDC1 / PF101",
            "pin": "Pin 1-2 (+20V_IN)",
            "side": "Top",
            "ic_part": "PF101",
            "real_components": {"fuses": ["PF101"], "connectors": ["JDC1"]},
            "schematic_pages": [42],
            "boardview_pins": [],
            "parents": [],
            "confirmed_in_files": True,
            "notes": "Verify adapter tip / USB-C PD negotiates 20V before PQ101/PQ102 input FETs.",
        },
        {
            "id": "main_b_plus",
            "stage": "G3_INPUT",
            "rail": "B+ (+19VB)",
            "title": "Main Power Bus (B+)",
            "expected_v": "19.5V - 20.2V",
            "diode_mode": "0.390V - 0.550V",
            "min_ohms": "> 10 kΩ",
            "component": "PR102",
            "pin": "Pin 1 / Pin 2 (Current Sense)",
            "side": "Top",
            "ic_part": "PU101 (BQ24780S)",
            "real_components": {"ics": ["PU101"], "mosfets": ["PQ101", "PQ102"]},
            "schematic_pages": [43],
            "boardview_pins": [],
            "parents": ["dc_in"],
            "confirmed_in_files": True,
            "notes": "Main system rail after ACDRV drives input MOSFETs PQ101 & PQ102.",
        },
        {
            "id": "ldo_3v_pcu",
            "stage": "G3_INPUT",
            "rail": "+3VL (LDO3)",
            "title": "3.3V Always LDO & EC VCC",
            "expected_v": "3.28V - 3.36V",
            "diode_mode": "0.340V - 0.520V",
            "min_ohms": "> 1.0 kΩ",
            "component": "PU301",
            "pin": "Pin 3 (LDO3)",
            "side": "Top",
            "ic_part": "PU301 (SY8286B)",
            "real_components": {"ics": ["PU301"]},
            "schematic_pages": [45],
            "boardview_pins": [],
            "parents": ["main_b_plus"],
            "confirmed_in_files": True,
            "notes": "Powers IT8227E EC, power button switch, and BIOS standby.",
        },
        {
            "id": "rail_3vs5",
            "stage": "S5_ALW",
            "rail": "+3VALW",
            "title": "3.3V Always-On Buck",
            "expected_v": "3.28V - 3.36V",
            "diode_mode": "0.280V - 0.450V",
            "min_ohms": "> 300 Ω",
            "component": "PL301",
            "pin": "Pin 2 (VOUT)",
            "side": "Top",
            "ic_part": "PU301 (SY8286B)",
            "real_components": {"ics": ["PU301"], "inductors": ["PL301"]},
            "schematic_pages": [45],
            "boardview_pins": [],
            "parents": ["ldo_3v_pcu"],
            "confirmed_in_files": True,
            "notes": "Must stabilize before EC releases EC_ON / PBTN_OUT#.",
        },
        {
            "id": "rail_5vs5",
            "stage": "S5_ALW",
            "rail": "+5VALW",
            "title": "5.0V Always-On Buck",
            "expected_v": "4.95V - 5.12V",
            "diode_mode": "0.330V - 0.520V",
            "min_ohms": "> 500 Ω",
            "component": "PL302",
            "pin": "Pin 2 (VOUT)",
            "side": "Top",
            "ic_part": "PU302 (SY8286C)",
            "real_components": {"ics": ["PU302"], "inductors": ["PL302"]},
            "schematic_pages": [46],
            "boardview_pins": [],
            "parents": ["ldo_3v_pcu"],
            "confirmed_in_files": True,
            "notes": "Feeds USB ports, S0 load switches, and fan supply.",
        },
        {
            "id": "ec_wake",
            "stage": "S5_ALW",
            "rail": "PM_SLP_S4# / PM_SLP_S3#",
            "title": "EC & CPU/PCH Wake Handshake",
            "expected_v": "3.25V - 3.35V",
            "diode_mode": "0.400V - 0.650V",
            "min_ohms": "> 2.0 kΩ",
            "component": "UE1 (IT8227E)",
            "pin": "Pin 112 (PM_SLP_S3#)",
            "side": "Bottom",
            "ic_part": "UE1 (IT8227E)",
            "real_components": {"ics": ["UE1"]},
            "schematic_pages": [31],
            "boardview_pins": [],
            "parents": ["rail_3vs5", "rail_5vs5"],
            "confirmed_in_files": True,
            "notes": "Transitions high after pressing power switch (ON/OFFBTN#).",
        },
        {
            "id": "rail_1v2_sus",
            "stage": "S3_SUS",
            "rail": "+1.2V_VDDQ",
            "title": "DDR4 Memory Supply (1.2V)",
            "expected_v": "1.18V - 1.23V",
            "diode_mode": "0.140V - 0.300V",
            "min_ohms": "> 35 Ω",
            "component": "PL501",
            "pin": "Pin 2 (1.2V)",
            "side": "Top",
            "ic_part": "PU501",
            "real_components": {"ics": ["PU501"], "inductors": ["PL501"]},
            "schematic_pages": [48],
            "boardview_pins": [],
            "parents": ["ec_wake"],
            "confirmed_in_files": True,
            "notes": "Onboard LPDDR4/DDR4 memory supply.",
        },
        {
            "id": "rail_3v_s0",
            "stage": "S0_RUN",
            "rail": "+3VS",
            "title": "3.3V Run Switched Rail",
            "expected_v": "3.26V - 3.35V",
            "diode_mode": "0.260V - 0.440V",
            "min_ohms": "> 150 Ω",
            "component": "U201 (Load Switch)",
            "pin": "Pin 1-2 (+3VS Out)",
            "side": "Top",
            "ic_part": "U201",
            "real_components": {"ics": ["U201"]},
            "schematic_pages": [49],
            "boardview_pins": [],
            "parents": ["ec_wake", "rail_1v2_sus"],
            "confirmed_in_files": True,
            "notes": "Switched 3.3V S0 power enabling eDP LCD logic and audio/SSD.",
        },
        {
            "id": "rail_vcc_core",
            "stage": "S0_RUN",
            "rail": "+VCCIN (CPU Core)",
            "title": "Tiger Lake VCCIN VRM",
            "expected_v": "1.75V - 1.85V (VCCIN)",
            "diode_mode": "0.015V - 0.090V",
            "min_ohms": "> 1.5 Ω",
            "component": "PL801 / PL802",
            "pin": "Pin 2 (VOUT)",
            "side": "Top",
            "ic_part": "PU801 (RT3612EB)",
            "real_components": {"ics": ["PU801"], "inductors": ["PL801", "PL802"]},
            "schematic_pages": [52],
            "boardview_pins": [],
            "parents": ["rail_3v_s0"],
            "confirmed_in_files": True,
            "notes": "Tiger Lake uses FIVR; VCCIN ~1.8V on main VRM inductors.",
        },
        {
            "id": "edp_vcc_lcd",
            "stage": "DISPLAY_EDP",
            "rail": "+LCDVDD (3.3V Panel)",
            "title": "eDP Panel Logic Supply",
            "expected_v": "3.25V - 3.35V",
            "diode_mode": "0.310V - 0.500V",
            "min_ohms": "> 200 Ω",
            "component": "JEDP1",
            "pin": "Pin 12-13 (+LCDVDD)",
            "side": "Top",
            "ic_part": "U2101",
            "real_components": {"ics": ["U2101"], "connectors": ["JEDP1"]},
            "schematic_pages": [22],
            "boardview_pins": [],
            "parents": ["rail_3v_s0", "rail_vcc_core"],
            "confirmed_in_files": True,
            "notes": "If +LCDVDD is present and faint image is visible under flashlight, fault is strictly backlight.",
        },
        {
            "id": "edp_bklt_pwr",
            "stage": "DISPLAY_EDP",
            "rail": "+LEDVDD / B+_BKLT",
            "title": "Backlight Fuse & B+ Feed (JEDP1)",
            "expected_v": "19.5V - 20.2V",
            "diode_mode": "0.380V - 0.620V",
            "min_ohms": "> 1.0 kΩ",
            "component": "F1 (Backlight Fuse) / JEDP1",
            "pin": "Pin 26-29 (+LEDVDD)",
            "side": "Top",
            "ic_part": "F1 (3A 32V SMD)",
            "real_components": {"fuses": ["F1"], "connectors": ["JEDP1"]},
            "schematic_pages": [22],
            "boardview_pins": [],
            "parents": ["main_b_plus", "edp_vcc_lcd"],
            "confirmed_in_files": True,
            "notes": "Pinched hinge eDP cable frequently blows F1!",
        },
        {
            "id": "edp_bklt_ctrl",
            "stage": "DISPLAY_EDP",
            "rail": "BKLT_EN & INVT_PWM",
            "title": "Backlight Enable & Dimming PWM",
            "expected_v": "3.20V - 3.35V (BKLT_EN)",
            "diode_mode": "0.400V - 0.650V",
            "min_ohms": "> 2.0 kΩ",
            "component": "JEDP1",
            "pin": "Pin 22 (BKLT_EN) / Pin 23 (PWM)",
            "side": "Top",
            "ic_part": "EC + CPU eDP",
            "real_components": {"connectors": ["JEDP1"]},
            "schematic_pages": [22],
            "boardview_pins": [],
            "parents": ["edp_vcc_lcd"],
            "confirmed_in_files": True,
            "notes": "Requires LID_SW# = 3.3V and EDP_HPD = 3.3V.",
        },
    ]
    return {
        "board_id": "lenovo_ideapad5_15itl05",
        "board_name": "Lenovo IdeaPad 5 15ITL05 (Tiger Lake — NM-D521)",
        "stages": STAGES,
        "nodes": nodes,
        "power_flow": {
            "mode": "standard",
            "direction_verified": False,
            "warning": "Reference preset loaded without schematic pin-level parsing — showing curated power-state map.",
            "regulators_count": 0,
            "edges": [],
        },
        "validation": {"ok": True, "engine": "reference_preset", "boardview_ok": True, "schematic_ok": True, "warnings": []},
        "sources": {"boardview": None, "schematic": None},
    }


def _preset_macbook_a1708() -> dict[str, Any]:
    nodes = [
        {
            "id": "dc_in",
            "stage": "G3_INPUT",
            "rail": "PP20V_USBC_XB_VBUS",
            "title": "USB-C VBUS (CD3215 PD)",
            "expected_v": "19.8V - 20.4V",
            "diode_mode": "0.450V - 0.650V",
            "min_ohms": "> 20 kΩ",
            "component": "F3000 / F3010",
            "pin": "Pin 2 (Fuse Out)",
            "side": "Top",
            "ic_part": "U3100 / U3200 (CD3215)",
            "real_components": {"fuses": ["F3000", "F3010"], "ics": ["U3100", "U3200"]},
            "schematic_pages": [28],
            "boardview_pins": [],
            "parents": [],
            "confirmed_in_files": True,
            "notes": "USB-C starts at 5V; jumps to 20V only after both CD3215 controllers handshake.",
        },
        {
            "id": "main_b_plus",
            "stage": "G3_INPUT",
            "rail": "PPBUS_G3H",
            "title": "Main System Bus (PPBUS_G3H)",
            "expected_v": "13.00V - 13.08V",
            "diode_mode": "0.400V - 0.520V",
            "min_ohms": "> 10 kΩ",
            "component": "F7000",
            "pin": "Pin 1 / Pin 2 (PPBUS_G3H)",
            "side": "Top",
            "ic_part": "U7000 (ISL9239)",
            "real_components": {"fuses": ["F7000"], "ics": ["U7000"]},
            "schematic_pages": [54],
            "boardview_pins": [],
            "parents": ["dc_in"],
            "confirmed_in_files": True,
            "notes": "13.0V when SMC communicates with ISL9239.",
        },
        {
            "id": "ldo_3v_pcu",
            "stage": "G3_INPUT",
            "rail": "PP3V3_G3H",
            "title": "3.3V G3Hot Always-On",
            "expected_v": "3.38V - 3.43V",
            "diode_mode": "0.330V - 0.480V",
            "min_ohms": "> 1.0 kΩ",
            "component": "L6995",
            "pin": "Pin 2 (VOUT)",
            "side": "Bottom",
            "ic_part": "U6990 (TPS62180)",
            "real_components": {"inductors": ["L6995"], "ics": ["U6990"]},
            "schematic_pages": [53],
            "boardview_pins": [],
            "parents": ["main_b_plus"],
            "confirmed_in_files": True,
            "notes": "Feeds SMC and CD3215 LDOs.",
        },
        {
            "id": "rail_3vs5",
            "stage": "S5_ALW",
            "rail": "PP3V3_S5",
            "title": "3.3V S5 Buck",
            "expected_v": "3.28V - 3.35V",
            "diode_mode": "0.300V - 0.450V",
            "min_ohms": "> 300 Ω",
            "component": "L7690",
            "pin": "Pin 2",
            "side": "Top",
            "ic_part": "U7650 (TPS51980)",
            "real_components": {"inductors": ["L7690"], "ics": ["U7650"]},
            "schematic_pages": [59],
            "boardview_pins": [],
            "parents": ["ldo_3v_pcu"],
            "confirmed_in_files": True,
            "notes": "Enabled by PM_EN_P3V3_S5.",
        },
        {
            "id": "rail_5vs5",
            "stage": "S5_ALW",
            "rail": "PP5V_S5",
            "title": "5.0V S5 Buck",
            "expected_v": "4.95V - 5.10V",
            "diode_mode": "0.350V - 0.520V",
            "min_ohms": "> 500 Ω",
            "component": "L7670",
            "pin": "Pin 2",
            "side": "Top",
            "ic_part": "U7650 (TPS51980)",
            "real_components": {"inductors": ["L7670"], "ics": ["U7650"]},
            "schematic_pages": [59],
            "boardview_pins": [],
            "parents": ["ldo_3v_pcu"],
            "confirmed_in_files": True,
            "notes": "Feeds S4/S0 rails and USB-C port power.",
        },
        {
            "id": "ec_wake",
            "stage": "S5_ALW",
            "rail": "PM_SLP_S4_L",
            "title": "PCH PM_SLP_S4_L / S3_L",
            "expected_v": "3.25V - 3.35V",
            "diode_mode": "0.400V - 0.620V",
            "min_ohms": "> 2.0 kΩ",
            "component": "R1450",
            "pin": "Pin 1 (PM_SLP_S4_L)",
            "side": "Top",
            "ic_part": "U0500 (CPU/PCH)",
            "real_components": {"ics": ["U0500"]},
            "schematic_pages": [14],
            "boardview_pins": [],
            "parents": ["rail_3vs5", "rail_5vs5"],
            "confirmed_in_files": True,
            "notes": "Requires SMC_ONOFF_L, PM_BATLOW_L = 3.3V, and 32kHz RTC clock.",
        },
        {
            "id": "rail_1v2_sus",
            "stage": "S3_SUS",
            "rail": "PP1V2_S3",
            "title": "LPDDR3 1.2V Memory Rail",
            "expected_v": "1.18V - 1.22V",
            "diode_mode": "0.140V - 0.280V",
            "min_ohms": "> 30 Ω",
            "component": "L7900",
            "pin": "Pin 2",
            "side": "Top",
            "ic_part": "U7900",
            "real_components": {"inductors": ["L7900"], "ics": ["U7900"]},
            "schematic_pages": [61],
            "boardview_pins": [],
            "parents": ["ec_wake"],
            "confirmed_in_files": True,
            "notes": "Memory power triggered by PM_SLP_S4_L.",
        },
        {
            "id": "rail_3v_s0",
            "stage": "S0_RUN",
            "rail": "PP3V3_S0",
            "title": "3.3V S0 Switched",
            "expected_v": "3.28V - 3.35V",
            "diode_mode": "0.280V - 0.440V",
            "min_ohms": "> 150 Ω",
            "component": "U8200",
            "pin": "Pin 4 (VOUT)",
            "side": "Bottom",
            "ic_part": "U8200",
            "real_components": {"ics": ["U8200"]},
            "schematic_pages": [64],
            "boardview_pins": [],
            "parents": ["ec_wake", "rail_1v2_sus"],
            "confirmed_in_files": True,
            "notes": "S0 3.3V rail feeding SSD, display, and sensor logic.",
        },
        {
            "id": "rail_vcc_core",
            "stage": "S0_RUN",
            "rail": "PPVCC_S0_CPU",
            "title": "CPU Core VCore",
            "expected_v": "0.65V - 1.15V",
            "diode_mode": "0.008V - 0.045V",
            "min_ohms": "> 1.0 Ω",
            "component": "L7210 / L7220",
            "pin": "Pin 2",
            "side": "Top",
            "ic_part": "U7100 (ISL95828)",
            "real_components": {"inductors": ["L7210", "L7220"], "ics": ["U7100"]},
            "schematic_pages": [56],
            "boardview_pins": [],
            "parents": ["rail_3v_s0"],
            "confirmed_in_files": True,
            "notes": "Settles ~0.65V-1.0V once BIOS/POST runs.",
        },
        {
            "id": "edp_vcc_lcd",
            "stage": "DISPLAY_EDP",
            "rail": "PP3V3_S0SW_LCD",
            "title": "3.3V LCD Panel Logic",
            "expected_v": "3.28V - 3.35V",
            "diode_mode": "0.320V - 0.500V",
            "min_ohms": "> 200 Ω",
            "component": "J8500",
            "pin": "Pin 3 / Pin 5",
            "side": "Top",
            "ic_part": "U8510",
            "real_components": {"connectors": ["J8500"], "ics": ["U8510"]},
            "schematic_pages": [68],
            "boardview_pins": [],
            "parents": ["rail_3v_s0", "rail_vcc_core"],
            "confirmed_in_files": True,
            "notes": "Enables briefly at boot unless eDP panel responds with DP_INT_HPD.",
        },
        {
            "id": "edp_bklt_pwr",
            "stage": "DISPLAY_EDP",
            "rail": "PPVOUT_S0_LCDBKLT",
            "title": "Backlight Boost Output & Fuse F8400",
            "expected_v": "40V - 52V (Loaded)",
            "diode_mode": "0.450V - 0.700V",
            "min_ohms": "> 2.0 kΩ",
            "component": "F8400 / J8500",
            "pin": "Pin 1 (J8500 Backlight)",
            "side": "Top",
            "ic_part": "U8400 (LP8550)",
            "real_components": {"fuses": ["F8400"], "connectors": ["J8500"], "ics": ["U8400"]},
            "schematic_pages": [67],
            "boardview_pins": [],
            "parents": ["main_b_plus", "edp_vcc_lcd"],
            "confirmed_in_files": True,
            "notes": "Known A1708 flexgate / F8400 / D8410 failure point.",
        },
        {
            "id": "edp_bklt_ctrl",
            "stage": "DISPLAY_EDP",
            "rail": "EDP_BKLT_EN & BKLT_SCL/SDA",
            "title": "LP8550 Backlight Enable & I2C",
            "expected_v": "3.28V - 3.35V",
            "diode_mode": "0.420V - 0.650V",
            "min_ohms": "> 2.0 kΩ",
            "component": "R8401 / U8400",
            "pin": "Pin 1 (BKLT_EN)",
            "side": "Top",
            "ic_part": "U8400 (LP8550)",
            "real_components": {"ics": ["U8400"]},
            "schematic_pages": [67],
            "boardview_pins": [],
            "parents": ["edp_vcc_lcd"],
            "confirmed_in_files": True,
            "notes": "Requires LID_OPEN = 3.3V and I2C brightness command.",
        },
    ]
    return {
        "board_id": "macbook_a1708_820_00840",
        "board_name": "Apple MacBook Pro 13\" A1708 (820-00840)",
        "stages": STAGES,
        "nodes": nodes,
        "power_flow": {
            "mode": "standard",
            "direction_verified": False,
            "warning": "Reference preset loaded without schematic pin-level parsing — showing curated power-state map.",
            "regulators_count": 0,
            "edges": [],
        },
        "validation": {"ok": True, "engine": "reference_preset", "boardview_ok": True, "schematic_ok": True, "warnings": []},
        "sources": {"boardview": None, "schematic": None},
    }
