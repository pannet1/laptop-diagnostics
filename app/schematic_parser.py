"""Schematic PDF parser using pypdf.

Extracts power rails, power-management ICs, enable/pgood signals, component designators,
and power-sequence page locations from laptop motherboard schematic PDFs.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

from pypdf import PdfReader


RAIL_RE = re.compile(
    r"(?<!\w)(\+[0-9]+(?:\.[0-9]+)?V[A-Z0-9_]*|\+(?:VIN|VAD|VBAT|VCC[A-Z0-9_]*|V[A-Z0-9_]+)|"
    r"PP[0-9]+V[0-9]+[A-Z0-9_]*|PPBUS_[A-Z0-9_]+|PPDCIN_[A-Z0-9_]+|"
    r"VCC_[A-Z0-9_]+|VDD[A-Z0-9_]+|B\+|DCIN|LED\+|BKL_PWR|EDP_BKLT)(?!\w)"
)

SIGNAL_RE = re.compile(
    r"\b([A-Z0-9_]*(?:SLP_S[345]#?|PM_SLP_[A-Z0-9_]+|PGOOD|PWRGD|POK|VR_ON|EC_ON|"
    r"BKLT_EN|BL_EN|EDP_BKLT_EN|LID_SW#?|ACOK|ADP_PRES|PLT_RST#?|[A-Z0-9_]+_EN))\b"
)

IC_MODEL_RE = re.compile(
    r"\b((?:BQ24|BQ25|ISL9|ISL8|ISL6|TPS5|TPS6|TPS2|RT82|RT88|RT36|RT65|SY82|SY83|"
    r"UP95|NCP8|MP29|MP86|APW8|AOZ1|AOZ5|IT85|IT82|KB90|EC90|MEC1|NPCE|CD32|LP85|OZ8|LM3|MAX1)[A-Z0-9-]{2,12})\b"
)

DESIGNATOR_RE = re.compile(r"\b((?:PU|PL|PQ|PF|PD|PR|PC|PJP|UE|U|L|F|Q|JEDP|JDC|JP|CN)\d{1,5}[A-Z]?)\b")
IC_REF_TOKEN_RE = re.compile(r"^(?:PU|UE|UV|UC|U)\d+[A-Z]?$", re.IGNORECASE)
PIN_TOKEN_CANDIDATE_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9_#/-]{0,16}\s+\d{1,3}|[A-Za-z][A-Za-z0-9_#/-]{0,14}\d{1,3})$"
)

SEQUENCE_KEYWORDS = (
    "power sequence",
    "power state",
    "s5",
    "s3",
    "s1",
    "s0",
    "always",
    "charger",
    "backlight",
    "edp",
    "vcore",
    "pgood",
    "slp_s3",
)


@dataclass
class ParsedSchematic:
    filename: str
    page_count: int
    rails: dict[str, list[int]] = field(default_factory=dict)
    signals: dict[str, list[int]] = field(default_factory=dict)
    ic_models: dict[str, list[int]] = field(default_factory=dict)
    designators: dict[str, list[int]] = field(default_factory=dict)
    rail_ic_links: dict[str, list[str]] = field(default_factory=dict)
    ic_pin_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)
    sequence_pages: list[dict[str, Any]] = field(default_factory=list)
    has_selectable_text: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "page_count": self.page_count,
            "rails_count": len(self.rails),
            "signals_count": len(self.signals),
            "ics_count": len(self.ic_models),
            "has_selectable_text": self.has_selectable_text,
            "positioned_ic_count": len(self.ic_pin_tokens),
            "top_rails": [
                {"name": k, "pages": v[:10]}
                for k, v in sorted(self.rails.items(), key=lambda kv: -len(kv[1]))[:60]
            ],
            "top_signals": [
                {"name": k, "pages": v[:10]}
                for k, v in sorted(self.signals.items(), key=lambda kv: -len(kv[1]))[:40]
            ],
            "ic_models": [
                {"name": k, "pages": v[:10]}
                for k, v in sorted(self.ic_models.items(), key=lambda kv: -len(kv[1]))[:30]
            ],
            "sequence_pages": self.sequence_pages[:12],
            "warnings": self.warnings,
        }


def _extract_page_ic_pin_tokens(
    items: list[tuple[float, float, str]],
    page_num: int,
    target: dict[str, dict[str, Any]],
) -> None:
    """Group nearby schematic pin-label tokens around each IC designator on a page."""
    ic_anchors: list[tuple[float, float, str]] = []
    seen_ics: set[str] = set()
    for x, y, tok in items:
        clean = tok.rstrip(":").strip()
        if IC_REF_TOKEN_RE.match(clean):
            key = clean.upper()
            if key not in seen_ics:
                seen_ics.add(key)
                ic_anchors.append((x, y, key))
    if not ic_anchors:
        return

    grouped: dict[str, list[str]] = {key: [] for _, _, key in ic_anchors}
    for tx, ty, tok in items:
        if not PIN_TOKEN_CANDIDATE_RE.match(tok):
            continue
        best_key: str | None = None
        best_d2 = 160.0 * 160.0
        for ix, iy, key in ic_anchors:
            d2 = (tx - ix) ** 2 + (ty - iy) ** 2
            if d2 <= best_d2:
                best_d2 = d2
                best_key = key
        if best_key and tok not in grouped[best_key]:
            grouped[best_key].append(tok)

    for key, toks in grouped.items():
        if len(toks) < 2:
            continue
        existing = target.get(key)
        if not existing or len(toks) > len(existing["tokens"]):
            target[key] = {"page": page_num, "tokens": toks}


def parse_schematic_pdf(raw: bytes, filename: str) -> ParsedSchematic:
    """Extract power rails, signals, IC models, positioned IC pins, and sequence pages."""
    reader = PdfReader(io.BytesIO(raw))
    parsed = ParsedSchematic(filename=filename, page_count=len(reader.pages))
    total_chars = 0

    for idx, page in enumerate(reader.pages, start=1):
        positioned: list[tuple[float, float, str]] = []

        def _visitor(t: str, _cm: Any, tm: Any, _fd: Any, _fs: Any) -> None:
            s = t.strip()
            if s and tm and len(tm) >= 6:
                positioned.append((float(tm[4]), float(tm[5]), s))

        try:
            text = page.extract_text(visitor_text=_visitor) or ""
        except Exception:
            text = ""
        total_chars += len(text.strip())
        if not text.strip():
            continue

        _extract_page_ic_pin_tokens(positioned, idx, parsed.ic_pin_tokens)

        low = text.lower()
        kw_hits = [kw for kw in SEQUENCE_KEYWORDS if kw in low]
        if len(kw_hits) >= 2:
            snippet = " ".join(text.split())[:220]
            parsed.sequence_pages.append(
                {
                    "page": idx,
                    "keywords": kw_hits,
                    "snippet": snippet,
                }
            )

        page_rails: set[str] = set()
        page_ics: set[str] = set()

        for match in RAIL_RE.findall(text):
            if len(match) >= 2:
                page_rails.add(match)
                pages = parsed.rails.setdefault(match, [])
                if idx not in pages:
                    pages.append(idx)

        for match in SIGNAL_RE.findall(text):
            if 3 <= len(match) <= 28:
                pages = parsed.signals.setdefault(match, [])
                if idx not in pages:
                    pages.append(idx)

        for match in IC_MODEL_RE.findall(text):
            page_ics.add(match)
            pages = parsed.ic_models.setdefault(match, [])
            if idx not in pages:
                pages.append(idx)

        for match in DESIGNATOR_RE.findall(text):
            pages = parsed.designators.setdefault(match, [])
            if idx not in pages:
                pages.append(idx)

        # Dedicated regulator pages usually mention <= 16 distinct rails alongside 1-4 IC models
        if page_ics and 1 <= len(page_rails) <= 16:
            for r_name in page_rails:
                links = parsed.rail_ic_links.setdefault(r_name, [])
                for ic in sorted(page_ics):
                    if ic not in links:
                        links.append(ic)

    parsed.has_selectable_text = total_chars >= 50
    if not parsed.has_selectable_text:
        parsed.warnings.append(
            "Schematic PDF appears scanned/image-only (minimal selectable text). "
            "Combining with boardview nets or template sequence."
        )

    parsed.sequence_pages.sort(key=lambda item: -len(item["keywords"]))
    return parsed
