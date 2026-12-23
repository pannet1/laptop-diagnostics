"""FastAPI server for Laptop Diagnostics."""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.board_parser import ParsedBoard, parse_boardview_bytes
from app.diagnostic_engine import FAULT_PROFILES, BenchDiagnosticEngine
from app.schematic_parser import ParsedSchematic, parse_schematic_pdf
from app.sequence_generator import (
    SAMPLE_BRD_PATH,
    generate_sequence_from_sources,
    get_presets,
    load_preset_sequence,
    render_power_sequence_svg,
)

APP_DIR = pathlib.Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DATA_BOARDS_DIR = APP_DIR.parent / "data" / "boards"

_GENERIC_FILENAME_WORDS = {
    "rev",
    "r",
    "ver",
    "version",
    "boardview",
    "schematic",
    "schematics",
    "sch",
    "bv",
    "bdv",
    "pdf",
    "pk",
    "mb",
    "mainboard",
    "board",
    "bios",
    "1",
    "0",
    "01",
    "02",
    "1.0",
    "2.0",
}

app = FastAPI(title="Laptop Diagnostics", version="0.2.0")
engine = BenchDiagnosticEngine()


class DiagnoseStartRequest(BaseModel):
    sequence: dict[str, Any]
    fault: str


class DiagnoseReportRequest(BaseModel):
    session_id: str
    reading: str


class LoadSavedBoardRequest(BaseModel):
    folder: str


class DiagnoseAskRequest(BaseModel):
    sequence: dict[str, Any]
    message: str
    session_id: str | None = None
    selected_node_id: str | None = None


class SaveChatsRequest(BaseModel):
    chats: list[dict[str, Any]]


_BOARDVIEW_EXTS = {".brd", ".brd2", ".bdv", ".bvr", ".asc", ".cad", ".fz"}


class RenderSvgRequest(BaseModel):
    sequence: dict[str, Any]
    node_status: dict[str, str] = {}
    stage_filter: str = "ALL"
    side_filter: str = "ALL"


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "engine": "deterministic_zero_ai",
        "sample_board_available": SAMPLE_BRD_PATH.exists(),
    }


@app.get("/api/presets")
def list_presets() -> dict[str, Any]:
    return {
        "presets": get_presets(),
        "fault_profiles": FAULT_PROFILES,
    }


def _tokenize_stem(filename: str) -> list[str]:
    stem = pathlib.Path(filename).stem
    return [tok for tok in re.split(r"[\s_,;()\[\].]+", stem) if tok]


def _sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return cleaned or "uploaded_board"


def _derive_common_folder_name(bv_name: str, sch_name: str) -> str:
    """Derive a clean folder name from common non-generic words in both filenames."""
    bv_tokens = _tokenize_stem(bv_name)
    sch_tokens_lower = {tok.lower() for tok in _tokenize_stem(sch_name)}

    common: list[str] = []
    seen_lower: set[str] = set()
    for tok in bv_tokens:
        low = tok.lower()
        if len(low) <= 1 or low in _GENERIC_FILENAME_WORDS:
            continue
        if low in sch_tokens_lower and low not in seen_lower:
            seen_lower.add(low)
            common.append(tok)

    if common:
        return _sanitize_name("_".join(common))[:80]

    bv_stem = _sanitize_name(pathlib.Path(bv_name).stem)
    sch_stem = _sanitize_name(pathlib.Path(sch_name).stem)
    return _sanitize_name(f"{bv_stem}_{sch_stem}")[:80]


def _save_uploaded_pair(
    bv_name: str,
    raw_bv: bytes,
    sch_name: str,
    raw_sch: bytes,
) -> pathlib.Path:
    """Create common-word board folder and save both uploaded source files."""
    folder_name = _derive_common_folder_name(bv_name, sch_name)
    target_dir = DATA_BOARDS_DIR / folder_name
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_bv_name = pathlib.Path(bv_name).name or "boardview.brd"
    safe_sch_name = pathlib.Path(sch_name).name or "schematic.pdf"
    (target_dir / safe_bv_name).write_bytes(raw_bv)
    (target_dir / safe_sch_name).write_bytes(raw_sch)
    return target_dir


def _find_saved_pair(folder_dir: pathlib.Path) -> tuple[pathlib.Path | None, pathlib.Path | None]:
    bv_file: pathlib.Path | None = None
    sch_file: pathlib.Path | None = None
    for entry in sorted(folder_dir.iterdir()):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        if bv_file is None and ext in _BOARDVIEW_EXTS:
            bv_file = entry
        elif sch_file is None and ext == ".pdf":
            sch_file = entry
    return bv_file, sch_file


def _process_sources(
    raw_bv: bytes | None,
    bv_name: str | None,
    raw_sch: bytes | None,
    sch_name: str | None,
    board_name: str | None = None,
) -> dict[str, Any]:
    """Validate and parse boardview/schematic bytes into a power sequence map."""
    parsed_board: ParsedBoard | None = None
    parsed_schematic: ParsedSchematic | None = None

    if raw_bv is not None:
        if not raw_bv:
            raise HTTPException(status_code=422, detail="Boardview file is empty.")
        fname_bv = bv_name or "board.brd"
        parsed_board = parse_boardview_bytes(raw_bv, fname_bv)
        if len(parsed_board.parts) == 0 or len(parsed_board.nets) == 0:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Could not extract parts/nets from boardview '{fname_bv}'. "
                    "Verify the file is a valid .brd, .brd2, .cad (GenCAD), .asc, or .bdv boardview."
                ),
            )

    if raw_sch is not None:
        if not raw_sch:
            raise HTTPException(status_code=422, detail="Schematic PDF file is empty.")
        fname_sch = sch_name or "schematic.pdf"
        try:
            parsed_schematic = parse_schematic_pdf(raw_sch, fname_sch)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Failed to parse schematic PDF '{fname_sch}': {exc}",
            ) from exc
        if parsed_schematic.page_count == 0:
            raise HTTPException(status_code=422, detail="Schematic PDF has 0 pages.")

    if parsed_board is None or parsed_schematic is None:
        raise HTTPException(
            status_code=422,
            detail="Both a valid boardview and a selectable-text schematic PDF are required to trace power flow.",
        )

    if not parsed_schematic.has_selectable_text:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Schematic PDF '{parsed_schematic.filename}' appears scanned/image-only "
                "(no selectable pin text). Cannot verify power-flow direction."
            ),
        )

    seq = generate_sequence_from_sources(
        board=parsed_board,
        schematic=parsed_schematic,
        board_name=board_name,
    )
    if not seq.get("nodes"):
        raise HTTPException(
            status_code=422,
            detail="Files parsed, but zero recognizable power rails were found to map.",
        )
    pf = seq.get("power_flow") or {}
    if not pf.get("direction_verified"):
        raise HTTPException(
            status_code=422,
            detail=pf.get("warning") or "Power-flow direction could not be verified from schematic pin geometry and boardview.",
        )
    return seq


@app.get("/api/saved-boards")
def list_saved_boards() -> dict[str, Any]:
    """List saved board folders under data/boards/ for quick re-open on Step 0."""
    if not DATA_BOARDS_DIR.is_dir():
        return {"boards": []}

    folders = [d for d in DATA_BOARDS_DIR.iterdir() if d.is_dir()]
    folders.sort(key=lambda d: d.stat().st_mtime, reverse=True)

    boards: list[dict[str, Any]] = []
    for folder in folders:
        bv_file, sch_file = _find_saved_pair(folder)
        if not bv_file and not sch_file:
            continue
        boards.append(
            {
                "folder": folder.name,
                "boardview": bv_file.name if bv_file else None,
                "schematic": sch_file.name if sch_file else None,
            }
        )
    return {"boards": boards}


def _resolve_board_folder(folder_name: str) -> pathlib.Path:
    base_dir = DATA_BOARDS_DIR.resolve()
    target = (base_dir / folder_name).resolve()
    if target.parent != base_dir or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Saved board folder '{folder_name}' not found.")
    return target


def _load_board_chats(folder_dir: pathlib.Path) -> list[dict[str, Any]]:
    chat_file = folder_dir / "chats.json"
    if not chat_file.is_file():
        return []
    try:
        data = json.loads(chat_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_board_chats(folder_dir: pathlib.Path, chats: list[dict[str, Any]]) -> None:
    chat_file = folder_dir / "chats.json"
    chat_file.write_text(json.dumps(chats, indent=2), encoding="utf-8")


@app.post("/api/saved-boards/load")
def load_saved_board(req: LoadSavedBoardRequest) -> dict[str, Any]:
    """Load and analyze a previously saved board folder from data/boards/."""
    target = _resolve_board_folder(req.folder)

    bv_file, sch_file = _find_saved_pair(target)
    if not bv_file and not sch_file:
        raise HTTPException(status_code=404, detail=f"No boardview or schematic files found in '{req.folder}'.")

    raw_bv = bv_file.read_bytes() if bv_file else None
    raw_sch = sch_file.read_bytes() if sch_file else None
    seq = _process_sources(
        raw_bv=raw_bv,
        bv_name=bv_file.name if bv_file else None,
        raw_sch=raw_sch,
        sch_name=sch_file.name if sch_file else None,
        board_name=req.folder.replace("_", " "),
    )
    seq["saved_folder"] = str(target)
    seq["folder"] = target.name
    seq["chats"] = _load_board_chats(target)
    return seq


@app.put("/api/saved-boards/{folder_name}/chats")
def save_board_chats(folder_name: str, req: SaveChatsRequest) -> dict[str, Any]:
    """Persist chat threads alongside a saved board folder across browser/server sessions."""
    target = _resolve_board_folder(folder_name)
    _save_board_chats(target, req.chats)
    return {"ok": True, "count": len(req.chats)}


@app.post("/api/analyze")
async def analyze_sources(
    preset_id: str | None = Form(default=None),
    board_name: str | None = Form(default=None),
    boardview: UploadFile | None = File(default=None),
    schematic: UploadFile | None = File(default=None),
) -> dict[str, Any]:
    """Step 0 & Step 1: Validate boardview + schematic and generate deterministic SVG map."""
    if preset_id and not boardview and not schematic:
        try:
            return load_preset_sequence(preset_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    raw_bv = await boardview.read() if boardview is not None else None
    raw_sch = await schematic.read() if schematic is not None else None

    seq = _process_sources(
        raw_bv=raw_bv,
        bv_name=boardview.filename if boardview is not None else None,
        raw_sch=raw_sch,
        sch_name=schematic.filename if schematic is not None else None,
        board_name=board_name,
    )

    if boardview is not None and schematic is not None and raw_bv is not None and raw_sch is not None:
        saved_dir = _save_uploaded_pair(
            boardview.filename or "boardview.brd",
            raw_bv,
            schematic.filename or "schematic.pdf",
            raw_sch,
        )
        seq["saved_folder"] = str(saved_dir)
        seq["folder"] = saved_dir.name
        seq["chats"] = _load_board_chats(saved_dir)

    return seq


@app.post("/api/sequence/svg")
def render_svg_endpoint(req: RenderSvgRequest) -> Response:
    """Re-render real boardview SVG map with active stage tab, side filter, and probe statuses."""
    svg_text = render_power_sequence_svg(
        req.sequence,
        req.node_status,
        stage_filter=req.stage_filter,
        side_filter=req.side_filter,
    )
    return Response(content=svg_text, media_type="image/svg+xml")


@app.post("/api/diagnose/start")
def diagnose_start(req: DiagnoseStartRequest) -> dict[str, Any]:
    """Step 2: Start guided bench technician walkthrough (returns ONLY step 1 measurement)."""
    if not req.sequence or not req.sequence.get("nodes"):
        raise HTTPException(status_code=400, detail="Valid power sequence with nodes is required.")
    sess = engine.start_session(req.sequence, req.fault)
    return sess.public_state()


@app.post("/api/diagnose/report")
def diagnose_report(req: DiagnoseReportRequest) -> dict[str, Any]:
    """Step 2: Report current measurement reading and receive ONLY the next single step or diagnosis."""
    if not req.reading.strip():
        raise HTTPException(status_code=400, detail="Measurement reading cannot be empty.")
    try:
        sess = engine.report_reading(req.session_id, req.reading)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return sess.public_state()


@app.get("/api/diagnose/session/{session_id}")
def diagnose_get(session_id: str) -> dict[str, Any]:
    sess = engine.sessions.get(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    return sess.public_state()


@app.post("/api/diagnose/ask")
def diagnose_ask(req: DiagnoseAskRequest) -> dict[str, Any]:
    """Answer a diagnostic question or advance guided fault walkthrough for the loaded sequence."""
    if not req.sequence or not req.sequence.get("nodes"):
        raise HTTPException(status_code=400, detail="Valid power sequence with nodes is required.")
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Question cannot be empty.")
    return engine.answer_question(
        req.sequence,
        req.message,
        session_id=req.session_id,
        selected_node_id=req.selected_node_id,
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/board/{folder_name}", response_class=HTMLResponse)
def board_page(folder_name: str) -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
