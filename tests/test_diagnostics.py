"""End-to-end tests for Laptop Diagnostics board parsing, Step 1 power sequence, and Step 2 bench walkthrough."""

from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app.board_parser import parse_boardview_bytes
from app.main import app
from app.sequence_generator import SAMPLE_BRD_PATH

client = TestClient(app)


def test_health_and_presets() -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    rp = client.get("/api/presets")
    assert rp.status_code == 200
    data = rp.json()
    preset_ids = [p["id"] for p in data["presets"]]
    assert "lenovo_ideapad5_15itl05" in preset_ids
    assert "macbook_a1708_820_00840" in preset_ids
    if SAMPLE_BRD_PATH.exists():
        assert "sample_pcbview" in preset_ids


def test_sample_brd_live_parse_and_sequence() -> None:
    if not SAMPLE_BRD_PATH.exists():
        return
    raw = SAMPLE_BRD_PATH.read_bytes()
    parsed = parse_boardview_bytes(raw, "sample.brd")
    assert parsed.format_name == "BRD2"
    assert len(parsed.parts) == 2710
    assert "+VIN" in parsed.nets
    assert "+3VS5" in parsed.nets

    res = client.post("/api/analyze", data={"preset_id": "sample_pcbview"})
    assert res.status_code == 200
    seq = res.json()
    assert seq["board_id"] == "sample_pcbview"
    assert len(seq["stages"]) == 5
    nodes_by_id = {n["id"]: n for n in seq["nodes"]}
    assert nodes_by_id["main_b_plus"]["rail"] == "+VIN"
    assert nodes_by_id["rail_3vs5"]["rail"] == "+3VS5"
    assert len(nodes_by_id["rail_3vs5"]["boardview_pins"]) > 0


def test_encoded_brd_decoding() -> None:
    sample_plain = b"str_length:\n10\nvar_data:\n0 1 1 0\nParts:\nU1 1 1\nPins:\n10 20 1 1 +3VALW\n"
    encoded = bytearray([0x23, 0xE2, 0x63, 0x28])
    # Verify header detection doesn't crash on encoded payloads
    for b in sample_plain:
        if b not in (10, 13, 0):
            # inverse of ~(((c >> 6) & 3) | (c << 2))
            inv = (~b) & 0xFF
            orig = ((inv >> 2) & 0x3F) | ((inv & 0x03) << 6)
            encoded.append(orig)
    parsed = parse_boardview_bytes(bytes(encoded), "encoded.brd")
    assert parsed.format_name in {"BRD", "ASC/BDV"}


def test_upload_boardview_endpoint(monkeypatch, tmp_path: pathlib.Path) -> None:
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "DATA_BOARDS_DIR", tmp_path)
    brd2_payload = (
        b"BRDOUT: 2 100 100\n0 0\n100 100\n"
        b"NETS: 7\n1 GND\n2 +VIN\n3 PWR_3V_SW\n4 +3VS5\n5 +VCC_CORE\n6 EC_ON\n7 POK\n"
        b"PARTS: 4\n"
        b"PF101 10 10 20 20 0 1\n"
        b"PU4503 20 20 40 40 2 1\n"
        b"PL402 30 30 40 40 8 2\n"
        b"PL801 50 50 60 60 10 1\n"
        b"PINS: 12\n"
        b"10 10 2 1\n20 20 2 1\n"
        b"20 20 2 1\n22 20 3 1\n24 20 6 1\n26 20 7 1\n28 20 1 1\n30 20 1 1\n"
        b"30 30 3 2\n40 40 4 2\n"
        b"50 50 5 1\n60 60 1 1\n"
    )
    stream = (
        b"BT /F1 10 Tf "
        b"100 540 Td (POWER SEQUENCE +VIN +3VS5 TPS51225) Tj "
        b"0 -40 Td (PU4503) Tj "
        b"10 20 Td (VIN 1) Tj "
        b"0 15 Td (PHASE1 2) Tj "
        b"0 15 Td (EN1 3) Tj "
        b"0 15 Td (PGOOD 4) Tj "
        b"ET"
    )
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
        b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
    )
    res = client.post(
        "/api/analyze",
        files={
            "boardview": ("custom_board.brd", brd2_payload, "application/octet-stream"),
            "schematic": ("custom_board.pdf", pdf_bytes, "application/pdf"),
        },
    )
    assert res.status_code == 200
    seq = res.json()
    assert seq["validation"]["engine"] == "deterministic_zero_ai"
    assert seq["power_flow"]["direction_verified"] is True
    assert "<svg" in seq["svg"]
    assert "<polygon" in seq["svg"]
    assert "Real Boardview Image" in seq["svg"]
    assert "PF101" in seq["svg"]
    nodes_by_id = {n["id"]: n for n in seq["nodes"]}
    assert {"main_b_plus", "rail_3vs5", "rail_vcc_core"} <= set(nodes_by_id.keys())
    assert nodes_by_id["main_b_plus"]["component"] == "PF101"
    assert nodes_by_id["rail_3vs5"]["component"] == "PL402"
    assert nodes_by_id["rail_3vs5"]["side"] == "Bottom"

    # Re-render SVG endpoint for S5_ALW stage tab + probe status
    svg_res = client.post(
        "/api/sequence/svg",
        json={"sequence": seq, "node_status": {"rail_3vs5": "probing"}, "stage_filter": "S5_ALW"},
    )
    assert svg_res.status_code == 200
    assert "PROBE" in svg_res.text
    assert "PL402" in svg_res.text

    from app.sequence_generator import _guess_voltage_from_name

    assert "4.80V" in _guess_voltage_from_name("VCC5M-1")
    assert "3.17V" in _guess_voltage_from_name("VCC3M_PW1-1")
    assert "1.73V" in _guess_voltage_from_name("VCC1R8_SUS")


def test_step0_rejects_invalid_boardview() -> None:
    res = client.post(
        "/api/analyze",
        files={"boardview": ("broken.brd", b"not a valid boardview", "application/octet-stream")},
    )
    assert res.status_code == 422
    assert "Could not extract" in res.json()["detail"]


def test_step2_backlight_blown_fuse_walkthrough() -> None:
    seq = client.post("/api/analyze", data={"preset_id": "lenovo_ideapad5_15itl05"}).json()

    start = client.post(
        "/api/diagnose/start",
        json={"sequence": seq, "fault": "no_backlight"},
    )
    assert start.status_code == 200
    s = start.json()
    assert s["completed"] is False
    assert s["step_number"] == 1
    # Real tests ALWAYS start from the Power Adapter!
    assert s["current_measurement"]["node_id"] == "dc_in"
    assert "DC Volts" in s["current_measurement"]["multimeter_mode"]
    sid = s["session_id"]

    # Walk adapter -> B+ -> 3VLDO -> 3VALW -> 5VALW -> EC wake -> 3VS -> LCDVDD
    for expected_node, reading in [
        ("dc_in", "20.0V"),
        ("main_b_plus", "19.9V"),
        ("ldo_3v_pcu", "3.32V"),
        ("rail_3vs5", "3.31V"),
        ("rail_5vs5", "5.05V"),
        ("ec_wake", "3.30V"),
        ("rail_3v_s0", "3.31V"),
        ("edp_vcc_lcd", "3.31V"),
    ]:
        assert s["current_measurement"]["node_id"] == expected_node
        s = client.post("/api/diagnose/report", json={"session_id": sid, "reading": reading}).json()

    # Now at LED+ -> 0.00V -> forces POWER OFF Diode Mode check!
    assert s["current_measurement"]["node_id"] == "edp_bklt_pwr"
    s = client.post("/api/diagnose/report", json={"session_id": sid, "reading": "0.00V"}).json()
    assert s["completed"] is False
    assert "Diode Mode" in s["current_measurement"]["multimeter_mode"]
    assert "UNPLUG" in s["current_measurement"]["safety_note"]

    # 0.425V diode mode (not shorted) -> asks Fuse Continuity!
    s = client.post("/api/diagnose/report", json={"session_id": sid, "reading": "0.425V"}).json()
    assert s["completed"] is False
    assert "Continuity" in s["current_measurement"]["multimeter_mode"]

    # OL -> Blown Backlight Fuse isolated!
    s = client.post("/api/diagnose/report", json={"session_id": sid, "reading": "OL"}).json()
    assert s["completed"] is True
    assert s["current_measurement"] is None
    assert "OPEN / BLOWN Backlight Fuse" in s["diagnosis"]["title"]


def test_step2_short_through_detection() -> None:
    seq = client.post("/api/analyze", data={"preset_id": "macbook_a1708_820_00840"}).json()
    s1 = client.post(
        "/api/diagnose/start",
        json={"sequence": seq, "fault": "PSU trips overcurrent short on main rail"},
    ).json()
    sid = s1["session_id"]
    assert "Diode Mode" in s1["current_measurement"]["multimeter_mode"]

    # Dead short on PPBUS_G3H
    s2 = client.post("/api/diagnose/report", json={"session_id": sid, "reading": "0.001V short"}).json()
    assert s2["completed"] is False
    assert "Resistance" in s2["current_measurement"]["multimeter_mode"]

    # Cross-short to 3.3V S5 coil -> critical high-side MOSFET short-through warning!
    s3 = client.post("/api/diagnose/report", json={"session_id": sid, "reading": "0.3 ohm"}).json()
    assert s3["completed"] is True
    assert s3["diagnosis"]["severity"] == "critical_short"
    assert "HIGH-SIDE MOSFET SHORT-THROUGH" in s3["diagnosis"]["title"]


def test_schematic_parser_pdf() -> None:
    from app.schematic_parser import parse_schematic_pdf

    # Minimal valid single-page PDF containing power sequence & rail text
    stream = (
        b"BT /F1 12 Tf 72 720 Td "
        b"(POWER SEQUENCE S5 S3 S0 +3VALW +5VALW BQ24780S PU101 PL301 SLP_S3# BKLT_EN) Tj ET"
    )
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
        b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
    )
    parsed = parse_schematic_pdf(pdf_bytes, "test_sch.pdf")
    assert parsed.page_count == 1
    assert "+3VALW" in parsed.rails
    assert "BQ24780S" in parsed.ic_models
    assert len(parsed.sequence_pages) == 1


def test_index_served() -> None:
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "LAPTOP DIAGNOSTICS" in r_idx.text
    assert 'id="bv-file"' in r_idx.text
    assert 'id="sch-file"' in r_idx.text
    assert 'id="saved-boards-list"' in r_idx.text
    assert 'id="diag-chat-form"' in r_idx.text
    assert 'id="diag-chat-input"' in r_idx.text
    assert 'id="chat-threads"' in r_idx.text
    assert 'id="preset-select"' not in r_idx.text


def test_derive_common_folder_name_and_save_pair(monkeypatch, tmp_path: pathlib.Path) -> None:
    import app.main as main_mod

    assert (
        main_mod._derive_common_folder_name(
            "Alienware M17 R3  LA-J521P REV;1.0 BoardView(BDV)PK.cad",
            "VIPER N18E  LA-J521P R;02 Schematic(PDF)PK.pdf",
        )
        == "LA-J521P"
    )
    assert (
        main_mod._derive_common_folder_name(
            "Lenovo IdeaPad5 NM-D521 BoardView.brd",
            "Lenovo IdeaPad5 NM-D521 Schematic.pdf",
        )
        == "Lenovo_IdeaPad5_NM-D521"
    )
    assert (
        main_mod._derive_common_folder_name(
            "Alpha_Board.brd",
            "Beta_Sch.pdf",
        )
        == "Alpha_Board_Beta_Sch"
    )

    if not SAMPLE_BRD_PATH.exists():
        return

    monkeypatch.setattr(main_mod, "DATA_BOARDS_DIR", tmp_path)

    stream = (
        b"BT /F1 12 Tf 72 720 Td "
        b"(POWER SEQUENCE S5 S3 S0 +3VALW +5VALW BQ24780S SY8286B) Tj "
        b"0 -40 Td (PU10) Tj "
        b"10 20 Td (VIN 2) Tj "
        b"0 15 Td (SW 6) Tj "
        b"0 15 Td (LDO 17) Tj "
        b"0 15 Td (EN 12) Tj "
        b"0 15 Td (PGOOD 9) Tj "
        b"ET"
    )
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
        b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
    )

    bv_name = "Alienware M17 R3  LA-J521P REV;1.0 BoardView(BDV)PK.brd"
    sch_name = "VIPER N18E  LA-J521P R;02 Schematic(PDF)PK.pdf"
    raw_bv = SAMPLE_BRD_PATH.read_bytes()

    r = client.post(
        "/api/analyze",
        files={
            "boardview": (bv_name, raw_bv, "application/octet-stream"),
            "schematic": (sch_name, pdf_bytes, "application/pdf"),
        },
    )
    assert r.status_code == 200
    body = r.json()
    expected_dir = tmp_path / "LA-J521P"
    assert body["saved_folder"] == str(expected_dir)
    assert (expected_dir / bv_name).read_bytes() == raw_bv
    assert (expected_dir / sch_name).read_bytes() == pdf_bytes

    r_list = client.get("/api/saved-boards")
    assert r_list.status_code == 200
    listed = r_list.json()["boards"]
    assert len(listed) == 1
    assert listed[0]["folder"] == "LA-J521P"
    assert listed[0]["boardview"] == bv_name
    assert listed[0]["schematic"] == sch_name

    r_load = client.post("/api/saved-boards/load", json={"folder": "LA-J521P"})
    assert r_load.status_code == 200
    loaded = r_load.json()
    assert loaded["saved_folder"] == str(expected_dir)
    assert loaded["folder"] == "LA-J521P"
    assert len(loaded["nodes"]) > 0

    r_route = client.get("/board/LA-J521P")
    assert r_route.status_code == 200
    assert "LAPTOP DIAGNOSTICS" in r_route.text

    sample_chats = [
        {
            "id": "c1",
            "title": "No backlight",
            "question": "no backlight",
            "probeIds": ["dc_in", "edp_bklt_pwr"],
            "focusNodeId": "edp_bklt_pwr",
            "note": "",
            "tone": "neutral",
        }
    ]
    r_put = client.put("/api/saved-boards/LA-J521P/chats", json={"chats": sample_chats})
    assert r_put.status_code == 200
    assert r_put.json() == {"ok": True, "count": 1}

    r_reload = client.post("/api/saved-boards/load", json={"folder": "LA-J521P"})
    assert r_reload.status_code == 200
    assert r_reload.json()["chats"] == sample_chats

    r_bad = client.post("/api/saved-boards/load", json={"folder": "../etc"})
    assert r_bad.status_code == 404


def test_deterministic_voltage_decode_and_parser_suffixes() -> None:
    from app.board_parser import _classify_part, _is_power_net
    from app.sequence_generator import _describe_part_pins, _guess_voltage_from_name

    assert _guess_voltage_from_name("VCC1R8VIDEO_AON-1") == "1.73V - 1.87V"
    assert _guess_voltage_from_name("+3VS5") == "3.17V - 3.43V"
    assert _guess_voltage_from_name("1237LX1.5V") == "1.44V - 1.56V"
    assert _guess_voltage_from_name("VCC3M-1") == "3.17V - 3.43V"
    assert _guess_voltage_from_name("VCC5M-1") == "4.80V - 5.20V"
    assert _guess_voltage_from_name("VBL20-1") == "19.0V - 20.5V"

    assert _is_power_net("VBL20-1") is True
    assert _is_power_net("USBC_VBUS20-1") is True
    assert _is_power_net("GFXCORE_D_PWRGD-1") is False
    assert _is_power_net("GFX_PWR_EN-1") is False
    assert _classify_part("LCD1-1") == "connector"

    fuse_part = {
        "name": "F2609-1",
        "kind": "fuse",
        "pins": [
            {"pin": "2", "net": "VCC5M-1"},
            {"pin": "1", "net": "VCC3M_PW1-1"},
        ],
    }
    _, pin_detail = _describe_part_pins(fuse_part, "VCC5M-1")
    assert "Power-OFF" not in pin_detail
    assert pin_detail == "In: Pin 2 (VCC5M-1: 4.80V - 5.20V) -> Out: Pin 1 (VCC3M_PW1-1: 3.17V - 3.43V)"


def test_exported_svg_is_valid_xml() -> None:
    import xml.etree.ElementTree as ET

    seq = client.post("/api/analyze", data={"preset_id": "lenovo_ideapad5_15itl05"}).json()
    r_svg = client.post(
        "/api/sequence/svg",
        json={"sequence": seq, "node_status": {}, "stage_filter": "S0_RUN", "side_filter": "Top"},
    )
    assert r_svg.status_code == 200
    assert "&bull;" not in r_svg.text
    ET.fromstring(r_svg.text)

    if SAMPLE_BRD_PATH.exists():
        stream = (
            b"BT /F1 10 Tf 100 540 Td (POWER SEQUENCE +VIN +3VPCU SY8286B) Tj "
            b"0 -40 Td (PU10) Tj 10 20 Td (VIN 2) Tj 0 15 Td (SW 6) Tj 0 15 Td (LDO 17) Tj ET"
        )
        pdf_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
            b"4 0 obj << /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream endobj\n"
            b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
            b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
            b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
            b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
        )
        r_bv = client.post(
            "/api/analyze",
            files={
                "boardview": ("sample.brd", SAMPLE_BRD_PATH.read_bytes(), "application/octet-stream"),
                "schematic": ("sample.pdf", pdf_bytes, "application/pdf"),
            },
        )
        assert r_bv.status_code == 200
        r_bv_svg = client.post(
            "/api/sequence/svg",
            json={"sequence": r_bv.json(), "node_status": {}, "stage_filter": "S0_RUN", "side_filter": "Top"},
        )
        assert r_bv_svg.status_code == 200
        assert "&bull;" not in r_bv_svg.text
        ET.fromstring(r_bv_svg.text)


def test_diagnose_ask_qa_and_walkthrough() -> None:
    seq = client.post("/api/analyze", data={"preset_id": "lenovo_ideapad5_15itl05"}).json()

    # 1. Direct component/rail question uses grounded node info
    r_qa = client.post(
        "/api/diagnose/ask",
        json={"sequence": seq, "message": "why is 3.3V missing here?", "selected_node_id": "rail_3vs5"},
    )
    assert r_qa.status_code == 200
    qa = r_qa.json()
    assert qa["focus_node_id"] == "rail_3vs5"
    assert "rail_3vs5" in qa["probe_sequence"]
    assert len(qa["probe_sequence"]) >= 2
    assert "DC Volts" in qa["reply"]
    assert "Upstream:" in qa["reply"]

    # 2. Fault trigger starts walkthrough, and numeric reply advances it
    r_fault = client.post(
        "/api/diagnose/ask",
        json={"sequence": seq, "message": "no backlight", "selected_node_id": "edp_bklt_pwr"},
    )
    assert r_fault.status_code == 200
    s1 = r_fault.json()
    assert s1["session_id"]
    assert s1["completed"] is False
    assert s1["probe_sequence"][0] == "dc_in"
    assert "edp_bklt_pwr" in s1["probe_sequence"]

    r_v = None
    for reading in ("20.0V", "19.9V", "3.32V", "3.31V", "5.05V", "3.30V", "3.31V", "3.31V", "0.00V"):
        r_v = client.post(
            "/api/diagnose/ask",
            json={"sequence": seq, "message": reading, "session_id": s1["session_id"]},
        )
        assert r_v.status_code == 200
    assert r_v is not None
    s2 = r_v.json()
    assert "POWER OFF" in s2["reply"]

    r_d = client.post(
        "/api/diagnose/ask",
        json={"sequence": seq, "message": "0.425V", "session_id": s2["session_id"]},
    )
    assert r_d.status_code == 200
    s3 = r_d.json()
    assert "Continuity" in s3["reply"]

    r_ol = client.post(
        "/api/diagnose/ask",
        json={"sequence": seq, "message": "OL", "session_id": s3["session_id"]},
    )
    assert r_ol.status_code == 200
    done = r_ol.json()
    assert done["completed"] is True
    assert "BLOWN" in done["reply"]


def test_refuses_unverified_boardview_only_and_scanned_pdf(monkeypatch, tmp_path: pathlib.Path) -> None:
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "DATA_BOARDS_DIR", tmp_path)
    brd2_payload = (
        b"BRDOUT: 2 100 100\n0 0\n100 100\n"
        b"NETS: 4\n1 GND\n2 +VIN\n3 +3VS5\n4 +VCC_CORE\n"
        b"PARTS: 3\nPF101 10 10 20 20 0 1\nPL402 30 30 40 40 2 2\nPL801 50 50 60 60 4 1\n"
        b"PINS: 6\n10 10 2 1\n20 20 2 1\n30 30 3 2\n40 40 1 2\n50 50 4 1\n60 60 1 1\n"
    )
    # 1. Boardview-only must be refused (422)
    res = client.post(
        "/api/analyze",
        files={"boardview": ("only_bv.brd", brd2_payload, "application/octet-stream")},
    )
    assert res.status_code == 422
    assert "selectable-text schematic PDF" in res.json()["detail"]

    # 2. Scanned/image-only PDF (minimal text) must be refused (422)
    scanned_stream = b"BT /F1 10 Tf 100 500 Td (IMG) Tj ET"
    scanned_pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(len(scanned_stream)).encode() + b" >>\nstream\n" + scanned_stream + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
        b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
    )
    res_scan = client.post(
        "/api/analyze",
        files={
            "boardview": ("scan.brd", brd2_payload, "application/octet-stream"),
            "schematic": ("scan.pdf", scanned_pdf, "application/pdf"),
        },
    )
    assert res_scan.status_code == 422
    assert "scanned/image-only" in res_scan.json()["detail"]


def test_power_flow_verified_ic_and_mosfet_pins(monkeypatch, tmp_path: pathlib.Path) -> None:
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "DATA_BOARDS_DIR", tmp_path)
    brd2_payload = (
        b"BRDOUT: 2 200 200\n0 0\n200 200\n"
        b"NETS: 7\n1 GND\n2 +VIN\n3 PWR_3V_SW\n4 +3VS5\n5 +3VL\n6 EC_ON\n7 POK\n"
        b"PARTS: 2\n"
        b"PU4503 20 20 40 40 0 1\n"
        b"PL4501 60 20 80 40 6 1\n"
        b"PINS: 8\n"
        b"20 20 2 1\n25 20 3 1\n30 20 5 1\n35 20 6 1\n40 20 7 1\n40 30 1 1\n"
        b"60 20 3 1\n80 20 4 1\n"
    )
    stream = (
        b"BT /F1 10 Tf "
        b"100 540 Td (POWER SEQUENCE +VIN +3VS5 +3VL TPS51225) Tj "
        b"0 -40 Td (PU4503) Tj "
        b"10 20 Td (VIN 1) Tj "
        b"0 15 Td (PHASE1 2) Tj "
        b"0 15 Td (LDO3 3) Tj "
        b"0 15 Td (EN1 4) Tj "
        b"0 15 Td (PGOOD 5) Tj "
        b"ET"
    )
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
        b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
    )
    res = client.post(
        "/api/analyze",
        files={
            "boardview": ("adv.brd", brd2_payload, "application/octet-stream"),
            "schematic": ("adv.pdf", pdf_bytes, "application/pdf"),
        },
    )
    assert res.status_code == 200
    seq = res.json()
    pf = seq["power_flow"]
    assert pf["mode"] == "verified_pin_flow"
    assert pf["direction_verified"] is True
    assert pf["warning"] is None
    assert pf["regulators_count"] == 1
    assert any(
        e["from_rail"] == "+VIN" and e["to_rail"] == "+3VS5" and e["via_component"] == "PL4501"
        for e in pf["edges"]
    )
    nodes_by_id = {n["id"]: n for n in seq["nodes"]}
    assert nodes_by_id["rail_3vs5"]["flow_verified"] is True
    assert nodes_by_id["rail_3vs5"]["pin_detail"].startswith("In: Pin 1 (PWR_3V_SW: SW) -> Out: Pin 2 (+3VS5")


def test_mosfet_pin_to_pin_anchors_and_sgd_labels(monkeypatch, tmp_path: pathlib.Path) -> None:
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "DATA_BOARDS_DIR", tmp_path)
    brd2_payload = (
        b"BRDOUT: 2 300 200\n0 0\n300 200\n"
        b"NETS: 10\n1 GND\n2 DCIN\n3 VBUS_F\n4 VBUS_MID\n5 +VIN\n6 GATE1\n7 GATE2\n8 PWR_3V_SW\n9 +3VS5\n10 EN1\n"
        b"PARTS: 5\n"
        b"PF101 20 80 40 120 0 1\n"
        b"PQ101 80 60 120 140 2 1\n"
        b"PQ102 160 60 200 140 10 1\n"
        b"PU4503 220 20 260 60 18 1\n"
        b"PL4501 220 100 260 140 22 1\n"
        b"PINS: 24\n"
        b"20 100 2 1\n40 100 3 1\n"
        b"120 130 4 1\n120 110 4 1\n120 90 4 1\n120 70 6 1\n80 70 3 1\n80 90 3 1\n80 110 3 1\n80 130 3 1\n"
        b"160 130 4 1\n160 110 4 1\n160 90 4 1\n160 70 7 1\n200 70 5 1\n200 90 5 1\n200 110 5 1\n200 130 5 1\n"
        b"220 20 5 1\n230 20 8 1\n240 20 10 1\n250 20 1 1\n"
        b"220 100 8 1\n260 100 9 1\n"
    )
    stream = (
        b"BT /F1 10 Tf 100 540 Td (POWER SEQUENCE DCIN +VIN +3VS5) Tj "
        b"0 -40 Td (PU4503) Tj 10 20 Td (VIN 1) Tj 0 15 Td (PHASE1 2) Tj 0 15 Td (EN1 3) Tj ET"
    )
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n"
        b"0000000115 00000 n \n0000000241 00000 n \n0000000400 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n468\n%%EOF\n"
    )
    res = client.post(
        "/api/analyze",
        files={
            "boardview": ("mosfet_pins.brd", brd2_payload, "application/octet-stream"),
            "schematic": ("mosfet_pins.pdf", pdf_bytes, "application/pdf"),
        },
    )
    assert res.status_code == 200
    seq = res.json()
    assert seq["power_flow"]["mosfets_count"] >= 2
    nodes = {n["id"]: n for n in seq["nodes"]}

    pq1 = nodes["g3_pq101"]
    assert pq1["pin_anchors"]["in"]["label"] == "D"
    assert pq1["pin_anchors"]["out"]["label"] == "S"
    assert pq1["pin_anchors"]["gate"]["label"] == "G"
    assert "In [D]: Pin 5,6,7,8" in pq1["pin_detail"]
    assert "G: Pin 4" in pq1["pin_detail"]
    assert "Out [S]: Pin 1,2,3" in pq1["pin_detail"]

    pq2 = nodes["g3_pq102"]
    assert pq2["pin_anchors"]["in"]["label"] == "S"
    assert pq2["pin_anchors"]["out"]["label"] == "D"
    assert pq2["pin_anchors"]["gate"]["label"] == "G"
    assert {p["role"] for p in pq2["boardview_pins"]} == {"S", "G", "D"}
    assert pq2["parents"] == ["g3_pq101"]

    svg = seq["svg"]
    assert ">G</text>" in svg
    assert ">S</text>" in svg
    assert ">D</text>" in svg
