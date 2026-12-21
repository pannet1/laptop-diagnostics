"""Interactive Bench Technician Engine (Step 2).

Walks the user through a generated PowerSequenceGraph strictly ONE measurement at a time:
  - Component designator
  - Exact pin / test point
  - Multimeter mode (DC Volts, Diode Mode, Continuity / Ohms)
Waits for the user to report the reading before computing and returning the next single step
or final root-cause diagnosis.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any


FAULT_PROFILES = [
    {"id": "no_power", "label": "No Power / Dead (0.00A on Bench PSU)"},
    {"id": "no_backlight", "label": "No Backlight / Faint Image Under Flashlight"},
    {"id": "no_display", "label": "Powers On / Fan Spins / No Display"},
    {"id": "short_main_rail", "label": "PSU Trips / Over-Current Short on Main Rail"},
    {"id": "power_loop", "label": "Power Cycles / Loops Every Few Seconds"},
]


def _classify_fault_text(fault_text: str) -> str:
    low = fault_text.lower().strip()
    if low in {p["id"] for p in FAULT_PROFILES}:
        return low
    if any(k in low for k in ("backlight", "bklt", "dim", "faint", "dark screen", "led+", "edp", "hinge")):
        return "no_backlight"
    if any(k in low for k in ("short", "overcurrent", "over-current", "trips", "cc mode", "hot", "spark")):
        return "short_main_rail"
    if any(k in low for k in ("loop", "cycle", "restart", "blink", "reboots", "drops")):
        return "power_loop"
    if any(k in low for k in ("no display", "fan spin", "no post", "black screen", "caps lock")):
        return "no_display"
    return "no_power"


def _parse_numeric_reading(raw: str) -> tuple[float | None, str]:
    """Extract numeric value normalized to Volts or Ohms, plus raw classification."""
    text = raw.strip()
    low = text.lower()
    if any(k in low for k in ("ol", "open", "infinite", "inf", "blown", "break")):
        return (None, "open")
    if any(k in low for k in ("short", "beep", "dead short", "0.000", "gnd")):
        # Note: if user explicitly wrote a number like 0.42V, check number first unless "short"/"beep"
        if "short" in low or "beep" in low:
            return (0.0, "short")
    if any(k in low for k in ("ok", "good", "pass", "normal", "present")):
        return (None, "pass_manual")
    if any(k in low for k in ("missing", "absent", "fail", "bad", "none", "dead")):
        return (0.0, "zero")

    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(mv|v|kohm|kω|k|mohm|mω|ohm|ω|r)?", low)
    if not m:
        return (None, "unknown")

    val = float(m.group(1))
    unit = m.group(2) or ""
    if unit == "mv":
        val = val / 1000.0
    elif unit in {"k", "kohm", "kω"}:
        val = val * 1000.0
    elif unit in {"mohm", "mω"}:
        val = val * 1_000_000.0
    return (val, "numeric")


def _parse_expected_voltage_range(expected_v: str) -> tuple[float, float]:
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", expected_v)]
    if len(nums) >= 2:
        lo, hi = min(nums[0], nums[1]), max(nums[0], nums[1])
        return (lo * 0.85, hi * 1.15)
    if len(nums) == 1:
        v = nums[0]
        return (v * 0.82, v * 1.18)
    return (0.5, 25.0)


@dataclass
class DiagnosticStep:
    step_id: str
    node_id: str
    rail: str
    component: str
    pin: str
    side: str
    multimeter_mode: str
    safety_note: str
    instruction: str
    expected_summary: str
    eval_kind: str  # "dc_voltage", "diode_not_short", "continuity_fuse", "resistance_min"
    min_val: float = 0.0
    max_val: float = 999.0


@dataclass
class DiagnosticSession:
    session_id: str
    fault_raw: str
    fault_kind: str
    sequence: dict[str, Any]
    nodes_by_id: dict[str, dict[str, Any]]
    node_status: dict[str, str] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    queue: list[DiagnosticStep] = field(default_factory=list)
    current_step: DiagnosticStep | None = None
    completed: bool = False
    diagnosis: dict[str, Any] | None = None

    def _node(self, node_id: str) -> dict[str, Any]:
        if node_id in self.nodes_by_id:
            return self.nodes_by_id[node_id]
        # Fallback if a custom sequence omitted a specific archetype id
        for n in self.sequence.get("nodes", []):
            if node_id in n["id"]:
                return n
        return {
            "id": node_id,
            "rail": node_id.upper(),
            "component": "See Boardview",
            "pin": "Pin 1",
            "side": "Top",
            "expected_v": "3.3V",
            "diode_mode": "0.350V",
            "min_ohms": "> 100 Ω",
        }

    def make_step(
        self,
        node_id: str,
        eval_kind: str,
        *,
        step_id: str | None = None,
        component_override: str | None = None,
        pin_override: str | None = None,
        mode_override: str | None = None,
        safety_note: str = "Charger connected, board on insulated mat.",
        instruction: str = "",
        expected_override: str | None = None,
        min_val: float | None = None,
        max_val: float | None = None,
    ) -> DiagnosticStep:
        node = self._node(node_id)
        comp = component_override or node.get("component", "See Boardview")
        pin = pin_override or node.get("pin", "Pin 1")
        side = node.get("side", "Top")

        if eval_kind == "dc_voltage":
            mode = mode_override or "DC Volts (20V/60V range) — Black probe on GND, Red probe on pin"
            lo, hi = _parse_expected_voltage_range(node.get("expected_v", "3.3V"))
            exp_txt = expected_override or node.get("expected_v", "3.3V")
        elif eval_kind == "diode_not_short":
            mode = mode_override or "Diode Mode — POWER OFF! Red probe on GND, Black probe on pin"
            safety_note = "UNPLUG CHARGER & DISCONNECT BATTERY before probing in Diode Mode."
            lo, hi = (0.040, 2.500)
            exp_txt = expected_override or node.get("diode_mode", "> 0.100V (Not Shorted)")
        elif eval_kind == "continuity_fuse":
            mode = mode_override or "Continuity / Ohms (Ω) — POWER OFF! Probes across fuse pins"
            safety_note = "UNPLUG CHARGER & DISCONNECT BATTERY before checking fuse continuity."
            lo, hi = (0.0, 3.0)
            exp_txt = expected_override or "< 2.0 Ω (Beep / Intact Fuse)"
        else:
            mode = mode_override or "Resistance (Ohms to GND) — POWER OFF! Black probe on GND"
            safety_note = "UNPLUG CHARGER & DISCONNECT BATTERY before measuring resistance."
            lo, hi = (20.0, 10_000_000.0)
            exp_txt = expected_override or node.get("min_ohms", "> 50 Ω")

        if min_val is not None:
            lo = min_val
        if max_val is not None:
            hi = max_val

        return DiagnosticStep(
            step_id=step_id or f"{node_id}_{eval_kind}",
            node_id=node["id"],
            rail=node.get("rail", node_id),
            component=comp,
            pin=pin,
            side=side,
            multimeter_mode=mode,
            safety_note=safety_note,
            instruction=instruction or f"Probe {node.get('rail', node_id)} at {comp} ({pin}).",
            expected_summary=exp_txt,
            eval_kind=eval_kind,
            min_val=lo,
            max_val=hi,
        )

    def public_state(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "fault": self.fault_raw,
            "fault_kind": self.fault_kind,
            "completed": self.completed,
            "node_status": self.node_status,
            "step_number": len(self.history) + (0 if self.completed else 1),
            "current_measurement": (
                {
                    "step_id": self.current_step.step_id,
                    "node_id": self.current_step.node_id,
                    "rail": self.current_step.rail,
                    "component": self.current_step.component,
                    "pin": self.current_step.pin,
                    "side": self.current_step.side,
                    "multimeter_mode": self.current_step.multimeter_mode,
                    "safety_note": self.current_step.safety_note,
                    "instruction": self.current_step.instruction,
                    "expected_reference": self.current_step.expected_summary,
                }
                if self.current_step and not self.completed
                else None
            ),
            "history": self.history,
            "diagnosis": self.diagnosis,
        }


class BenchDiagnosticEngine:
    """In-memory manager of active single-step bench walkthrough sessions."""

    def __init__(self) -> None:
        self.sessions: dict[str, DiagnosticSession] = {}

    def start_session(self, sequence: dict[str, Any], fault_text: str) -> DiagnosticSession:
        fault_kind = _classify_fault_text(fault_text)
        nodes = sequence.get("nodes", [])
        nodes_by_id = {n["id"]: n for n in nodes}
        node_status = {n["id"]: "untested" for n in nodes}

        sess = DiagnosticSession(
            session_id=uuid.uuid4().hex[:12],
            fault_raw=fault_text.strip() or fault_kind,
            fault_kind=fault_kind,
            sequence=sequence,
            nodes_by_id=nodes_by_id,
            node_status=node_status,
        )

        # Build initial deterministic queue starting from the Power Adapter (except Power-OFF short checks)
        def add_if_present(node_id: str, eval_kind: str, *, step_id: str, instruction: str = "") -> None:
            if node_id in nodes_by_id:
                sess.queue.append(
                    sess.make_step(node_id, eval_kind, step_id=step_id, instruction=instruction)
                )

        def add_adapter_to_s5_chain() -> None:
            add_if_present(
                "dc_in",
                "dc_voltage",
                step_id="np_dcin",
                instruction="Connect power adapter. Step 1 always verifies Adapter DC-IN / VBUS input voltage first.",
            )
            add_if_present(
                "main_b_plus",
                "dc_voltage",
                step_id="np_bplus",
                instruction="Verify Main System Rail (B+ / +VIN) after input isolation MOSFETs.",
            )
            add_if_present("ldo_3v_pcu", "dc_voltage", step_id="np_3vldo")
            add_if_present("rail_3vs5", "dc_voltage", step_id="np_3vs5")
            add_if_present("rail_5vs5", "dc_voltage", step_id="np_5vs5")

        if fault_kind == "short_main_rail":
            add_if_present(
                "main_b_plus",
                "diode_not_short",
                step_id="short_bplus_diode",
                instruction="Measure Diode Mode to GND on Main B+ / +VIN rail before applying power.",
            )
            add_if_present(
                "dc_in",
                "diode_not_short",
                step_id="short_dcin_diode",
                instruction="Check Diode Mode to GND at Adapter / USB-C input rail.",
            )
            add_if_present(
                "rail_3vs5",
                "diode_not_short",
                step_id="short_3vs5_diode",
                instruction="Check Diode Mode to GND on 3.3V S5 coil to verify no high-side FET short.",
            )
            add_if_present(
                "rail_5vs5",
                "diode_not_short",
                step_id="short_5vs5_diode",
                instruction="Check Diode Mode to GND on 5.0V S5 coil.",
            )
        elif fault_kind == "no_backlight":
            add_adapter_to_s5_chain()
            add_if_present("ec_wake", "dc_voltage", step_id="bl_ec_wake")
            add_if_present("rail_3v_s0", "dc_voltage", step_id="bl_3vs0")
            add_if_present(
                "edp_vcc_lcd",
                "dc_voltage",
                step_id="bl_check_lcdvdd",
                instruction="Power laptop ON (faint image test). Check 3.3V LCD panel logic supply.",
            )
            add_if_present(
                "edp_bklt_pwr",
                "dc_voltage",
                step_id="bl_check_led_plus",
                instruction="Power laptop ON with LCD connected. Measure Backlight Output / LED+ at eDP connector.",
            )
            add_if_present(
                "edp_bklt_ctrl",
                "dc_voltage",
                step_id="bl_check_enable",
                instruction="Power laptop ON with LCD connected. Measure Backlight Enable (BKLT_EN).",
            )
        elif fault_kind == "no_display":
            add_adapter_to_s5_chain()
            add_if_present("ec_wake", "dc_voltage", step_id="nd_wake")
            add_if_present("rail_1v2_sus", "dc_voltage", step_id="nd_ram")
            add_if_present("rail_3v_s0", "dc_voltage", step_id="nd_3vs0")
            add_if_present("rail_vccio_sa", "dc_voltage", step_id="nd_vccio")
            add_if_present("rail_vcc_core", "dc_voltage", step_id="nd_vcore")
            add_if_present("edp_vcc_lcd", "dc_voltage", step_id="nd_lcdvdd")
        elif fault_kind == "power_loop":
            add_adapter_to_s5_chain()
            add_if_present("ec_wake", "dc_voltage", step_id="loop_slp")
            add_if_present("rail_1v2_sus", "dc_voltage", step_id="loop_dram")
            add_if_present("rail_3v_s0", "dc_voltage", step_id="loop_3vs0")
            add_if_present("rail_vcc_core", "dc_voltage", step_id="loop_vcore")
        else:  # no_power
            add_adapter_to_s5_chain()
            add_if_present("deep_sus", "dc_voltage", step_id="np_deepsus")
            add_if_present("ec_wake", "dc_voltage", step_id="np_slp")

        if not sess.queue and nodes:
            # Fallback if custom board has only extra/non-standard rail IDs
            for n in nodes[:5]:
                sess.queue.append(sess.make_step(n["id"], "dc_voltage"))

        self._advance_next(sess)
        self.sessions[sess.session_id] = sess
        return sess

    def _advance_next(self, sess: DiagnosticSession) -> None:
        if sess.queue:
            sess.current_step = sess.queue.pop(0)
            if sess.current_step.node_id in sess.node_status:
                sess.node_status[sess.current_step.node_id] = "probing"
        else:
            sess.current_step = None
            sess.completed = True

    def report_reading(self, session_id: str, reading: str) -> DiagnosticSession:
        sess = self.sessions.get(session_id)
        if not sess:
            raise KeyError(f"Unknown session_id: {session_id}")
        if sess.completed or not sess.current_step:
            return sess

        step = sess.current_step
        val, kind = _parse_numeric_reading(reading)
        passed = self._evaluate_step(step, val, kind)

        sess.history.append(
            {
                "step_number": len(sess.history) + 1,
                "step_id": step.step_id,
                "node_id": step.node_id,
                "rail": step.rail,
                "component": step.component,
                "pin": step.pin,
                "multimeter_mode": step.multimeter_mode,
                "reading": reading.strip(),
                "result": "PASS" if passed else "FAIL",
            }
        )

        if step.node_id in sess.node_status:
            sess.node_status[step.node_id] = "pass" if passed else "fail"

        if not passed:
            self._handle_failure_branch(sess, step, val, kind)
        else:
            self._handle_pass_branch(sess, step)

        return sess

    def _evaluate_step(self, step: DiagnosticStep, val: float | None, kind: str) -> bool:
        if kind == "pass_manual":
            return True
        if kind in {"zero", "short"} and step.eval_kind in {"dc_voltage", "diode_not_short"}:
            return False
        if kind == "open":
            # Open line is FAIL for fuse continuity, PASS for not-shorted diode/resistance checks
            return step.eval_kind in {"diode_not_short", "resistance_min"}
        if val is None:
            return False
        if step.eval_kind == "continuity_fuse":
            return step.min_val <= val <= step.max_val
        if step.eval_kind == "diode_not_short":
            return val >= step.min_val
        return step.min_val <= val <= step.max_val

    def _handle_pass_branch(self, sess: DiagnosticSession, step: DiagnosticStep) -> None:
        # Special case: if checking fuse continuity passed, conclude or move back to upstream voltage
        if step.step_id == "bl_fuse_continuity":
            sess.queue.insert(
                0,
                sess.make_step(
                    "edp_bklt_pwr",
                    "dc_voltage",
                    step_id="bl_fuse_input_v",
                    pin_override="Pin 1 (Fuse Input / B+ Side)",
                    instruction="Fuse is intact! Power ON and measure DC Volts on Fuse Input (Pin 1) to verify B+ reaches the backlight circuit.",
                ),
            )
            self._advance_next(sess)
            return

        if step.step_id == "bl_fuse_input_v":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "Backlight Enable / Boost Driver Fault (Fuse & B+ Present)",
                "suspect_component": sess._node("edp_bklt_ctrl").get("component", "JEDP1 / Backlight IC"),
                "root_cause": "B+ reaches the backlight fuse and fuse is intact, yet LED+ is 0V. Either Backlight IC VIN/SW is faulty or BKLT_EN is missing.",
                "recommended_action": "Check BKLT_EN (3.3V) and eDP cable continuity between motherboard and LCD T-CON; replace Backlight IC if EN=3.3V and SW does not boost.",
            }
            return

        if step.step_id == "bl_diode_check":
            # Not shorted! Now check fuse continuity across Pin 1 -> Pin 2
            fuse_comp = sess._node("edp_bklt_pwr").get("component", "F1 (Backlight Fuse)")
            sess.queue.insert(
                0,
                sess.make_step(
                    "edp_bklt_pwr",
                    "continuity_fuse",
                    step_id="bl_fuse_continuity",
                    component_override=fuse_comp,
                    pin_override="Pin 1 to Pin 2 (Across Backlight Fuse)",
                    instruction="Good—no short to GND on LED+! Keep power OFF and measure Continuity / Ohms across the Backlight Fuse.",
                ),
            )
            self._advance_next(sess)
            return

        if step.step_id == "bplus_diode_check":
            # Not shorted! Walk in reverse from PSR / Load back through intermediate MOSFETs/Inductors/Pins
            bnode = sess._node("main_b_plus")
            dnode = sess._node("dc_in")
            hops = [
                h for h in (bnode.get("route_hops", []) + dnode.get("route_hops", []))
                if h.get("kind") in {"resistor", "mosfet", "inductor", "fuse", "jumper", "connector"}
                and h.get("part") != bnode.get("component")
            ]
            # Reverse from PSR -> MOSFET -> Inductor -> Input Pin
            rev_hops: list[dict[str, Any]] = []
            seen_p: set[str] = set()
            for h in reversed(hops):
                if h["part"] not in seen_p:
                    seen_p.add(h["part"])
                    rev_hops.append(h)
            if rev_hops:
                for idx, h in enumerate(rev_hops[:4]):
                    sess.queue.insert(
                        idx,
                        sess.make_step(
                            "main_b_plus",
                            "dc_voltage",
                            step_id=f"bplus_rev_{idx}",
                            component_override=h["part"],
                            pin_override=f"Pin {h['pin']}",
                            instruction=f"B+ is not shorted. Tracing reverse from PSR: plug adapter in and measure DC Volts at {h['part']} (Pin {h['pin']}, {h['side']}).",
                        ),
                    )
                self._advance_next(sess)
                return

            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "Input Isolation / Charger Gate Fault (B+ Not Shorted)",
                "suspect_component": bnode.get("ic_part", "Charger IC / Input MOSFETs"),
                "root_cause": "Main B+ rail is 0V but NOT shorted to GND. Input MOSFETs are not opening.",
                "recommended_action": "Measure Charger IC VCC, ACDET (~2.6V), and ACDRV (~25V) gate drive.",
            }
            return

        if step.step_id.startswith("bplus_rev_"):
            # Voltage re-appeared upstream while walking reverse from PSR!
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": f"Open / Blocked Path Downstream of {step.component}",
                "suspect_component": f"Component between {step.component} and B+ PSR",
                "root_cause": f"Voltage is present at {step.component} ({step.pin}) but missing downstream at B+.",
                "recommended_action": "Inspect the input MOSFET / current sense resistor / isolation diode immediately after this test point.",
            }
            return

        if step.step_id == "short_check_3vs5_cross":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "Shorted Ceramic Capacitor or Load on Main B+ Rail",
                "suspect_component": "Filter Capacitors (PC* / C*) on B+ / +VIN",
                "root_cause": "High-side MOSFETs on S5 rails are NOT shorted through to B+. The dead short is directly on a B+ decoupling capacitor or input FET.",
                "recommended_action": "With bench PSU strictly limited to 1.0V @ 1.5A max, inject 1V onto B+ and locate the heating ceramic capacitor using thermal cam / IPA.",
            }
            return

        # Normal queue progression
        self._advance_next(sess)
        if sess.completed and not sess.diagnosis:
            if sess.fault_kind == "no_backlight":
                sess.diagnosis = {
                    "severity": "panel_or_cable",
                    "title": "Motherboard Backlight Signals & Fuse Verified GOOD",
                    "suspect_component": "eDP Cable or LCD Panel T-CON / LED Strip",
                    "root_cause": "Motherboard outputs 3.3V LCDVDD, B+/LED+ power, and BKLT_EN cleanly. Fault is downstream in the eDP cable (especially near repaired hinge) or LCD panel LED driver.",
                    "recommended_action": "Test with a known-good 30-pin/40-pin eDP test screen first; if backlight works, replace eDP cable or panel.",
                }
            else:
                sess.diagnosis = {
                    "severity": "all_checked_ok",
                    "title": "Checked Sequence Rails Within Expected Spec",
                    "suspect_component": "BIOS / SPI Flash / Clock / Secondary Load",
                    "root_cause": "All probed power sequence rails passed nominal DC/Diode checks.",
                    "recommended_action": "Verify SPI BIOS chip VCC + CS# activity on oscilloscope, RTC 32.768kHz crystal, or flash clean ME/BIOS dump.",
                }

    def _handle_failure_branch(
        self, sess: DiagnosticSession, step: DiagnosticStep, val: float | None, kind: str
    ) -> None:
        # 1) Backlight branches
        if step.step_id == "bl_check_lcdvdd":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "Missing +3VLCD / LCDVDD Panel Logic Power",
                "suspect_component": step.component,
                "root_cause": "Panel T-CON has no 3.3V logic power, so CPU never receives EDP_HPD and backlight will never enable.",
                "recommended_action": "Inspect LCDVDD load switch (input 3.3V, EN signal from PCH/EC) and check eDP cable pin alignment.",
            }
            return

        if step.step_id == "bl_check_led_plus":
            # 0V on LED+ -> MUST power off and check diode mode for short BEFORE checking/replacing fuse!
            sess.queue.insert(
                0,
                sess.make_step(
                    "edp_bklt_pwr",
                    "diode_not_short",
                    step_id="bl_diode_check",
                    instruction="LED+ is missing! Power OFF immediately and check Diode Mode to GND on LED+ to rule out a shorted cable or capacitor.",
                ),
            )
            self._advance_next(sess)
            return

        if step.step_id == "bl_diode_check":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "short_found",
                "title": "DEAD SHORT TO GND on Backlight Rail (LED+)",
                "suspect_component": f"{step.component} / eDP Cable / Backlight Filter Cap",
                "root_cause": "Diode mode reading near 0.00V confirms a direct short to GND on LED+ (commonly a pinched eDP wire at the hinge or shorted SMD MLCC cap).",
                "recommended_action": "Unplug eDP cable from motherboard and re-measure Diode Mode. If short clears, replace eDP cable/LCD. If short stays on board, inspect/remove shorted cap near eDP connector.",
            }
            return

        if step.step_id == "bl_fuse_continuity":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "OPEN / BLOWN Backlight Fuse",
                "suspect_component": step.component,
                "root_cause": "Backlight rail is NOT shorted to GND, and the SMD backlight fuse measured open (OL / high Ω).",
                "recommended_action": "Inspect eDP cable near hinge for intermittent pinch first, then replace the SMD fuse (never bridge with thick wire without checking cable!).",
            }
            return

        if step.step_id == "bl_check_enable":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "Missing Backlight Enable (BKLT_EN = 0V)",
                "suspect_component": step.component,
                "root_cause": "Backlight power (LED+) and LCDVDD are present, but BKLT_EN is missing.",
                "recommended_action": "Verify Hall lid sensor (LID_SW# must be 3.3V, check magnet alignment after hinge/bezel repair!) and verify EDP_HPD is 3.3V.",
            }
            return

        # 2) Main rail / No Power branches
        if step.step_id == "np_dcin":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": "Missing Input Voltage at DC-IN / USB-C VBUS",
                "suspect_component": step.component,
                "root_cause": "Adapter voltage is not reaching the board input fuse/connector (or USB-C CD3215 failed to negotiate 20V).",
                "recommended_action": "Test known-good charger, inspect DC jack / USB-C port pins, input fuse, or CD3215 LDO rails.",
            }
            return

        if step.step_id == "np_bplus":
            sess.queue.insert(
                0,
                sess.make_step(
                    "main_b_plus",
                    "diode_not_short",
                    step_id="bplus_diode_check",
                    instruction="Main B+ / +VIN is missing! Power OFF and measure Diode Mode to GND on B+ before touching input MOSFETs.",
                ),
            )
            self._advance_next(sess)
            return

        if step.step_id.startswith("bplus_rev_"):
            if sess.queue and sess.queue[0].step_id.startswith("bplus_rev_"):
                self._advance_next(sess)
                return
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "fault_found",
                "title": f"Voltage Blocked Between DC-IN and {step.component}",
                "suspect_component": step.component,
                "root_cause": f"Traced reverse from PSR to {step.component} ({step.pin}) and voltage is still 0V.",
                "recommended_action": "Inspect the input fuse/MOSFETs immediately upstream of this test point and check Charger IC ACDRV gate drive.",
            }
            return

        if step.step_id in {"bplus_diode_check", "short_bplus_diode"}:
            sess.queue.insert(
                0,
                sess.make_step(
                    "rail_3vs5",
                    "resistance_min",
                    step_id="short_check_3vs5_cross",
                    mode_override="Resistance (Ohms) — POWER OFF! Red probe on B+ / +VIN, Black probe on +3VS5 coil",
                    expected_override="> 50 Ω (If < 2 Ω, high-side FET shorted CPU/3V rail!)",
                    min_val=15.0,
                    instruction="Main B+ is SHORTED! Before injecting any voltage, measure Ohms between B+ and 3.3V S5 coil to check for a deadly high-side MOSFET short-through.",
                ),
            )
            self._advance_next(sess)
            return

        if step.step_id == "short_check_3vs5_cross":
            sess.completed = True
            sess.current_step = None
            sess.diagnosis = {
                "severity": "critical_short",
                "title": "HIGH-SIDE MOSFET SHORT-THROUGH (B+ Shorted to Low-Voltage Rail)",
                "suspect_component": f"3.3V/5V Buck High-Side MOSFET / {step.component}",
                "root_cause": "B+ has near-zero resistance directly into a 3.3V/5V coil. DO NOT inject voltage on B+ or you will send current straight into the PCH/EC!",
                "recommended_action": "Remove/lift the shorted buck high-side MOSFET or coil first, then confirm whether the PCH/EC survived.",
            }
            return

        # Generic rail failure conclusion
        sess.completed = True
        sess.current_step = None
        sess.diagnosis = {
            "severity": "fault_found",
            "title": f"Fault Isolated at {step.rail} ({step.component})",
            "suspect_component": f"{step.component} / {step.ic_part if hasattr(step, 'ic_part') else step.rail}",
            "root_cause": f"{step.rail} failed check at {step.component} ({step.pin}). Upstream power sequence rails tested normal.",
            "recommended_action": f"Power OFF and measure Diode Mode / Resistance to GND on {step.component} ({step.pin}). If not shorted, inspect IC VIN, EN, and feedback resistors.",
        }

    def answer_question(
        self,
        sequence: dict[str, Any],
        message: str,
        *,
        session_id: str | None = None,
        selected_node_id: str | None = None,
    ) -> dict[str, Any]:
        """Deterministically answer a diagnostic question or advance an active walkthrough."""
        text = message.strip()
        low = text.lower()
        nodes = sequence.get("nodes") or []
        by_id = {n["id"]: n for n in nodes}

        def _fmt_step(state: dict[str, Any], sess_obj: DiagnosticSession | None = None) -> dict[str, Any]:
            probe_ids: list[str] = []
            if sess_obj is not None:
                for h in sess_obj.history:
                    sid = h.get("step_id", "")
                    nid = h.get("node_id")
                    if not nid:
                        # Infer node_id from step prefix if missing from history entry
                        nid = next((cand["id"] for cand in nodes if cand["id"] in sid or cand.get("component", "") in h.get("component", "")), None)
                    if nid and nid in by_id and nid not in probe_ids:
                        probe_ids.append(nid)
                if sess_obj.current_step and sess_obj.current_step.node_id in by_id and sess_obj.current_step.node_id not in probe_ids:
                    probe_ids.append(sess_obj.current_step.node_id)
                for qstep in sess_obj.queue:
                    if qstep.node_id in by_id and qstep.node_id not in probe_ids:
                        probe_ids.append(qstep.node_id)

            if state.get("completed"):
                diag = state.get("diagnosis") or {}
                sev = diag.get("severity", "fault_found")
                reply = (
                    f"{diag.get('title', 'Diagnosis Complete')}\n"
                    f"Suspect: {diag.get('suspect_component', 'See boardview')}\n"
                    f"Cause: {diag.get('root_cause', '')}\n"
                    f"Action: {diag.get('recommended_action', '')}"
                ).strip()
                return {
                    "reply": reply,
                    "tone": "ok" if sev == "all_good" else "warn",
                    "session_id": state["session_id"],
                    "completed": True,
                    "focus_node_id": probe_ids[-1] if probe_ids else None,
                    "probe_sequence": probe_ids,
                    "node_status": state.get("node_status"),
                }

            cm = state.get("current_measurement") or {}
            is_power_off = "POWER OFF" in (cm.get("multimeter_mode") or "").upper()
            reply = (
                f"Measure #{state.get('step_number', 1)}: {cm.get('component', '—')} ({cm.get('pin', 'Pin 1')}, {cm.get('side', 'Top')})\n"
                f"Mode: {cm.get('multimeter_mode', 'DC Volts')}\n"
                f"Expect: {cm.get('expected_reference', 'Verify in schematic')}\n"
                f"{cm.get('instruction', '')}\n"
                f"Reply with your reading (or pass/missing/short)."
            )
            return {
                "reply": reply,
                "tone": "warn" if is_power_off else "neutral",
                "session_id": state["session_id"],
                "completed": False,
                "focus_node_id": cm.get("node_id"),
                "probe_sequence": probe_ids,
                "node_status": state.get("node_status"),
            }

        is_question = text.endswith("?") or bool(
            re.match(r"^(what|why|how|which|where|explain|tell|show|can|is|does|check)\b", low)
        )

        # 1. If a walkthrough session is active and input looks like a measurement reading, advance it
        active_sess = self.sessions.get(session_id) if session_id else None
        if active_sess and not active_sess.completed and not is_question:
            _, kind = _parse_numeric_reading(text)
            if kind != "unknown":
                updated = self.report_reading(active_sess.session_id, text)
                return _fmt_step(updated.public_state(), updated)

        # 2. If user describes a fault symptom (not asking a static component question), start walkthrough
        fault_keywords = (
            "no power",
            "dead",
            "no backlight",
            "dim screen",
            "faint image",
            "no display",
            "no post",
            "short",
            "overcurrent",
            "trips",
            "power loop",
            "reboots",
            "won't turn on",
            "wont turn on",
            "not turning on",
            "not powering",
        )
        if any(k in low for k in fault_keywords) and not text.endswith("?"):
            sess = self.start_session(sequence, text)
            return _fmt_step(sess.public_state(), sess)

        # 3. Resolve referenced node by component/rail mention or fallback to selected step
        target: dict[str, Any] | None = None
        for n in nodes:
            comp_clean = re.sub(r"-\d+$", "", (n.get("component") or "")).lower()
            rail_clean = re.sub(r"-\d+$", "", (n.get("rail") or "")).lower()
            if comp_clean and comp_clean != "—" and comp_clean in low:
                target = n
                break
            if rail_clean and len(rail_clean) >= 3 and rail_clean in low:
                target = n
                break
        if target is None and selected_node_id:
            target = by_id.get(selected_node_id)
        if target is None and nodes:
            target = nodes[0]

        if not target:
            return {
                "reply": "Load a boardview and schematic first, then ask about any rail, component, or fault symptom.",
                "tone": "neutral",
                "session_id": session_id,
                "completed": False,
                "focus_node_id": None,
                "node_status": None,
            }

        parent_names = [
            f"{by_id[p]['rail']} ({by_id[p]['component']})"
            for p in (target.get("parents") or [])
            if p in by_id
        ]
        rc = target.get("real_components") or {}
        ics = rc.get("schematic_ics") or rc.get("ics") or []
        pages = target.get("schematic_pages") or []
        comp = target.get("component", "—")
        rail = target.get("rail", target["id"])

        lines = [
            f"{comp} [{target.get('role', 'RAIL')}] on {rail} ({target.get('side', 'Top')})",
            f"Pins: {target.get('pin_detail') or target.get('pin', 'Pin 1')}",
            f"DC Volts (Power ON): {target.get('expected_v', 'Verify')} | Diode (Power OFF): {target.get('diode_mode', 'Verify')}",
        ]
        if parent_names:
            lines.append(f"Upstream: {' -> '.join(parent_names)}")
        if ics:
            lines.append(f"Controller IC(s): {', '.join(ics[:4])}")
        if pages:
            lines.append(f"Schematic pages: {', '.join(str(p) for p in pages[:6])}")

        if any(k in low for k in ("0v", "missing", "absent", "not present", "why", "fail", "no voltage")):
            if target.get("role") in {"FUSE", "BKLT FUSE"}:
                lines.append("Diagnostic check: Compare voltage on In vs Out pin; if present only on In, fuse is open (verify < 1 Ω Power OFF).")
            elif parent_names:
                lines.append(f"Diagnostic check: Verify upstream rail(s) first ({', '.join(parent_names)}), then check enable & Power-OFF Diode Mode to GND ({target.get('diode_mode')}).")
            else:
                lines.append("Diagnostic check: Verify adapter/charger input voltage and check Power-OFF Diode Mode to GND for shorts.")
        elif any(k in low for k in ("short", "diode", "ohm", "beep", "hot")):
            lines.append(f"Short check (POWER OFF): Red -> GND, Black -> {comp} ({target.get('pin', 'Pin 1')}). Expect {target.get('diode_mode')} ({target.get('min_ohms', '> 10 Ω')}).")
        elif target.get("notes"):
            lines.append(f"Note: {target['notes']}")

        probe_ids: list[str] = []
        seen_chain: set[str] = set()

        def _collect_ancestors(nid: str) -> None:
            if nid in seen_chain or nid not in by_id:
                return
            seen_chain.add(nid)
            for pid in by_id[nid].get("parents") or []:
                _collect_ancestors(pid)
            probe_ids.append(nid)

        _collect_ancestors(target["id"])
        for n in nodes:
            if target["id"] in (n.get("parents") or []) and n["id"] not in seen_chain:
                seen_chain.add(n["id"])
                probe_ids.append(n["id"])

        return {
            "reply": "\n".join(lines),
            "tone": "neutral",
            "session_id": session_id,
            "completed": False,
            "focus_node_id": target["id"],
            "probe_sequence": probe_ids,
            "node_status": None,
        }
