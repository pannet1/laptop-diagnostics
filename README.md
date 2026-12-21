# Laptop Diagnostics — Interactive Power Sequence & Bench Diagnostics

Interactive laptop motherboard diagnostic workbench combining:

1. **Step 1 — Interactive Power Sequence Diagram**: Parses uploaded boardviews (`.brd`, `.brd2`, `.asc`, `.bdv`, `.bvr`) and schematic PDFs (`pypdf`)—or loads verified presets including `PCBView/sample.brd`, Lenovo IdeaPad 5 15ITL05, and Apple MacBook Pro A1708 (`820-00840`)—to render an ACPI-staged power sequence DAG (`G3` → `S5` → `S3` → `S0` → `eDP / Display`).
2. **Step 2 — Interactive Bench Technician (One Probe at a Time)**: Walks through the generated power sequence diagram for a given fault symptom, issuing **strictly one measurement at a time** (Component, Pin, Multimeter Mode, Safety Warning) and branching dynamically after each reported reading until the faulty rail/component is isolated.
3. **Integrated PCBView WASM**: Mounts the browser-based OpenBoardView WASM viewer from `../PCBView` at `/pcbview/` and automatically loads uploaded boardview files directly into the embedded canvas.

## Run

```bash
chmod +x run.sh
./run.sh
# Open http://127.0.0.1:8040
```

## Test

```bash
uv run pytest -v
```
