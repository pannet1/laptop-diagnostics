(() => {
  const state = {
    sequence: null,
    selectedNodeId: null,
    nodeStatus: {},
    session: null,
    currentFolder: null,
    chats: [], // [{ id, title, question, sessionId, probeIds, focusNodeId, note, tone }]
    activeChatId: null,
    stageFilter: "G3_INPUT",
    dmmMode: "dc",
    uploadedBoardFile: null,
    uploadedSchematicFile: null,
    showExpectedSpec: false,
    showFlowPaths: false,
    // Interactive PCB boardview pan/zoom transform: screen = pan + board * zoom
    zoom: 1.0,
    fitZoom: 1.0,
    panX: 0,
    panY: 0,
    projMeta: null,
    seqTargets: [], // [{seqNum, node, part, bx, by, accent}]
  };

  const els = {
    homeScreen: document.getElementById("home-screen"),
    workbenchScreen: document.getElementById("workbench-screen"),
    step0Form: document.getElementById("step0-form"),
    schFile: document.getElementById("sch-file"),
    bvFile: document.getElementById("bv-file"),
    schSlot: document.getElementById("sch-slot"),
    bvSlot: document.getElementById("bv-slot"),
    schFilename: document.getElementById("sch-filename"),
    bvFilename: document.getElementById("bv-filename"),
    step0Error: document.getElementById("step0-error"),
    generateBtn: document.getElementById("generate-btn"),
    savedBoardsSection: document.getElementById("saved-boards-section"),
    savedBoardsList: document.getElementById("saved-boards-list"),
    backHomeBtn: document.getElementById("back-home-btn"),
    step0SummaryLine: document.getElementById("step0-summary-line"),
    boardName: document.getElementById("diagram-board-name"),
    powerFlowPill: document.getElementById("power-flow-pill"),
    powerFlowBanner: document.getElementById("power-flow-banner"),
    seqTabs: document.getElementById("seq-tabs"),
    activeSidePill: document.getElementById("active-side-pill"),
    viewport: document.getElementById("diagram-viewport"),
    pcbSvg: document.getElementById("pcb-board-svg"),
    markersSvg: document.getElementById("markers-overlay-svg"),
    downloadSvgBtn: document.getElementById("download-svg-btn"),
    nodeInspector: document.getElementById("node-inspector"),
    prevStepBtn: document.getElementById("prev-step-btn"),
    passNextBtn: document.getElementById("pass-next-btn"),
    failStepBtn: document.getElementById("fail-step-btn"),
    dmmBar: document.getElementById("dmm-bar"),
    zoomInBtn: document.getElementById("zoom-in-btn"),
    zoomOutBtn: document.getElementById("zoom-out-btn"),
    zoomResetBtn: document.getElementById("zoom-reset-btn"),
    chatForm: document.getElementById("diag-chat-form"),
    chatInput: document.getElementById("diag-chat-input"),
    chatSendBtn: document.getElementById("diag-chat-send-btn"),
    chatThreadsWrap: document.getElementById("chat-threads-wrap"),
    chatThreads: document.getElementById("chat-threads"),
    chatNewBtn: document.getElementById("chat-new-btn"),
  };

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function updateSubmitEnabled() {
    els.generateBtn.disabled = !(state.uploadedBoardFile && state.uploadedSchematicFile);
  }

  // Coordinate projection from raw board coordinates into normalized 0..1000 x 0..H board space
  function computeBoardProjection(geom) {
    if (!geom || !geom.bounds) {
      return { baseW: 1000, baseH: 650, proj: (x, y) => [x, y] };
    }
    const [minX, minY, maxX, maxY] = geom.bounds.map(Number);
    const bw = Math.max(1, maxX - minX);
    const bh = Math.max(1, maxY - minY);
    const rotate90 = bh > bw * 1.15;
    const srcW = rotate90 ? bh : bw;
    const srcH = rotate90 ? bw : bh;
    const baseW = 1000;
    const baseH = (srcH / srcW) * baseW;

    const proj = (x, y) => {
      let nx, ny;
      if (rotate90) {
        nx = (y - minY) / bh;
        ny = 1 - (x - minX) / bw;
      } else {
        nx = (x - minX) / bw;
        ny = 1 - (y - minY) / bh;
      }
      return [nx * baseW, ny * baseH];
    };
    return { baseW, baseH, proj };
  }

  function fitBoardToViewport() {
    if (!state.projMeta) return;
    const rect = els.viewport.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const availW = Math.max(200, rect.width - 40);
    const availH = Math.max(200, rect.height - 48);
    const z = Math.min(availW / state.projMeta.baseW, availH / state.projMeta.baseH);
    state.fitZoom = z;
    state.zoom = z;
    state.panX = (rect.width - state.projMeta.baseW * z) / 2;
    state.panY = (rect.height - 20 - state.projMeta.baseH * z) / 2;
    applyBoardTransform();
  }

  function focusComponentOnBoard(bx, by) {
    const rect = els.viewport.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const targetZoom = Math.max(state.zoom, state.fitZoom * 2.6);
    state.zoom = Math.min(state.fitZoom * 14, targetZoom);
    state.panX = rect.width / 2 - bx * state.zoom;
    state.panY = (rect.height - 20) / 2 - by * state.zoom;
    applyBoardTransform();
  }

  function applyBoardTransform() {
    const world = document.getElementById("pcb-world");
    if (world) {
      world.setAttribute("transform", `translate(${state.panX.toFixed(2)} ${state.panY.toFixed(2)}) scale(${state.zoom.toFixed(4)})`);
    }
    const relPct = state.fitZoom > 0 ? Math.round((state.zoom / state.fitZoom) * 100) : 100;
    els.zoomResetBtn.textContent = `${relPct}%`;

    // Toggle high-detail zoom labels without resizing the outer gutters!
    const labelsLayer = document.getElementById("pcb-zoom-labels");
    if (labelsLayer) {
      const showDetail = state.zoom >= state.fitZoom * 1.9;
      labelsLayer.style.display = showDetail ? "block" : "none";
      if (showDetail) {
        const inv = 1 / state.zoom;
        labelsLayer.querySelectorAll("text").forEach((t) => {
          const bx = parseFloat(t.dataset.bx);
          const by = parseFloat(t.dataset.by);
          t.setAttribute("transform", `translate(${bx} ${by}) scale(${inv.toFixed(4)})`);
        });
      }
    }
    updateMarkersOverlay();
  }

  // Wheel Zoom anchored at mouse cursor
  els.pcbSvg.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      if (!state.projMeta) return;
      const rect = els.viewport.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      const minZ = state.fitZoom * 0.45;
      const maxZ = state.fitZoom * 16;
      const nextZ = Math.max(minZ, Math.min(maxZ, state.zoom * factor));
      const bx = (mx - state.panX) / state.zoom;
      const by = (my - state.panY) / state.zoom;
      state.zoom = nextZ;
      state.panX = mx - bx * nextZ;
      state.panY = my - by * nextZ;
      applyBoardTransform();
    },
    { passive: false }
  );

  // Click + Drag Pan
  let dragState = null;
  els.pcbSvg.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    dragState = {
      startX: e.clientX,
      startY: e.clientY,
      origPanX: state.panX,
      origPanY: state.panY,
      moved: false,
    };
    els.pcbSvg.classList.add("dragging");
  });

  window.addEventListener("mousemove", (e) => {
    if (!dragState) return;
    const dx = e.clientX - dragState.startX;
    const dy = e.clientY - dragState.startY;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) dragState.moved = true;
    state.panX = dragState.origPanX + dx;
    state.panY = dragState.origPanY + dy;
    applyBoardTransform();
  });

  window.addEventListener("mouseup", () => {
    if (!dragState) return;
    dragState = null;
    els.pcbSvg.classList.remove("dragging");
  });

  function zoomAroundCenter(factor) {
    if (!state.projMeta) return;
    const rect = els.viewport.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = (rect.height - 20) / 2;
    const nextZ = Math.max(state.fitZoom * 0.45, Math.min(state.fitZoom * 16, state.zoom * factor));
    const bx = (cx - state.panX) / state.zoom;
    const by = (cy - state.panY) / state.zoom;
    state.zoom = nextZ;
    state.panX = cx - bx * nextZ;
    state.panY = cy - by * nextZ;
    applyBoardTransform();
  }

  els.zoomInBtn.addEventListener("click", () => zoomAroundCenter(1.3));
  els.zoomOutBtn.addEventListener("click", () => zoomAroundCenter(1 / 1.3));
  els.zoomResetBtn.addEventListener("click", () => fitBoardToViewport());

  els.bvFile.addEventListener("change", (e) => {
    const f = e.target.files[0];
    if (!f) return;
    state.uploadedBoardFile = f;
    els.bvSlot.classList.add("loaded");
    els.bvFilename.textContent = f.name;
    els.step0Error.style.display = "none";
    updateSubmitEnabled();
  });

  els.schFile.addEventListener("change", (e) => {
    const f = e.target.files[0];
    if (!f) return;
    state.uploadedSchematicFile = f;
    els.schSlot.classList.add("loaded");
    els.schFilename.textContent = f.name;
    els.step0Error.style.display = "none";
    updateSubmitEnabled();
  });

  function showHomeScreen({ pushUrl = true } = {}) {
    els.workbenchScreen.style.display = "none";
    els.homeScreen.style.display = "flex";
    if (pushUrl && window.location.pathname !== "/") {
      window.history.pushState({}, "", "/");
    }
    loadSavedBoards();
  }

  els.backHomeBtn.addEventListener("click", () => showHomeScreen({ pushUrl: true }));

  function openSequenceWorkbench(seq, { pushUrl = true } = {}) {
    state.sequence = seq;
    state.nodeStatus = {};
    (seq.nodes || []).forEach((n) => {
      state.nodeStatus[n.id] = "untested";
    });
    state.session = null;
    state.currentFolder = seq.folder || null;
    state.chats = Array.isArray(seq.chats) ? seq.chats : [];
    state.activeChatId = null;
    if (els.chatInput) els.chatInput.value = "";
    const firstStage = (seq.stages || []).find((s) => (seq.nodes || []).some((n) => n.stage === s.id));
    state.stageFilter = firstStage ? firstStage.id : (seq.nodes?.[0]?.stage || "G3_INPUT");
    const firstInStage = (seq.nodes || []).find((n) => n.stage === state.stageFilter);
    state.selectedNodeId = firstInStage ? firstInStage.id : (seq.nodes?.[0]?.id || null);
    state.projMeta = computeBoardProjection(seq.board_geometry);

    const bv = seq.sources?.boardview;
    const sch = seq.sources?.schematic;
    const parts = [];
    if (bv) parts.push(`${bv.format}: ${bv.parts_count} parts, ${bv.nets_count} nets`);
    if (sch) parts.push(`PDF: ${sch.page_count}p, ${sch.rails_count} rails, ${sch.ics_count} ICs`);
    els.step0SummaryLine.textContent = parts.join(" · ") || "Boardview & Schematic";
    els.boardName.textContent = seq.board_name || "Power Sequence Map";

    if (pushUrl && seq.folder) {
      const targetPath = `/board/${encodeURIComponent(seq.folder)}`;
      if (window.location.pathname !== targetPath) {
        window.history.pushState({ folder: seq.folder }, "", targetPath);
      }
    }

    els.homeScreen.style.display = "none";
    els.workbenchScreen.style.display = "flex";

    state.showFlowPaths = false;
    renderPowerFlowBanner();
    renderSeqTabs();
    renderChatThreads();
    renderInteractiveBoard({ resetView: true });
    renderInspector();
  }

  function renderPowerFlowBanner() {
    const pf = state.sequence?.power_flow || {};
    const verified = Boolean(pf.direction_verified);
    const edges = Array.isArray(pf.edges) ? pf.edges : [];

    if (els.powerFlowPill) {
      els.powerFlowPill.style.display = "inline-flex";
      els.powerFlowPill.className = `flow-mode-pill ${verified ? "verified" : "unverified"}`;
      els.powerFlowPill.textContent = verified
        ? `Pin-to-Pin Flow (${pf.regulators_count || 0} ICs · ${pf.mosfets_count || 0} FETs · ${edges.length} paths)`
        : "Power Flow Unverified";
    }

    if (!els.powerFlowBanner) return;
    els.powerFlowBanner.style.display = "block";
    if (verified) {
      els.powerFlowBanner.className = "power-flow-banner advanced";
      els.powerFlowBanner.innerHTML = `
        <div class="flow-banner-head">
          <span>Verified Pin-to-Pin Flow (${pf.regulators_count || 0} ICs, ${pf.mosfets_count || 0} MOSFETs, ${edges.length} paths)</span>
          <button type="button" class="flow-toggle-btn ${state.showFlowPaths ? "active" : ""}" id="flow-toggle-btn">${state.showFlowPaths ? "Hide Paths" : "Show Paths"}</button>
        </div>
      `;
      const toggleBtn = document.getElementById("flow-toggle-btn");
      if (toggleBtn) {
        toggleBtn.addEventListener("click", () => {
          state.showFlowPaths = !state.showFlowPaths;
          renderPowerFlowBanner();
          renderInspector();
          updateMarkersOverlay();
        });
      }
    } else {
      els.powerFlowBanner.className = "power-flow-banner warn";
      const msg = pf.warning || "Power direction cannot be determined from current files — showing structural net map only.";
      els.powerFlowBanner.innerHTML = `<div><b>Warning:</b> ${esc(msg)}</div>`;
    }
  }

  async function openSavedBoard(folder, btn, { pushUrl = true } = {}) {
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Loading...";
    }
    els.step0Error.style.display = "none";
    try {
      const res = await fetch("/api/saved-boards/load", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Failed to load saved board." }));
        els.step0Error.textContent = err.detail || "Failed to load saved board.";
        els.step0Error.style.display = "block";
        return false;
      }
      const seq = await res.json();
      openSequenceWorkbench(seq, { pushUrl });
      return true;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Open";
      }
    }
  }

  async function loadSavedBoards() {
    if (!els.savedBoardsSection || !els.savedBoardsList) return;
    try {
      const res = await fetch("/api/saved-boards");
      if (!res.ok) return;
      const data = await res.json();
      const boards = data.boards || [];
      if (!boards.length) {
        els.savedBoardsSection.style.display = "none";
        els.savedBoardsList.innerHTML = "";
        return;
      }
      els.savedBoardsSection.style.display = "flex";
      els.savedBoardsList.innerHTML = boards
        .map((b) => {
          const files = [b.boardview, b.schematic].filter(Boolean).join(" + ");
          return `
            <div class="saved-board-row">
              <div class="saved-board-info">
                <div class="saved-board-title">${esc(b.folder)}</div>
                <div class="saved-board-files" title="${esc(files)}">${esc(files)}</div>
              </div>
              <button type="button" class="btn btn-primary saved-open-btn" data-folder="${esc(b.folder)}">Open</button>
            </div>
          `;
        })
        .join("");

      els.savedBoardsList.querySelectorAll(".saved-open-btn").forEach((btn) => {
        btn.addEventListener("click", () => openSavedBoard(btn.dataset.folder, btn));
      });
    } catch (_err) {
      // Ignore transient fetch issues on initial render
    }
  }

  function routeBoardFolderFromUrl() {
    const m = window.location.pathname.match(/^\/board\/([^/]+)\/?$/);
    return m ? decodeURIComponent(m[1]) : null;
  }

  window.addEventListener("popstate", async () => {
    const folder = routeBoardFolderFromUrl();
    if (folder) {
      const ok = await openSavedBoard(folder, null, { pushUrl: false });
      if (!ok) showHomeScreen({ pushUrl: true });
    } else {
      showHomeScreen({ pushUrl: false });
    }
  });

  async function init() {
    const folder = routeBoardFolderFromUrl();
    if (folder) {
      const ok = await openSavedBoard(folder, null, { pushUrl: false });
      if (ok) return;
      showHomeScreen({ pushUrl: true });
      return;
    }
    await loadSavedBoards();
  }

  els.step0Form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.uploadedBoardFile || !state.uploadedSchematicFile) return;

    els.generateBtn.disabled = true;
    els.generateBtn.textContent = "Processing Boardview & Schematic...";
    els.step0Error.style.display = "none";

    try {
      const form = new FormData();
      form.append("boardview", state.uploadedBoardFile);
      form.append("schematic", state.uploadedSchematicFile);

      const res = await fetch("/api/analyze", { method: "POST", body: form });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Processing failed." }));
        els.step0Error.textContent = err.detail || "Failed to process input files.";
        els.step0Error.style.display = "block";
        return;
      }

      const seq = await res.json();
      openSequenceWorkbench(seq);
    } finally {
      updateSubmitEnabled();
      els.generateBtn.textContent = "Process Files & Generate Power Sequence SVG";
    }
  });

  function getVisibleNodes() {
    const seq = state.sequence;
    if (!seq) return [];
    const nodes = seq.nodes || [];
    const activeChat = state.chats.find((c) => c.id === state.activeChatId);
    if (activeChat && Array.isArray(activeChat.probeIds) && activeChat.probeIds.length) {
      const byId = {};
      nodes.forEach((n) => {
        byId[n.id] = n;
      });
      const mapped = activeChat.probeIds.map((id) => byId[id]).filter(Boolean);
      if (mapped.length) return mapped;
    }
    return nodes.filter((n) => state.stageFilter === "ALL" || n.stage === state.stageFilter);
  }

  function renderSeqTabs() {
    const seq = state.sequence;
    if (!seq) return;
    const nodes = seq.nodes || [];
    const tabs = (seq.stages || [])
      .map((s) => ({
        id: s.id,
        label: s.label,
        count: nodes.filter((n) => n.stage === s.id).length,
      }))
      .filter((t) => t.count > 0);

    if (tabs.length && !tabs.some((t) => t.id === state.stageFilter)) {
      state.stageFilter = tabs[0].id;
    }

    const highlightStage = !state.activeChatId;

    els.seqTabs.innerHTML = tabs
      .map(
        (t) => `
          <button type="button" class="seq-tab-btn ${highlightStage && state.stageFilter === t.id ? "active" : ""}" data-stage="${esc(t.id)}">
            <span>${esc(t.label)}</span>
            <span class="seq-tab-count">(${t.count})</span>
          </button>
        `
      )
      .join("");

    els.seqTabs.querySelectorAll(".seq-tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeChatId = null;
        state.session = null;
        state.stageFilter = btn.dataset.stage;
        const firstInTab = nodes.find((n) => n.stage === state.stageFilter);
        if (firstInTab) {
          state.selectedNodeId = firstInTab.id;
        }
        renderSeqTabs();
        renderChatThreads();
        renderInteractiveBoard({ resetView: false });
        renderInspector();
      });
    });
  }

  function getActiveSide() {
    const node = (state.sequence?.nodes || []).find((n) => n.id === state.selectedNodeId);
    const raw = (node?.side || "Top").toUpperCase();
    return raw === "BOTTOM" ? "BOTTOM" : "TOP";
  }

  function renderInteractiveBoard({ resetView = false } = {}) {
    const seq = state.sequence;
    if (!seq) return;
    const geom = seq.board_geometry;
    const meta = state.projMeta || computeBoardProjection(geom);
    state.projMeta = meta;

    const stageMeta = {};
    (seq.stages || []).forEach((s) => {
      stageMeta[s.id] = s;
    });

    const visibleNodes = getVisibleNodes();

    const partsList = geom?.parts || [];
    const partsByName = {};
    partsList.forEach((p) => {
      partsByName[p.n] = p;
    });

    // Resolve each visible sequence node to its real physical PCB component + pin coordinates
    const seqTargets = [];
    visibleNodes.forEach((n, idx) => {
      const compRaw = (n.component || "").split(" ")[0].trim();
      let targetPart = partsByName[compRaw] || null;
      if (!targetPart) {
        const rc = n.real_components || {};
        for (const k of ["fuses", "inductors", "jumpers", "connectors", "mosfets", "ics"]) {
          for (const cand of rc[k] || []) {
            if (partsByName[cand]) {
              targetPart = partsByName[cand];
              break;
            }
          }
          if (targetPart) break;
        }
      }
      if (!targetPart) {
        for (const pinItem of n.boardview_pins || []) {
          if (partsByName[pinItem.part]) {
            targetPart = partsByName[pinItem.part];
            break;
          }
        }
      }

      let bx = meta.baseW / 2;
      let by = meta.baseH / 2;
      const hasPart = Boolean(targetPart);
      if (targetPart) {
        [bx, by] = meta.proj(Number(targetPart.cx), Number(targetPart.cy));
      }

      const st = state.nodeStatus[n.id] || "untested";
      let accent = "#334155";
      if (st === "pass") accent = "#10b981";
      else if (st === "fail") accent = "#ef4444";

      const pinDots = [];
      (n.boardview_pins || []).slice(0, 16).forEach((pinItem) => {
        if (pinItem.x == null || pinItem.y == null) return;
        const [px, py] = meta.proj(Number(pinItem.x), Number(pinItem.y));
        pinDots.push({
          bx: px,
          by: py,
          pin: pinItem.pin || "",
          role: pinItem.role || "",
          net: pinItem.net || "",
        });
      });

      const rawAnchors = n.pin_anchors || {};
      const projAnchor = (a, fallbackLabel) => {
        if (a && a.x != null && a.y != null) {
          const [ax, ay] = meta.proj(Number(a.x), Number(a.y));
          return { bx: ax, by: ay, pin: a.pin || "", label: a.label || fallbackLabel, net: a.net || "" };
        }
        return { bx, by, pin: "", label: fallbackLabel, net: n.rail || "" };
      };
      const pinAnchors = {
        in: projAnchor(rawAnchors.in, "IN"),
        out: projAnchor(rawAnchors.out, "OUT"),
        gate: rawAnchors.gate ? projAnchor(rawAnchors.gate, "G") : null,
      };

      seqTargets.push({ seqNum: idx + 1, node: n, part: targetPart, hasPart, bx, by, st, accent, pinDots, pinAnchors });
    });
    state.seqTargets = seqTargets;

    // Build zoomable PCB SVG world
    const worldParts = [];
    if (geom?.outline?.length >= 3) {
      const pts = geom.outline.map(([ox, oy]) => {
        const [px, py] = meta.proj(Number(ox), Number(oy));
        return `${px.toFixed(1)},${py.toFixed(1)}`;
      }).join(" ");
      worldParts.push(`<polygon points="${pts}" fill="#07251a" stroke="#ca8a04" stroke-width="2" vector-effect="non-scaling-stroke"/>`);
    } else {
      worldParts.push(`<rect x="0" y="0" width="${meta.baseW}" height="${meta.baseH}" fill="#07251a" stroke="#1e4d3b" stroke-width="1.5" vector-effect="non-scaling-stroke"/>`);
    }

    const baseTop = [];
    const baseBot = [];
    const sideU = getActiveSide();
    if (els.activeSidePill) {
      els.activeSidePill.textContent = sideU === "BOTTOM" ? "Bottom Side" : "Top Side";
    }
    partsList.forEach((p) => {
      const pside = (p.s || "Top").toUpperCase();
      if (pside !== "BOTH" && pside !== sideU) return;
      const [x1, y1] = meta.proj(Number(p.x1), Number(p.y1));
      const [x2, y2] = meta.proj(Number(p.x2), Number(p.y2));
      const rx = Math.min(x1, x2);
      const ry = Math.min(y1, y2);
      const rw = Math.max(1.2, Math.abs(x2 - x1));
      const rh = Math.max(1.2, Math.abs(y2 - y1));
      const r = `<rect x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" width="${rw.toFixed(1)}" height="${rh.toFixed(1)}"/>`;
      if (pside === "BOTTOM") baseBot.push(r);
      else baseTop.push(r);
    });

    if (baseBot.length) {
      worldParts.push(`<g fill="#0f1f3a" stroke="#1e3a6e" stroke-width="0.7" vector-effect="non-scaling-stroke" opacity="0.75">${baseBot.join("")}</g>`);
    }
    if (baseTop.length) {
      worldParts.push(`<g fill="#0e3b28" stroke="#1f6f4d" stroke-width="0.8" vector-effect="non-scaling-stroke" opacity="0.9">${baseTop.join("")}</g>`);
    }

    // Highlight selected test point's component footprint cleanly (pin dots stay fixed-size in overlay)
    const hlGroup = [];
    const zoomLabels = [];
    seqTargets.forEach((t) => {
      const isSel = t.node.id === state.selectedNodeId;
      if (isSel && t.part) {
        const [x1, y1] = meta.proj(Number(t.part.x1), Number(t.part.y1));
        const [x2, y2] = meta.proj(Number(t.part.x2), Number(t.part.y2));
        const rx = Math.min(x1, x2) - 2;
        const ry = Math.min(y1, y2) - 2;
        const rw = Math.max(4, Math.abs(x2 - x1) + 4);
        const rh = Math.max(4, Math.abs(y2 - y1) + 4);
        hlGroup.push(
          `<rect class="pcb-hit" data-node-id="${esc(t.node.id)}" x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" ` +
            `width="${rw.toFixed(1)}" height="${rh.toFixed(1)}" rx="1.5" fill="#f59e0b" fill-opacity="0.32" ` +
            `stroke="#f59e0b" stroke-width="2.4" vector-effect="non-scaling-stroke" style="cursor:pointer;"/>`
        );
      }

      zoomLabels.push(
        `<text data-bx="${t.bx.toFixed(1)}" data-by="${(t.by - 2).toFixed(1)}" x="0" y="-12" text-anchor="middle" ` +
          `fill="${isSel ? "#f59e0b" : "#e5e7eb"}" font-size="11" font-weight="700" font-family="ui-monospace,monospace" ` +
          `stroke="#050b08" stroke-width="3" paint-order="stroke">${esc(t.node.component)}</text>`
      );
    });

    worldParts.push(`<g>${hlGroup.join("")}</g>`);
    worldParts.push(`<g id="pcb-zoom-labels" style="display:none;pointer-events:none;">${zoomLabels.join("")}</g>`);

    els.pcbSvg.innerHTML = `<g id="pcb-world">${worldParts.join("")}</g>`;

    els.pcbSvg.querySelectorAll(".pcb-hit").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        selectNode(el.dataset.nodeId, { panTo: false });
      });
    });

    if (resetView) {
      requestAnimationFrame(() => fitBoardToViewport());
    } else {
      requestAnimationFrame(() => applyBoardTransform());
    }
  }

  // Renders ONLY clickable circled numbers directly over the real PCB test points (fixed screen size)
  function updateMarkersOverlay() {
    const vpRect = els.viewport.getBoundingClientRect();
    if (!vpRect.width || !vpRect.height) return;
    els.markersSvg.setAttribute("viewBox", `0 0 ${vpRect.width} ${vpRect.height}`);

    const markers = [];
    const flowVerified = Boolean(state.sequence?.power_flow?.direction_verified);
    markers.push(
      `<defs>` +
        `<marker id="overlay-flow-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#10b981"/></marker>` +
        `<marker id="overlay-seq-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#f59e0b"/></marker>` +
      `</defs>`
    );

    const ordered = [...(state.seqTargets || [])].sort((a, b) =>
      a.node.id === state.selectedNodeId ? 1 : b.node.id === state.selectedNodeId ? -1 : 0
    );

    const roleStyle = (role) => {
      if (role === "G" || role === "GH" || role === "GL") return { fill: "#a855f7", fg: "#ffffff", label: role };
      if (role === "S") return { fill: "#38bdf8", fg: "#060c09", label: "S" };
      if (role === "D") return { fill: "#10b981", fg: "#060c09", label: "D" };
      if (role === "OUT") return { fill: "#10b981", fg: "#060c09", label: "O" };
      if (role === "IN" || role === "SW" || role === "+") return { fill: "#fde047", fg: "#060c09", label: role === "SW" ? "SW" : "I" };
      if (role === "GND") return { fill: "#475569", fg: "#e2e8f0", label: "−" };
      return { fill: "#fde047", fg: "#060c09", label: "" };
    };

    const activeSide = getActiveSide();
    const isOnActiveSide = (t) => {
      if (!t || !t.hasPart) return false;
      const s = String(t.node.side || t.part?.s || "Top").toUpperCase();
      return s === "BOTH" || s === activeSide;
    };

    if (state.showFlowPaths) {
      // Draw pin-to-pin flow arrows ONLY between real parts on the active PCB side (never into empty space)
      const byId = {};
      (state.seqTargets || []).forEach((t) => {
        byId[t.node.id] = t;
      });
      (state.seqTargets || []).forEach((t) => {
        if (!isOnActiveSide(t)) return;
        (t.node.parents || []).forEach((pid) => {
          const src = byId[pid];
          if (!src || !isOnActiveSide(src)) return;
          const srcAnchor = src.pinAnchors?.out || { bx: src.bx, by: src.by };
          const dstAnchor = t.pinAnchors?.in || { bx: t.bx, by: t.by };
          const x1 = state.panX + srcAnchor.bx * state.zoom;
          const y1 = state.panY + srcAnchor.by * state.zoom;
          const x2 = state.panX + dstAnchor.bx * state.zoom;
          const y2 = state.panY + dstAnchor.by * state.zoom;
          const dx = x2 - x1;
          const dy = y2 - y1;
          const dist = Math.hypot(dx, dy);
          if (dist < 10) return;
          const pad = Math.min(8, dist * 0.2);
          const sx = x1 + (dx / dist) * pad;
          const sy = y1 + (dy / dist) * pad;
          const ex = x2 - (dx / dist) * pad;
          const ey = y2 - (dy / dist) * pad;
          const isEdgeVerified = flowVerified && (t.node.flow_verified || src.node.stage === "G3_INPUT");
          const stroke = isEdgeVerified ? "#10b981" : "#f59e0b";
          const markerId = isEdgeVerified ? "overlay-flow-arrow" : "overlay-seq-arrow";
          const dash = isEdgeVerified ? "" : ` stroke-dasharray="4 3"`;
          markers.push(
            `<line x1="${sx.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${ex.toFixed(1)}" y2="${ey.toFixed(1)}" ` +
              `stroke="${stroke}" stroke-width="${isEdgeVerified ? "1.8" : "1.4"}"${dash} stroke-opacity="0.82" marker-end="url(#${markerId})" style="pointer-events:none;"/>`
          );
        });
      });

      // Draw internal pin-to-pin conducting line + S/D/G/GH/GL/SW pin badges across active-side components
      ordered.forEach((t) => {
        if (!isOnActiveSide(t)) return;
        const isSel = t.node.id === state.selectedNodeId;
        const isMosfet = String(t.node.role || "").startsWith("MOSFET") || t.part?.k === "mosfet";
        const inA = t.pinAnchors?.in;
        const outA = t.pinAnchors?.out;
        if (inA && outA && (Math.abs(outA.bx - inA.bx) > 0.5 || Math.abs(outA.by - inA.by) > 0.5)) {
          const ix = state.panX + inA.bx * state.zoom;
          const iy = state.panY + inA.by * state.zoom;
          const ox = state.panX + outA.bx * state.zoom;
          const oy = state.panY + outA.by * state.zoom;
          markers.push(
            `<line x1="${ix.toFixed(1)}" y1="${iy.toFixed(1)}" x2="${ox.toFixed(1)}" y2="${oy.toFixed(1)}" ` +
              `stroke="#38bdf8" stroke-width="${isSel ? "2.2" : "1.4"}" stroke-opacity="0.88" style="pointer-events:none;"/>`
          );
        }

        if (!isSel && !isMosfet) return;

        (t.pinDots || []).forEach((pd) => {
          const px = state.panX + pd.bx * state.zoom;
          const py = state.panY + pd.by * state.zoom;
          if (px < -12 || px > vpRect.width + 12 || py < -12 || py > vpRect.height + 12) return;
          const rs = roleStyle(pd.role);
          const showLetter = Boolean(rs.label);
          const rDot = showLetter ? (isSel ? 6.2 : 5.0) : 3.2;
          markers.push(
            `<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${rDot}" fill="${rs.fill}" stroke="#050b08" stroke-width="1" style="pointer-events:none;"/>`
          );
          if (showLetter) {
            markers.push(
              `<text x="${px.toFixed(1)}" y="${(py + 2.2).toFixed(1)}" text-anchor="middle" fill="${rs.fg}" font-size="${rs.label.length > 1 ? 5.2 : 6.5}" font-weight="800" font-family="ui-monospace,monospace" style="pointer-events:none;">${esc(rs.label)}</text>`
            );
          }
        });
      });
    } else {
      // When paths are hidden, keep only subtle pin dots for the selected step
      const selTarget = ordered.find((t) => t.node.id === state.selectedNodeId && isOnActiveSide(t));
      if (selTarget && selTarget.pinDots) {
        selTarget.pinDots.forEach((pd) => {
          const px = state.panX + pd.bx * state.zoom;
          const py = state.panY + pd.by * state.zoom;
          if (px < -10 || px > vpRect.width + 10 || py < -10 || py > vpRect.height + 10) return;
          markers.push(
            `<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="3" fill="#fde047" stroke="#050b08" stroke-width="1" style="pointer-events:none;"/>`
          );
        });
      }
    }

    // Offset step number badge slightly above-left for active-side components only
    ordered.forEach((t) => {
      if (!isOnActiveSide(t)) return;
      const cx = state.panX + t.bx * state.zoom;
      const cy = state.panY + t.by * state.zoom;
      const sx = cx - 13;
      const sy = cy - 14;
      if (sx < -25 || sx > vpRect.width + 25 || sy < -25 || sy > vpRect.height + 25) return;

      const isSel = t.node.id === state.selectedNodeId;
      const isMeaningfulStatus = t.st === "pass" || t.st === "fail";
      const fill = isSel ? "#f59e0b" : (isMeaningfulStatus ? t.accent : "#111827");
      const stroke = isSel ? "#ffffff" : t.accent;
      const textFill = (isSel || isMeaningfulStatus) ? "#0b0f17" : "#e5e7eb";
      const r = isSel ? 10.5 : 8.5;

      markers.push(`<g class="pin-marker" data-node-id="${esc(t.node.id)}">`);
      markers.push(
        `<line x1="${sx.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${cy.toFixed(1)}" stroke="${stroke}" stroke-width="1.1" stroke-opacity="0.7"/>`
      );
      if (isSel) {
        markers.push(
          `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="14.5" fill="#f59e0b" fill-opacity="0.2" stroke="#f59e0b" stroke-width="1.4"/>`
        );
      }
      markers.push(
        `<circle class="marker-bg" cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="${r}" fill="${fill}" stroke="${stroke}" stroke-width="${isSel ? 2.0 : 1.6}"/>`
      );
      markers.push(
        `<text x="${sx.toFixed(1)}" y="${(sy + 3.2).toFixed(1)}" text-anchor="middle" fill="${textFill}" font-size="${isSel ? 9.8 : 8.8}" font-weight="800" font-family="ui-monospace,monospace">${t.seqNum}</text>`
      );
      markers.push("</g>");
    });

    els.markersSvg.innerHTML = markers.join("");
    els.markersSvg.querySelectorAll(".pin-marker").forEach((m) => {
      m.addEventListener("click", (e) => {
        e.stopPropagation();
        selectNode(m.dataset.nodeId, { panTo: false });
      });
    });
  }

  function selectNode(nodeId, { panTo = false } = {}) {
    state.selectedNodeId = nodeId;
    const t = (state.seqTargets || []).find((item) => item.node.id === nodeId);
    if (panTo && t) {
      focusComponentOnBoard(t.bx, t.by);
    }
    renderInteractiveBoard({ resetView: false });
    renderInspector();
    const card = els.nodeInspector.querySelector(`[data-step-id="${CSS.escape(nodeId)}"]`);
    if (card) card.scrollIntoView({ block: "nearest" });
  }

  els.downloadSvgBtn.addEventListener("click", async () => {
    if (!state.sequence) return;
    const res = await fetch("/api/sequence/svg", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sequence: state.sequence,
        node_status: state.nodeStatus,
        stage_filter: state.stageFilter,
        side_filter: getActiveSide(),
      }),
    });
    if (!res.ok) return;
    const svgText = await res.text();
    const blob = new Blob([svgText], { type: "image/svg+xml" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${(state.sequence?.board_name || "power-sequence").replace(/[^a-z0-9_-]/gi, "_")}.svg`;
    a.click();
  });

  function stepRelative(delta, markStatus = null) {
    const targets = state.seqTargets || [];
    if (!targets.length) return;
    const idx = targets.findIndex((t) => t.node.id === state.selectedNodeId);
    const curIdx = idx >= 0 ? idx : 0;
    if (markStatus && targets[curIdx]) {
      state.nodeStatus[targets[curIdx].node.id] = markStatus;
    }
    const nextIdx = Math.max(0, Math.min(targets.length - 1, curIdx + delta));
    selectNode(targets[nextIdx].node.id, { panTo: true });
  }

  els.prevStepBtn.addEventListener("click", () => stepRelative(-1));
  els.passNextBtn.addEventListener("click", () => stepRelative(1, "pass"));
  els.failStepBtn.addEventListener("click", () => stepRelative(0, "fail"));

  if (els.dmmBar) {
    els.dmmBar.querySelectorAll(".dmm-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.dmmMode = btn.dataset.dmm;
        els.dmmBar.querySelectorAll(".dmm-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderInspector();
      });
    });
  }

  function renderInspector() {
    const seq = state.sequence;
    if (!seq) return;
    const targets = state.seqTargets || [];
    if (!targets.length) {
      els.nodeInspector.innerHTML = `<div style="color:var(--muted);font-size:0.78rem;">No test points in this stage.</div>`;
      return;
    }

    const isDiode = state.dmmMode === "diode";
    const activeChat = state.chats.find((c) => c.id === state.activeChatId);
    const noteBanner =
      activeChat && activeChat.note
        ? `<div class="chat-answer-banner ${activeChat.tone === "warn" ? "warn" : activeChat.tone === "ok" ? "ok" : ""}">${esc(activeChat.note)}</div>`
        : "";

    const allNodesById = {};
    (seq.nodes || []).forEach((n) => {
      allNodesById[n.id] = n;
    });
    const pfEdges = Array.isArray(seq.power_flow?.edges) ? seq.power_flow.edges : [];
    const baseName = (s) => String(s || "").replace(/-\d+$/, "").toUpperCase();

    els.nodeInspector.innerHTML =
      noteBanner +
      targets
        .map((t) => {
        const node = t.node;
        const isSel = node.id === state.selectedNodeId;
        const st = state.nodeStatus[node.id] || "untested";
        const role = node.role || "RAIL";
        const pinDetail = node.pin_detail || `${node.pin} (${node.rail})`;
        const icRaw = node.ic_part || "";
        const icNote =
          icRaw && !/^(Passive \/ Direct|Boardview Rail|INDUCTOR|CAPACITOR|MOSFET|FUSE|JUMPER|RESISTOR|CONNECTOR)$/i.test(icRaw)
            ? ` &bull; Ctrl: <b>${esc(icRaw)}</b>`
            : "";

        const isFuse = role === "FUSE" || role === "BKLT FUSE";
        const fuseDiodeNote = isFuse ? " &bull; Continuity across pins: <b>&lt; 1 &Omega;</b>" : "";
        const fuseDcNote = isFuse ? " (same on Out pin)" : "";

        const probeGuide = isDiode
          ? `<div class="probe-how-box diode-warn">
               <div><b>POWER OFF</b> &mdash; Red &rarr; GND &nbsp;|&nbsp; Black &rarr; ${esc(node.component)} (${esc(node.pin)})</div>
               <div>Expect: <b>${esc(node.diode_mode)}</b> (0.000V = Short)${fuseDiodeNote}${icNote}</div>
             </div>`
          : `<div class="probe-how-box">
               <div>Black &rarr; GND &nbsp;|&nbsp; Red &rarr; ${esc(node.component)} (${esc(node.pin)})</div>
               <div>Expect: <b>${esc(node.expected_v)}</b>${fuseDcNote}${icNote}</div>
             </div>`;

        let flowTag = "";
        if (state.showFlowPaths) {
          const compB = baseName(node.component);
          const railB = baseName(node.rail);
          const matchedEdges = pfEdges.filter(
            (ed) =>
              baseName(ed.via_component) === compB ||
              baseName(ed.coil_component) === compB ||
              baseName(ed.to_rail) === railB
          );
          if (matchedEdges.length) {
            flowTag = matchedEdges
              .slice(0, 2)
              .map((ed) => {
                const pinPath = ed.gate_pin
                  ? `${ed.in_pin} --[${ed.gate_pin}]--> ${ed.out_pin}`
                  : `${ed.in_pin} -> ${ed.out_pin}`;
                const ctrlTxt = ed.ic && baseName(ed.ic) !== baseName(ed.via_component)
                  ? ` · ctrl: ${ed.ic}${ed.ic_page ? ` p.${ed.ic_page}` : ""}`
                  : "";
                return `<div class="flow-verified-tag">Path: ${esc(ed.from_rail)} &rarr; <b>${esc(ed.via_component)}</b> (${esc(pinPath)}) &rarr; <b>${esc(ed.to_rail)}</b>${esc(ctrlTxt)}</div>`;
              })
              .join("");
          } else if (node.parents && node.parents.length) {
            const dstA = node.pin_anchors?.in;
            const dstLbl = dstA ? `${dstA.label} (${dstA.pin})` : (node.pin || "IN");
            const links = node.parents
              .map((pid) => allNodesById[pid])
              .filter(Boolean)
              .map((src) => {
                const srcA = src.pin_anchors?.out;
                const srcLbl = srcA ? `${srcA.label} (${srcA.pin})` : (src.pin || "OUT");
                return `${src.component} [${srcLbl}] &rarr; ${node.component} [${dstLbl}]`;
              });
            if (links.length) {
              flowTag = `<div class="flow-verified-tag">Path: ${links.join(" &bull; ")}</div>`;
            }
          } else if (node.flow_verified) {
            flowTag = `<div class="flow-verified-tag">Path: ${esc(node.flow_from)} &rarr; ${esc(node.flow_ic)} (p.${esc(node.flow_page || "?")}) &rarr; ${esc(node.rail)}</div>`;
          }
        }

        return `
          <div class="seq-step-card status-${st} ${isSel ? "selected" : ""}" data-step-id="${esc(node.id)}">
            <div class="seq-step-head">
              <span class="seq-step-num">${t.seqNum}</span>
              <span class="seq-role-pill">${esc(role)}</span>
              <span class="seq-step-rail">${esc(node.component)}</span>
              <span class="seq-step-side">${esc(node.side || "Top")}</span>
            </div>
            <div class="seq-pin-detail">${esc(pinDetail)}</div>
            ${flowTag}
            ${isSel ? probeGuide : `<div class="seq-step-specs"><span>${isDiode ? "Diode" : "DC"}: <b>${esc(isDiode ? node.diode_mode : node.expected_v)}</b></span><span>${esc(node.pin)}</span></div>`}
          </div>
        `;
      })
      .join("");

    els.nodeInspector.querySelectorAll(".seq-step-card").forEach((card) => {
      card.addEventListener("click", () => {
        selectNode(card.dataset.stepId, { panTo: true });
      });
    });
  }

  function makeChatTitle(question) {
    const cleaned = String(question || "")
      .replace(/^(what|why|how|which|where|explain|check)\s+(is|are|does|do|can)?\s*/i, "")
      .replace(/[?!.]+$/, "")
      .trim();
    const raw = cleaned || String(question || "").trim() || "Diagnostic Query";
    const capped = raw.charAt(0).toUpperCase() + raw.slice(1);
    return capped.length > 34 ? `${capped.slice(0, 33)}…` : capped;
  }

  function looksLikeReading(text) {
    const low = String(text || "").trim().toLowerCase();
    if (!low || low.endsWith("?")) return false;
    return /^(-?\d+(?:\.\d+)?\s*(mv|v|kohm|kω|k|mohm|mω|ohm|ω|r)?|ol|open|inf|short|beep|ok|good|pass|missing|fail|dead)$/i.test(low);
  }

  function renderChatThreads() {
    if (!els.chatThreadsWrap || !els.chatThreads) return;
    if (!state.chats.length) {
      els.chatThreadsWrap.style.display = "none";
      els.chatThreads.innerHTML = "";
      return;
    }
    els.chatThreadsWrap.style.display = "flex";
    els.chatThreads.innerHTML = state.chats
      .map(
        (c) => `
          <button type="button" class="chat-thread-btn ${c.id === state.activeChatId ? "active" : ""}" data-chat-id="${esc(c.id)}" title="${esc(c.question)}">
            ${esc(c.title)}
          </button>
        `
      )
      .join("");

    els.chatThreads.querySelectorAll(".chat-thread-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chat = state.chats.find((c) => c.id === btn.dataset.chatId);
        if (!chat) return;
        state.activeChatId = chat.id;
        state.session = chat.sessionId || null;
        if (els.chatInput) {
          els.chatInput.value = chat.question || "";
          els.chatInput.focus();
        }
        if (chat.focusNodeId) {
          state.selectedNodeId = chat.focusNodeId;
        } else if (chat.probeIds?.length) {
          state.selectedNodeId = chat.probeIds[0];
        }
        renderSeqTabs();
        renderChatThreads();
        renderInteractiveBoard({ resetView: false });
        renderInspector();
      });
    });
  }

  async function persistChats() {
    if (!state.currentFolder) return;
    try {
      await fetch(`/api/saved-boards/${encodeURIComponent(state.currentFolder)}/chats`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chats: state.chats }),
      });
    } catch (_err) {
      // Non-fatal if background save fails transiently
    }
  }

  function startNewChat() {
    state.activeChatId = null;
    state.session = null;
    if (els.chatInput) {
      els.chatInput.value = "";
      els.chatInput.focus();
    }
    renderSeqTabs();
    renderChatThreads();
    renderInteractiveBoard({ resetView: false });
    renderInspector();
  }

  if (els.chatNewBtn) {
    els.chatNewBtn.addEventListener("click", () => startNewChat());
  }

  if (els.chatInput && els.chatForm) {
    els.chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        els.chatForm.requestSubmit();
      }
    });
  }

  if (els.chatForm) {
    els.chatForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.sequence) return;
      const msg = (els.chatInput.value || "").trim();
      if (!msg) return;
      els.chatInput.value = "";

      const continuingWalkthrough = Boolean(state.session && state.activeChatId && looksLikeReading(msg));
      let chat = continuingWalkthrough ? state.chats.find((c) => c.id === state.activeChatId) : null;
      if (!chat) {
        chat = {
          id: `chat_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
          title: makeChatTitle(msg),
          question: msg,
          sessionId: null,
          probeIds: [],
          focusNodeId: null,
          note: "",
          tone: "neutral",
        };
        state.chats.unshift(chat);
        state.activeChatId = chat.id;
        state.session = null;
      }

      renderSeqTabs();
      renderChatThreads();
      els.chatSendBtn.disabled = true;

      try {
        const res = await fetch("/api/diagnose/ask", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            sequence: state.sequence,
            message: msg,
            session_id: state.session,
            selected_node_id: state.selectedNodeId,
          }),
        });
        if (!res.ok) {
          chat.note = "Could not process question for current board.";
          chat.tone = "warn";
          renderInspector();
          return;
        }
        const data = await res.json();
        const nextSess = data.session_id !== undefined ? (data.completed ? null : data.session_id) : state.session;
        state.session = nextSess;
        chat.sessionId = nextSess;
        if (Array.isArray(data.probe_sequence) && data.probe_sequence.length) {
          chat.probeIds = data.probe_sequence;
        }
        if (data.focus_node_id) {
          chat.focusNodeId = data.focus_node_id;
        }
        if (data.node_status) {
          state.nodeStatus = { ...state.nodeStatus, ...data.node_status };
        }
        // Only show note on Right Pane when it is a completed diagnosis or non-step Q&A answer
        const isRawStepEcho = String(data.reply || "").startsWith("Measure #");
        chat.note = isRawStepEcho ? "" : (data.reply || "");
        chat.tone = data.tone || "neutral";

        renderSeqTabs();
        renderChatThreads();
        renderInteractiveBoard({ resetView: false });
        persistChats();

        const targetFocus = data.focus_node_id || chat.probeIds[0] || null;
        if (targetFocus) {
          selectNode(targetFocus, { panTo: true });
        } else {
          renderInspector();
        }
      } finally {
        els.chatSendBtn.disabled = false;
        els.chatInput.focus();
      }
    });
  }

  window.addEventListener("resize", () => {
    if (state.sequence) updateMarkersOverlay();
  });
  init();
})();
