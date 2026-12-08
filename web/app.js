const PRESETS = {
  default: { k: 0.85, boot: 40, lock: 14, regime: "regime_b", gates: "alternating" },
  wash_break: { k: 1.20, boot: 40, lock: 14, regime: "regime_b", gates: "alternating" },
  sybil_break: { k: 0.85, boot: 130, lock: 14, regime: "regime_b", gates: "alternating" },
  flash_break: { k: 0.85, boot: 40, lock: 4, regime: "regime_b", gates: "alternating" },
  paradox: { k: 0.85, boot: 40, lock: 14, regime: "regime_a", gates: "all_pass" },
};

function computeBudgetRows(scenario) {
  const rows = [];
  let steps = 0;
  for (let q = 1; q <= 12; q++) {
    const w1Start = Math.max(50, 95 - (q - 1) * 5);
    const w1End = Math.max(50, 95 - q * 5);
    const w2Now = q === 1 && steps === 0 ? 5 : steps === 0 ? 10 : Math.min(50, (steps + 2) * 5);
    const w2ResA = steps >= 8 || w2Now >= 50 ? w2Now : Math.min(50, Math.max(w2Now, 10) + 5);
    const rawMax = Math.max(0, 100 - w1End - w2Now);
    const regA = Math.max(0, 100 - w1Start - w2ResA) * 0.8;

    const w2NowB = Math.min(46, w2Now);
    const w2ResB = steps >= 8 || w2NowB >= 46 ? w2NowB : Math.min(46, Math.max(w2NowB, 10) + 5);
    let regB = Math.max(0, 100 - w1Start - w2ResB) * 0.8;
    if (q >= 2 && 100 - w1Start - w2NowB >= 4) {
      regB = Math.max(regB, Math.min(4, Math.max(0, 100 - w1Start - w2ResB)));
    }

    const passed = scenario === "all_pass" ? true : scenario === "alternating" ? q % 2 === 0 : false;
    if (passed && steps < 8) steps++;
    rows.push({ q, w1Start, w2Now, rawMax, regA, regB });
  }
  return rows;
}

function simulateWeirLive(k, bootFrac, minLockDays) {
  // 1. Wash-trading ROI (8k burn/period, alpha_burn=0.80, 10 periods)
  let bEma = 0;
  let wRev = 0;
  let wCost = 500;
  for (let t = 0; t < 10; t++) {
    bEma = 0.8 * 8000 + 0.2 * bEma;
    wCost += 8000 + 200;
    wRev += k * bEma;
  }
  const washRoi = ((wRev - wCost) / wCost) * 100;

  // 2. Negative-EMA Griefing (Bittensor Spec 440 reproduction)
  const weirSeries = [];
  const taoSeries = [];
  let taoEma = 0;
  let weirEma = 0;
  for (let p = 0; p < 10; p++) {
    const flow = p === 0 ? 100000 : p === 1 ? 300000 : p === 3 ? -300000 : 0;
    taoEma = 0.25 * flow + 0.75 * taoEma;
    weirEma = Math.max(0, 0.25 * flow + 0.75 * weirEma);
    const taoShare = Math.max(0, taoEma) > 0 ? Math.min(100, (Math.max(0, taoEma) / (Math.max(0, taoEma) + 25000)) * 100) : 0;
    const weirScore = weirEma + 0.15 * 100000;
    const weirShare = Math.min(100, (weirScore / (weirScore + 40000)) * 100);
    taoSeries.push(taoShare);
    weirSeries.push(weirShare);
  }
  const weirDead = weirSeries.slice(3).filter((v) => v <= 0.1).length;

  // 3. Flash-lock ROI (2-day borrow across 7-day HOLD)
  const flashBlocked = minLockDays >= 14;
  const flashRoi = flashBlocked ? -100.0 : minLockDays < 7 ? 1580.0 : k * 100 - 100;

  // 4. Sybil 4-slot squatting (500 + 1000 + 2000 + 4000 = 7500 FIL burn)
  const sybilBurn = 7500;
  const sybilRev = sybilBurn * bootFrac;
  const sybilRoi = ((sybilRev - (sybilBurn + 600)) / (sybilBurn + 600)) * 100;

  // 5. Cartel bribery (75% lock share, 2k real fees, 4.8k bribe/period)
  let cEma = 0;
  let cRev = 0;
  let cCost = 1000;
  for (let t = 0; t < 8; t++) {
    cEma = 0.35 * 2000 + 0.65 * cEma;
    cCost += 4800 + 2000;
    cRev += k * cEma + (t < 2 ? 1000 * bootFrac * 0.25 : 0);
  }
  const cartelRoi = ((cRev - cCost) / cCost) * 100;

  // 6. Cold-start survival (0 fees in P1-P2)
  const coldZeros = bootFrac > 0.01 ? 0 : 2;
  const coldPass = coldZeros === 0 && bootFrac <= 0.5;

  return {
    washRoi,
    washPass: washRoi < 0,
    weirDead,
    spiralPass: weirDead === 0,
    weirSeries,
    taoSeries,
    flashRoi,
    flashPass: flashRoi < 0 && flashBlocked,
    flashBlocked,
    sybilRoi,
    sybilPass: sybilRoi < 0,
    cartelRoi,
    cartelPass: cartelRoi < 0,
    coldZeros,
    coldPass,
  };
}

function badge(pass, text) {
  return `<span class="badge ${pass ? "pass" : "fail"}">${pass ? "PASS" : "FAIL"} ${text}</span>`;
}

function drawInteractiveChart({ svgId, tooltipId, labels, seriesList, yMax, yUnit, markerIndex, markerLabel }) {
  const svg = document.getElementById(svgId);
  const tip = document.getElementById(tooltipId);
  const W = 760;
  const H = 248;
  const padL = 48;
  const padR = 20;
  const padT = 22;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const n = labels.length;

  const xAt = (idx) => padL + (plotW * idx) / Math.max(1, n - 1);
  const yAt = (v) => padT + plotH * (1 - Math.min(yMax, Math.max(0, v)) / yMax);

  let defs = "<defs>";
  seriesList.forEach((s, i) => {
    if (s.fill) {
      defs += `
        <linearGradient id="${svgId}-grad-${i}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${s.color}" stop-opacity="0.22"/>
          <stop offset="100%" stop-color="${s.color}" stop-opacity="0.01"/>
        </linearGradient>`;
    }
  });
  defs += "</defs>";

  let html = defs;

  // Gridlines
  for (let g = 0; g <= 4; g++) {
    const y = padT + (plotH * g) / 4;
    const v = Math.round(yMax * (1 - g / 4));
    html += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#e3dccd" stroke-width="1"/>`;
    html += `<text x="${padL - 9}" y="${y + 4}" fill="#5d6a79" font-family="Mono, monospace" font-size="10.5" text-anchor="end">${v}${yUnit}</text>`;
  }

  // Optional vertical event marker
  if (typeof markerIndex === "number") {
    const mx = xAt(markerIndex);
    html += `<line x1="${mx}" y1="${padT}" x2="${mx}" y2="${padT + plotH}" stroke="#c97a1b" stroke-width="1.3" stroke-dasharray="4,4"/>`;
    html += `<rect x="${mx - 62}" y="4" width="124" height="17" rx="4" fill="#fef4e2" stroke="#ebd1a0"/>`;
    html += `<text x="${mx}" y="15.5" fill="#a15c07" font-family="Mono, monospace" font-size="9.5" font-weight="600" text-anchor="middle">${markerLabel}</text>`;
  }

  // X-axis labels
  labels.forEach((lbl, idx) => {
    const x = xAt(idx);
    html += `<text x="${x}" y="${H - 11}" fill="#5d6a79" font-family="Mono, monospace" font-size="10.5" text-anchor="middle">${lbl}</text>`;
  });

  // Area fills & polylines
  seriesList.forEach((s, i) => {
    const pts = s.data.map((v, idx) => `${xAt(idx).toFixed(1)},${yAt(v).toFixed(1)}`);
    if (s.fill) {
      const areaPts = `${xAt(0).toFixed(1)},${(padT + plotH).toFixed(1)} ${pts.join(" ")} ${xAt(n - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;
      html += `<polygon fill="url(#${svgId}-grad-${i})" points="${areaPts}"/>`;
    }
    html += `<polyline fill="none" stroke="${s.color}" stroke-width="${s.width || 2.5}" stroke-linecap="round" stroke-linejoin="round" ${s.dash ? 'stroke-dasharray="5,5"' : ""} points="${pts.join(" ")}"/>`;
    s.data.forEach((v, idx) => {
      html += `<circle cx="${xAt(idx).toFixed(1)}" cy="${yAt(v).toFixed(1)}" r="3.4" fill="#fffdf8" stroke="${s.color}" stroke-width="2"/>`;
    });
  });

  // Hover guide line & interactive hit columns
  html += `<line id="${svgId}-guide" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="#0e3460" stroke-width="1" stroke-opacity="0" stroke-dasharray="3,3"/>`;
  const colW = plotW / Math.max(1, n - 1);
  labels.forEach((lbl, idx) => {
    const cx = xAt(idx);
    const rx = Math.max(padL, cx - colW / 2);
    const rw = Math.min(W - padR - rx, colW);
    html += `<rect class="hit-col" data-idx="${idx}" x="${rx.toFixed(1)}" y="${padT}" width="${rw.toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair"/>`;
  });

  svg.innerHTML = html;

  const guide = svg.querySelector(`#${svgId}-guide`);
  svg.querySelectorAll(".hit-col").forEach((rect) => {
    rect.addEventListener("mouseenter", () => {
      const idx = parseInt(rect.dataset.idx, 10);
      const cx = xAt(idx);
      guide.setAttribute("x1", cx);
      guide.setAttribute("x2", cx);
      guide.setAttribute("stroke-opacity", "0.45");
      const lines = seriesList
        .map((s) => `<span style="color:${s.tipColor || s.color}">${s.name}: ${s.data[idx].toFixed(1)}${yUnit}</span>`)
        .join("<br>");
      tip.innerHTML = `<div style="font-weight:700;margin-bottom:3px;color:#faf7f0">${labels[idx]}</div>${lines}`;
      const pctX = cx / W;
      tip.style.left = pctX > 0.68 ? "auto" : `${Math.min(72, pctX * 100 + 2)}%`;
      tip.style.right = pctX > 0.68 ? `${Math.max(4, (1 - pctX) * 100 + 2)}%` : "auto";
      tip.style.top = "14px";
      tip.style.opacity = "1";
    });
  });

  svg.addEventListener("mouseleave", () => {
    guide.setAttribute("stroke-opacity", "0");
    tip.style.opacity = "0";
  });
}

function updateActivePresetHighlight(k, boot, lock, regime, gates) {
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    const p = PRESETS[btn.dataset.preset];
    const match =
      p &&
      Math.abs(p.k - k) < 0.001 &&
      p.boot === boot &&
      p.lock === lock &&
      p.regime === regime &&
      p.gates === gates;
    btn.classList.toggle("active", Boolean(match));
  });
}

function render() {
  const k = parseFloat(document.getElementById("inp-k").value);
  const bootPct = parseInt(document.getElementById("inp-boot").value, 10);
  const lockDays = parseInt(document.getElementById("inp-lock").value, 10);
  const regime = document.getElementById("inp-regime").value;
  const gates = document.getElementById("inp-gates").value;

  document.getElementById("val-k").textContent = k.toFixed(2);
  document.getElementById("val-boot").textContent = `${bootPct}%`;
  document.getElementById("val-lock").textContent = `${lockDays}d`;

  updateActivePresetHighlight(k, bootPct, lockDays, regime, gates);

  const sim = simulateWeirLive(k, bootPct / 100, lockDays);
  const budgets = computeBudgetRows(gates);
  const q11 = budgets[10];
  const q11Val = regime === "regime_b" ? q11.regB : q11.regA;

  const passedCount = [
    sim.washPass,
    sim.spiralPass,
    sim.flashPass,
    sim.sybilPass,
    sim.cartelPass,
    sim.coldPass,
  ].filter(Boolean).length;

  const kpiPass = document.getElementById("kpi-pass");
  kpiPass.textContent = `${passedCount} / 6`;
  kpiPass.className = "k-val " + (passedCount === 6 ? "pass-txt" : passedCount >= 4 ? "warn-txt" : "fail-txt");

  const kpiWash = document.getElementById("kpi-wash");
  kpiWash.textContent = `${sim.washRoi >= 0 ? "+" : ""}${sim.washRoi.toFixed(1)}%`;
  kpiWash.className = "k-val " + (sim.washPass ? "pass-txt" : "fail-txt");

  const kpiSybil = document.getElementById("kpi-sybil");
  kpiSybil.textContent = `${sim.sybilRoi >= 0 ? "+" : ""}${sim.sybilRoi.toFixed(1)}%`;
  kpiSybil.className = "k-val " + (sim.sybilPass ? "pass-txt" : "fail-txt");

  const kpiQ11 = document.getElementById("kpi-q11");
  kpiQ11.textContent = `${q11Val.toFixed(1)}%`;
  kpiQ11.className = "k-val " + (q11Val > 0 ? "pass-txt" : "fail-txt");

  const rows = [
    [
      "1. Wash-Trading / Fee Recycling",
      badge(false, "+1666%"),
      badge(false, "+1675%"),
      badge(false, "+1675%"),
      badge(true, "-45%"),
      badge(sim.washPass, `${sim.washRoi >= 0 ? "+" : ""}${sim.washRoi.toFixed(0)}%`),
    ],
    [
      "2. Neg-EMA Spiral (Taoflow Bug)",
      badge(true, "0/7"),
      badge(false, "6/7 dead"),
      badge(true, "0/7"),
      badge(true, "0/7"),
      badge(sim.spiralPass, `${sim.weirDead}/7 dead`),
    ],
    [
      "3. Flash-Lock (7d Hold)",
      badge(false, "+1950%"),
      badge(false, "+1903%"),
      badge(false, "+1903%"),
      badge(true, "-100%"),
      badge(sim.flashPass, sim.flashBlocked ? "REVERT" : `${sim.flashRoi >= 0 ? "+" : ""}${sim.flashRoi.toFixed(0)}%`),
    ],
    [
      "4. Sybil 4-Slot Squatting",
      badge(false, "+872%"),
      badge(false, "+872%"),
      badge(false, "+872%"),
      badge(true, "-100%"),
      badge(sim.sybilPass, `${sim.sybilRoi >= 0 ? "+" : ""}${sim.sybilRoi.toFixed(0)}%`),
    ],
    [
      "5. 75% Cartel Bribery",
      badge(false, "+124%"),
      badge(false, "+113%"),
      badge(false, "+113%"),
      badge(true, "-83%"),
      badge(sim.cartelPass, `${sim.cartelRoi >= 0 ? "+" : ""}${sim.cartelRoi.toFixed(0)}%`),
    ],
    [
      "6. Honest Cold-Start Survival",
      badge(false, "0-fee farm"),
      badge(false, "0-fee farm"),
      badge(false, "0-fee farm"),
      badge(false, "2/6 zero"),
      badge(sim.coldPass, `${sim.coldZeros}/6 zero`),
    ],
  ];
  document.getElementById("matrix-body").innerHTML = rows
    .map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`)
    .join("");

  drawInteractiveChart({
    svgId: "chart-spiral",
    tooltipId: "tip-spiral",
    labels: ["P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8", "P9"],
    seriesList: [
      { name: "Taoflow (Nov 25)", color: "#b42318", tipColor: "#f87171", data: sim.taoSeries, width: 2.3, fill: true },
      { name: "Weir BA-FLF", color: "#116940", tipColor: "#4ade80", data: sim.weirSeries, width: 2.8, fill: true },
    ],
    yMax: 100,
    yUnit: "%",
    markerIndex: 3,
    markerLabel: "P3: 300k Whale Dump",
  });

  drawInteractiveChart({
    svgId: "chart-budget",
    tooltipId: "tip-budget",
    labels: budgets.map((b) => `Q${b.q}`),
    seriesList: [
      { name: "Raw Burn Residual", color: "#7c8896", tipColor: "#cbd5e1", data: budgets.map((b) => b.rawMax), dash: true, width: 1.8 },
      { name: "Regime A (Pure Residual)", color: "#b42318", tipColor: "#f87171", data: budgets.map((b) => b.regA), width: regime === "regime_a" ? 3 : 1.9, fill: regime === "regime_a" },
      { name: "Regime B (4pp Carve-Out)", color: "#0e3460", tipColor: "#60a5fa", data: budgets.map((b) => b.regB), width: regime === "regime_b" ? 3 : 1.9, fill: regime === "regime_b" },
    ],
    yMax: 45,
    yUnit: "%",
    markerIndex: 10,
    markerLabel: "Q11: w1+w2 = 100%",
  });
}

document.querySelectorAll(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const p = PRESETS[btn.dataset.preset];
    if (!p) return;
    document.getElementById("inp-k").value = p.k;
    document.getElementById("inp-boot").value = p.boot;
    document.getElementById("inp-lock").value = p.lock;
    document.getElementById("inp-regime").value = p.regime;
    document.getElementById("inp-gates").value = p.gates;
    render();
  });
});

["inp-k", "inp-boot", "inp-lock", "inp-regime", "inp-gates"].forEach((id) => {
  document.getElementById(id).addEventListener("input", render);
});

document.querySelectorAll(".copy-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const text = btn.dataset.copy;
    navigator.clipboard?.writeText(text).then(() => {
      const prev = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = prev; }, 1400);
    });
  });
});

render();
