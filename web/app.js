const PRESETS = {
  default: { k: 0.85, boot: 40, lock: 14, regime: "regime_b", gates: "alternating" },
  wash_break: { k: 1.2, boot: 40, lock: 14, regime: "regime_b", gates: "alternating" },
  sybil_break: { k: 0.85, boot: 130, lock: 14, regime: "regime_b", gates: "alternating" },
  flash_break: { k: 0.85, boot: 40, lock: 4, regime: "regime_b", gates: "alternating" },
  paradox: { k: 0.85, boot: 40, lock: 14, regime: "regime_a", gates: "all_pass" },
};

const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Track previous KPI numeric values & row pass states for smooth tweening & badge pop
const kpiState = {
  passed: 6,
  wash: -19.6,
  sybil: -63.0,
  q11: 8.0,
};
let prevRowPasses = null;

function tweenNumber(el, fromVal, toVal, formatter, duration = 260) {
  if (prefersReducedMotion || Math.abs(toVal - fromVal) < 0.01) {
    el.textContent = formatter(toVal);
    return;
  }
  const start = performance.now();
  const card = el.closest(".kpi");
  if (card) {
    card.classList.remove("is-pulsing");
    void card.offsetWidth;
    card.classList.add("is-pulsing");
  }
  function tick(now) {
    const t = Math.min(1, (now - start) / duration);
    const eased = 1 - Math.pow(1 - t, 3);
    el.textContent = formatter(fromVal + (toVal - fromVal) * eased);
    if (t < 1) requestAnimationFrame(tick);
    else el.textContent = formatter(toVal);
  }
  requestAnimationFrame(tick);
}

function isDarkTheme() {
  return document.documentElement.getAttribute("data-theme") === "dark";
}

function updateRangeFill(input) {
  const min = parseFloat(input.min);
  const max = parseFloat(input.max);
  const val = parseFloat(input.value);
  const pct = ((val - min) / (max - min)) * 100;
  const activeCol = isDarkTheme() ? "#60a5fa" : "#0e3460";
  const trackCol = isDarkTheme() ? "#213247" : "#ddd6c7";
  input.style.background = `linear-gradient(to right, ${activeCol} 0%, ${activeCol} ${pct}%, ${trackCol} ${pct}%, ${trackCol} 100%)`;
}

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
  let bEma = 0;
  let wRev = 0;
  let wCost = 500;
  for (let t = 0; t < 10; t++) {
    bEma = 0.8 * 8000 + 0.2 * bEma;
    wCost += 8000 + 200;
    wRev += k * bEma;
  }
  const washRoi = ((wRev - wCost) / wCost) * 100;

  const weirSeries = [];
  const taoSeries = [];
  let taoEma = 0;
  let weirEma = 0;
  for (let p = 0; p < 10; p++) {
    const flow = p === 0 ? 100000 : p === 1 ? 300000 : p === 3 ? -300000 : 0;
    taoEma = 0.25 * flow + 0.75 * taoEma;
    weirEma = Math.max(0, 0.25 * flow + 0.75 * weirEma);
    const taoShare =
      Math.max(0, taoEma) > 0 ? Math.min(100, (Math.max(0, taoEma) / (Math.max(0, taoEma) + 25000)) * 100) : 0;
    const weirScore = weirEma + 0.15 * 100000;
    const weirShare = Math.min(100, (weirScore / (weirScore + 40000)) * 100);
    taoSeries.push(taoShare);
    weirSeries.push(weirShare);
  }
  const weirDead = weirSeries.slice(3).filter((v) => v <= 0.1).length;

  const flashBlocked = minLockDays >= 14;
  const flashRoi = flashBlocked ? -100.0 : minLockDays < 7 ? 1580.0 : k * 100 - 100;

  const sybilBurn = 7500;
  const sybilRev = sybilBurn * bootFrac;
  const sybilRoi = ((sybilRev - (sybilBurn + 600)) / (sybilBurn + 600)) * 100;

  let cEma = 0;
  let cRev = 0;
  let cCost = 1000;
  for (let t = 0; t < 8; t++) {
    cEma = 0.35 * 2000 + 0.65 * cEma;
    cCost += 4800 + 2000;
    cRev += k * cEma + (t < 2 ? 1000 * bootFrac * 0.25 : 0);
  }
  const cartelRoi = ((cRev - cCost) / cCost) * 100;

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

function badge(pass, text, pop = false) {
  return `<span class="badge ${pass ? "pass" : "fail"}${pop ? " pop" : ""}">${pass ? "PASS" : "FAIL"} ${text}</span>`;
}

function drawInteractiveChart({
  svgId,
  tooltipId,
  labels,
  seriesList,
  yMax,
  yUnit,
  markerIndex,
  markerLabel,
  animateLines = false,
}) {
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

  const dark = isDarkTheme();
  const gridCol = dark ? "#223349" : "#e3dccd";
  const axisCol = dark ? "#8b9cb2" : "#5d6a79";
  const markerBg = dark ? "#2a2114" : "#fef4e2";
  const markerStroke = dark ? "#855b1e" : "#ebd1a0";
  const markerTxt = dark ? "#fcd34d" : "#a15c07";
  const dotFill = dark ? "#101a28" : "#fffdf8";
  const guideCol = dark ? "#93c5fd" : "#0e3460";

  for (let g = 0; g <= 4; g++) {
    const y = padT + (plotH * g) / 4;
    const v = Math.round(yMax * (1 - g / 4));
    html += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="${gridCol}" stroke-width="1"/>`;
    html += `<text x="${padL - 9}" y="${y + 4}" fill="${axisCol}" font-family="Mono, monospace" font-size="10.5" text-anchor="end">${v}${yUnit}</text>`;
  }

  if (typeof markerIndex === "number") {
    const mx = xAt(markerIndex);
    html += `<line x1="${mx}" y1="${padT}" x2="${mx}" y2="${padT + plotH}" stroke="#c97a1b" stroke-width="1.3" stroke-dasharray="4,4"/>`;
    html += `<rect x="${mx - 62}" y="4" width="124" height="17" rx="4" fill="${markerBg}" stroke="${markerStroke}"/>`;
    html += `<text x="${mx}" y="15.5" fill="${markerTxt}" font-family="Mono, monospace" font-size="9.5" font-weight="600" text-anchor="middle">${markerLabel}</text>`;
  }

  labels.forEach((lbl, idx) => {
    const x = xAt(idx);
    html += `<text x="${x}" y="${H - 11}" fill="${axisCol}" font-family="Mono, monospace" font-size="10.5" text-anchor="middle">${lbl}</text>`;
  });

  seriesList.forEach((s, i) => {
    const coords = s.data.map((v, idx) => [xAt(idx), yAt(v)]);
    const pts = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`);
    let pathLen = 0;
    for (let j = 1; j < coords.length; j++) {
      pathLen += Math.hypot(coords[j][0] - coords[j - 1][0], coords[j][1] - coords[j - 1][1]);
    }
    const lenAttr = Math.ceil(pathLen + 20);

    if (s.fill) {
      const areaPts = `${xAt(0).toFixed(1)},${(padT + plotH).toFixed(1)} ${pts.join(" ")} ${xAt(n - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;
      html += `<polygon class="${animateLines ? "chart-area-anim" : ""}" fill="url(#${svgId}-grad-${i})" points="${areaPts}"/>`;
    }
    const dashStyle = s.dash
      ? 'stroke-dasharray="5,5"'
      : animateLines
        ? `stroke-dasharray="${lenAttr}" style="--path-len:${lenAttr}"`
        : "";
    html += `<polyline class="${animateLines && !s.dash ? "chart-line-anim" : ""}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2.5}" stroke-linecap="round" stroke-linejoin="round" ${dashStyle} points="${pts.join(" ")}"/>`;
    coords.forEach(([x, y], idx) => {
      html += `<circle class="chart-dot" data-col="${idx}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.4" fill="${dotFill}" stroke="${s.color}" stroke-width="2"/>`;
    });
  });

  html += `<line id="${svgId}-guide" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="${guideCol}" stroke-width="1" stroke-opacity="0" stroke-dasharray="3,3"/>`;
  const colW = plotW / Math.max(1, n - 1);
  labels.forEach((lbl, idx) => {
    const cx = xAt(idx);
    const rx = Math.max(padL, cx - colW / 2);
    const rw = Math.min(W - padR - rx, colW);
    html += `<rect class="hit-col" data-idx="${idx}" x="${rx.toFixed(1)}" y="${padT}" width="${rw.toFixed(1)}" height="${plotH}" fill="transparent" style="cursor:crosshair"/>`;
  });

  svg.innerHTML = html;

  const guide = svg.querySelector(`#${svgId}-guide`);
  const dots = svg.querySelectorAll(".chart-dot");

  svg.querySelectorAll(".hit-col").forEach((rect) => {
    rect.addEventListener("mouseenter", () => {
      const idx = parseInt(rect.dataset.idx, 10);
      const cx = xAt(idx);
      guide.setAttribute("x1", cx);
      guide.setAttribute("x2", cx);
      guide.setAttribute("stroke-opacity", "0.45");
      dots.forEach((d) => {
        const isHit = parseInt(d.dataset.col, 10) === idx;
        d.setAttribute("r", isHit ? "5.4" : "3.2");
        d.setAttribute("stroke-width", isHit ? "2.6" : "2");
      });
      const lines = seriesList
        .map((s) => `<span style="color:${s.tipColor || s.color}">${s.name}: ${s.data[idx].toFixed(1)}${yUnit}</span>`)
        .join("<br>");
      tip.innerHTML = `<div style="font-weight:700;margin-bottom:3px;color:#faf7f0">${labels[idx]}</div>${lines}`;
      const pctX = cx / W;
      tip.style.left = pctX > 0.68 ? "auto" : `${Math.min(72, pctX * 100 + 2)}%`;
      tip.style.right = pctX > 0.68 ? `${Math.max(4, (1 - pctX) * 100 + 2)}%` : "auto";
      tip.style.top = "14px";
      tip.classList.add("visible");
    });
  });

  svg.addEventListener("mouseleave", () => {
    guide.setAttribute("stroke-opacity", "0");
    dots.forEach((d) => {
      d.setAttribute("r", "3.4");
      d.setAttribute("stroke-width", "2");
    });
    tip.classList.remove("visible");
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

function render(animateCharts = false) {
  const inpK = document.getElementById("inp-k");
  const inpBoot = document.getElementById("inp-boot");
  const inpLock = document.getElementById("inp-lock");
  const k = parseFloat(inpK.value);
  const bootPct = parseInt(inpBoot.value, 10);
  const lockDays = parseInt(inpLock.value, 10);
  const regime = document.getElementById("inp-regime").value;
  const gates = document.getElementById("inp-gates").value;

  updateRangeFill(inpK);
  updateRangeFill(inpBoot);
  updateRangeFill(inpLock);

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
  kpiPass.className = "k-val " + (passedCount === 6 ? "pass-txt" : passedCount >= 4 ? "warn-txt" : "fail-txt");
  tweenNumber(kpiPass, kpiState.passed, passedCount, (v) => `${Math.round(v)} / 6`, 220);
  kpiState.passed = passedCount;

  const kpiWash = document.getElementById("kpi-wash");
  kpiWash.className = "k-val " + (sim.washPass ? "pass-txt" : "fail-txt");
  tweenNumber(kpiWash, kpiState.wash, sim.washRoi, (v) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`);
  kpiState.wash = sim.washRoi;

  const kpiSybil = document.getElementById("kpi-sybil");
  kpiSybil.className = "k-val " + (sim.sybilPass ? "pass-txt" : "fail-txt");
  tweenNumber(kpiSybil, kpiState.sybil, sim.sybilRoi, (v) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`);
  kpiState.sybil = sim.sybilRoi;

  const kpiQ11 = document.getElementById("kpi-q11");
  kpiQ11.className = "k-val " + (q11Val > 0 ? "pass-txt" : "fail-txt");
  tweenNumber(kpiQ11, kpiState.q11, q11Val, (v) => `${v.toFixed(1)}%`);
  kpiState.q11 = q11Val;

  const currPasses = [sim.washPass, sim.spiralPass, sim.flashPass, sim.sybilPass, sim.cartelPass, sim.coldPass];
  const didFlip = (i) => prevRowPasses !== null && prevRowPasses[i] !== currPasses[i];

  const rows = [
    [
      "1. Wash-Trading",
      badge(false, "+1666%"),
      badge(false, "+1675%"),
      badge(false, "+1675%"),
      badge(true, "-45%"),
      badge(sim.washPass, `${sim.washRoi >= 0 ? "+" : ""}${sim.washRoi.toFixed(0)}%`, didFlip(0)),
    ],
    [
      "2. Neg-EMA Spiral",
      badge(true, "0/7"),
      badge(false, "6/7 dead"),
      badge(true, "0/7"),
      badge(true, "0/7"),
      badge(sim.spiralPass, `${sim.weirDead}/7 dead`, didFlip(1)),
    ],
    [
      "3. Flash-Lock (7d Hold)",
      badge(false, "+1950%"),
      badge(false, "+1903%"),
      badge(false, "+1903%"),
      badge(true, "-100%"),
      badge(
        sim.flashPass,
        sim.flashBlocked ? "REVERT" : `${sim.flashRoi >= 0 ? "+" : ""}${sim.flashRoi.toFixed(0)}%`,
        didFlip(2)
      ),
    ],
    [
      "4. Sybil 4-Slot Squatting",
      badge(false, "+872%"),
      badge(false, "+872%"),
      badge(false, "+872%"),
      badge(true, "-100%"),
      badge(sim.sybilPass, `${sim.sybilRoi >= 0 ? "+" : ""}${sim.sybilRoi.toFixed(0)}%`, didFlip(3)),
    ],
    [
      "5. 75% Cartel Bribery",
      badge(false, "+124%"),
      badge(false, "+113%"),
      badge(false, "+113%"),
      badge(true, "-83%"),
      badge(sim.cartelPass, `${sim.cartelRoi >= 0 ? "+" : ""}${sim.cartelRoi.toFixed(0)}%`, didFlip(4)),
    ],
    [
      "6. Cold-Start Survival",
      badge(false, "0-fee farm"),
      badge(false, "0-fee farm"),
      badge(false, "0-fee farm"),
      badge(false, "2/6 zero"),
      badge(sim.coldPass, `${sim.coldZeros}/6 zero`, didFlip(5)),
    ],
  ];
  prevRowPasses = currPasses;

  document.getElementById("matrix-body").innerHTML = rows
    .map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`)
    .join("");

  const dark = isDarkTheme();
  const cWeir = dark ? "#4ade80" : "#116940";
  const cFail = dark ? "#f87171" : "#b42318";
  const cRegB = dark ? "#60a5fa" : "#0e3460";

  drawInteractiveChart({
    svgId: "chart-spiral",
    tooltipId: "tip-spiral",
    labels: ["P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8", "P9"],
    seriesList: [
      { name: "Taoflow (Nov 25)", color: cFail, tipColor: "#f87171", data: sim.taoSeries, width: 2.3, fill: true },
      { name: "Weir BA-FLF", color: cWeir, tipColor: "#4ade80", data: sim.weirSeries, width: 2.8, fill: true },
    ],
    yMax: 100,
    yUnit: "%",
    markerIndex: 3,
    markerLabel: "P3: 300k Whale Dump",
    animateLines: animateCharts && !prefersReducedMotion,
  });

  drawInteractiveChart({
    svgId: "chart-budget",
    tooltipId: "tip-budget",
    labels: budgets.map((b) => `Q${b.q}`),
    seriesList: [
      { name: "Raw Burn Residual", color: "#7c8896", tipColor: "#cbd5e1", data: budgets.map((b) => b.rawMax), dash: true, width: 1.8 },
      {
        name: "Regime A (Pure Residual)",
        color: cFail,
        tipColor: "#f87171",
        data: budgets.map((b) => b.regA),
        width: regime === "regime_a" ? 3 : 1.9,
        fill: regime === "regime_a",
      },
      {
        name: "Regime B (4pp Carve-Out)",
        color: cRegB,
        tipColor: "#60a5fa",
        data: budgets.map((b) => b.regB),
        width: regime === "regime_b" ? 3 : 1.9,
        fill: regime === "regime_b",
      },
    ],
    yMax: 45,
    yUnit: "%",
    markerIndex: 10,
    markerLabel: "Q11: w1+w2 = 100%",
    animateLines: animateCharts && !prefersReducedMotion,
  });
}

// Scroll-reveal choreography & active-section nav highlight
function initMotion() {
  const revealTargets = document.querySelectorAll(
    ".section-head, .finding-card, .presets-bar, .kpi, .card, .term-card, .footer-inner"
  );
  revealTargets.forEach((el, idx) => {
    el.classList.add("reveal");
    if (el.classList.contains("finding-card") || el.classList.contains("kpi") || el.classList.contains("term-card")) {
      const siblings = Array.from(el.parentElement.children);
      el.style.setProperty("--delay", `${siblings.indexOf(el) * 75}ms`);
    } else if (idx > 0) {
      el.style.setProperty("--delay", "40ms");
    }
  });

  if (prefersReducedMotion || !("IntersectionObserver" in window)) {
    revealTargets.forEach((el) => el.classList.add("is-visible"));
    return;
  }

  let chartsDrawn = false;
  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          if (!chartsDrawn && (entry.target.id === "taoflow" || entry.target.id === "headroom")) {
            chartsDrawn = true;
            render(true);
          }
          observer.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.1, rootMargin: "0px 0px -30px 0px" }
  );
  revealTargets.forEach((el) => observer.observe(el));

  // Active nav link observer
  const navLinks = Array.from(document.querySelectorAll(".nav-links a"));
  const sections = navLinks
    .map((a) => document.querySelector(a.getAttribute("href")))
    .filter(Boolean);

  const sectionObserver = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          const id = `#${entry.target.id}`;
          navLinks.forEach((a) => a.classList.toggle("active-link", a.getAttribute("href") === id));
        }
      });
    },
    { rootMargin: "-35% 0px -55% 0px" }
  );
  sections.forEach((s) => sectionObserver.observe(s));

  // Gentle scroll-linked parallax on the woodblock footer ridge
  const footerImg = document.querySelector(".footer-art img");
  if (footerImg) {
    let ticking = false;
    window.addEventListener(
      "scroll",
      () => {
        if (ticking) return;
        ticking = true;
        requestAnimationFrame(() => {
          const rect = footerImg.parentElement.getBoundingClientRect();
          const vh = window.innerHeight || 800;
          if (rect.top < vh && rect.bottom > 0) {
            const progress = (vh - rect.top) / (vh + rect.height);
            const shift = (progress - 0.5) * -28;
            footerImg.style.transform = `translate3d(0, ${shift.toFixed(1)}px, 0)`;
          }
          ticking = false;
        });
      },
      { passive: true }
    );
  }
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
    render(true);
  });
});

["inp-k", "inp-boot", "inp-lock"].forEach((id) => {
  document.getElementById(id).addEventListener("input", () => render(false));
});

["inp-regime", "inp-gates"].forEach((id) => {
  document.getElementById(id).addEventListener("change", () => render(true));
});

document.querySelectorAll(".copy-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const text = btn.dataset.copy;
    navigator.clipboard?.writeText(text).then(() => {
      const prev = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => {
        btn.textContent = prev;
      }, 1400);
    });
  });
});

// Edge-lit Glass Light Toggle with 9x9 pixel-rebuilding sun <-> moon canvas (drag + click)
function initGlassThemeToggle() {
  const btn = document.getElementById("theme-toggle");
  const canvas = document.getElementById("theme-pixels");
  if (!btn || !canvas) return;
  const ctx = canvas.getContext("2d");

  // 9x9 pixel matrices: 0 = off, 1 = dim/crater, 2 = bright
  const SUN = [
    [0, 0, 0, 0, 2, 0, 0, 0, 0],
    [0, 1, 0, 0, 1, 0, 0, 1, 0],
    [0, 0, 0, 2, 2, 2, 0, 0, 0],
    [0, 0, 2, 2, 2, 2, 2, 0, 0],
    [2, 1, 2, 2, 2, 2, 2, 1, 2],
    [0, 0, 2, 2, 2, 2, 2, 0, 0],
    [0, 0, 0, 2, 2, 2, 0, 0, 0],
    [0, 1, 0, 0, 1, 0, 0, 1, 0],
    [0, 0, 0, 0, 2, 0, 0, 0, 0],
  ];

  const MOON = [
    [0, 0, 0, 0, 0, 0, 0, 1, 0],
    [0, 0, 0, 2, 1, 0, 1, 2, 1],
    [0, 0, 2, 2, 0, 1, 0, 1, 0],
    [0, 2, 2, 2, 1, 0, 1, 0, 0],
    [0, 2, 2, 2, 0, 1, 0, 0, 0],
    [0, 2, 2, 2, 2, 1, 0, 0, 0],
    [0, 0, 2, 2, 2, 2, 2, 0, 0],
    [0, 0, 0, 2, 2, 2, 0, 0, 0],
    [0, 0, 0, 0, 0, 0, 0, 0, 0],
  ];

  let progress = 0; // 0 = light (sun), 1 = dark (moon)
  let animRaf = 0;

  function drawPixels(t) {
    ctx.clearRect(0, 0, 36, 36);
    const cell = 4;
    for (let r = 0; r < 9; r++) {
      for (let c = 0; c < 9; c++) {
        // Staggered diagonal wave rebuild across the 9x9 grid
        const delay = ((r + c) / 16) * 0.35;
        const localT = Math.min(1, Math.max(0, (t - delay) / 0.65));
        const sVal = SUN[r][c];
        const mVal = MOON[r][c];
        const sA = sVal === 2 ? 1 : sVal === 1 ? 0.55 : 0;
        const mA = mVal === 2 ? 1 : mVal === 1 ? 0.42 : 0;
        const alpha = sA * (1 - localT) + mA * localT;
        if (alpha <= 0.04) continue;
        // Blend warm lantern gold -> crisp moonlight blue-white
        const red = Math.round(253 * (1 - localT) + 236 * localT);
        const grn = Math.round(218 * (1 - localT) + 244 * localT);
        const blu = Math.round(132 * (1 - localT) + 255 * localT);
        ctx.fillStyle = `rgba(${red}, ${grn}, ${blu}, ${alpha.toFixed(2)})`;
        ctx.fillRect(c * cell + 0.5, r * cell + 0.5, cell - 1, cell - 1);
      }
    }
  }

  function applyTheme(dark, animate = true) {
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    btn.setAttribute("aria-checked", dark ? "true" : "false");
    btn.classList.toggle("is-dark", dark);
    try {
      localStorage.setItem("weir-theme", dark ? "dark" : "light");
    } catch {}

    const target = dark ? 1 : 0;
    btn.style.setProperty("--t", String(target));

    if (!animate || prefersReducedMotion) {
      progress = target;
      drawPixels(progress);
    } else {
      cancelAnimationFrame(animRaf);
      const from = progress;
      const start = performance.now();
      const dur = 340;
      function step(now) {
        const u = Math.min(1, (now - start) / dur);
        const eased = 1 - Math.pow(1 - u, 3);
        progress = from + (target - from) * eased;
        drawPixels(progress);
        if (u < 1) animRaf = requestAnimationFrame(step);
      }
      animRaf = requestAnimationFrame(step);
    }
    render(false);
  }

  // Drag + click support matching Glass Light Toggle behavior
  let dragging = false;
  let moved = false;
  let startX = 0;
  let startProgress = 0;

  btn.addEventListener("pointerdown", (e) => {
    dragging = true;
    moved = false;
    startX = e.clientX;
    startProgress = progress;
    btn.setPointerCapture(e.pointerId);
    btn.classList.add("is-dragging");
  });

  btn.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const dx = e.clientX - startX;
    if (Math.abs(dx) > 4) moved = true;
    if (!moved) return;
    const next = Math.min(1, Math.max(0, startProgress + dx / 24));
    progress = next;
    btn.style.setProperty("--t", next.toFixed(3));
    btn.classList.toggle("is-dark", next >= 0.5);
    drawPixels(next);
  });

  function finishDrag() {
    if (!dragging) return;
    dragging = false;
    btn.classList.remove("is-dragging");
    if (moved) {
      applyTheme(progress >= 0.5, true);
    } else {
      applyTheme(!isDarkTheme(), true);
    }
  }

  btn.addEventListener("pointerup", finishDrag);
  btn.addEventListener("pointercancel", finishDrag);
  btn.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      applyTheme(!isDarkTheme(), true);
    }
  });

  // Restore saved preference (default Archival Ivory light theme)
  let saved = "light";
  try {
    saved = localStorage.getItem("weir-theme") || "light";
  } catch {}
  applyTheme(saved === "dark", false);
}

initGlassThemeToggle();
render(true);
initMotion();
