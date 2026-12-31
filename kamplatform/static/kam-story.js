/* The moving picture of Kam, shared by the front page (short) and /how (in six scenes).
   One word is followed from millions of lines to its meanings. Every figure and quote comes from the API; only the
   motion is made up. Kam.player (kam-data.js) keeps the time; this file draws scene `i` at progress `p` on a canvas. */
(() => {
  const INK = "#111111", INK2 = "#5c5c5c", RED = "#b8241a", OK = "#1d6a45", WAIT = "#8a5a00", LINE = "#e4dfdc", PALE = "#ece7e3", SOFT = "#f6f3f1";
  // the periods of the corpus, in the colours of the squares on /how; the last one is for texts added since
  const BAND = [["Old Turkic runic", "#4a0d08"], ["Old Uyghur", "#7c1710"], ["Karakhanid", "#b8241a"], ["Khwarezm/Kipchak", "#d4574b"], ["Old Anatolian", "#e48b80"], ["Ottoman", "#f0bab2"], ["dictionaries", "#3b3b3b"], ["donor-language sources", "#8f8a86"], ["other (secondary literature)", "#d3cdc8"], ["", "#e3d3c4"]];
  const PERIOD_BAND = { runic: 0, old_uyghur: 1, karakhanid: 2, khwarezm_kipchak: 3, old_anatolian: 4, ottoman: 5, republican: 9 };
  const TAU = Math.PI * 2, clamp = (v) => Math.max(0, Math.min(1, v)), seg = (p, a, b) => clamp((p - a) / (b - a)), mix = (a, b, x) => a + (b - a) * x;
  const soft = (x) => x * x * (3 - 2 * x), out = (x) => 1 - Math.pow(1 - x, 3);
  const dice = (seed) => () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const T = (tr, en) => Kam.t({ tr, en });

  /* the dragon in its own small plane: x points where the head looks, y points down */
  const HEAD = [[-0.03, -0.07], [0.05, -0.13], [0.13, -0.165], [0.21, -0.13], [0.31, -0.105], [0.4, -0.135], [0.48, -0.1], [0.5, -0.04], [0.43, -0.015], [0.32, -0.015], [0.2, 0.02], [0.3, 0.075], [0.4, 0.085], [0.42, 0.13], [0.32, 0.165], [0.17, 0.15], [0.05, 0.11], [-0.03, 0.075]];
  const HORNS = [[[0.08, -0.16], [-0.02, -0.24], [-0.14, -0.27], [-0.25, -0.24]], [[0.03, -0.12], [-0.08, -0.16], [-0.19, -0.15]]], TONGUE = [[0.28, 0.035], [0.4, 0.03], [0.5, 0.05], [0.6, 0.02]], EYE = { hx: 0.17, hy: -0.085 };
  const along = (pts, n, closed) => { const q = closed ? [...pts, pts[0]] : pts, d = [0]; for (let i = 1; i < q.length; i++) d.push(d[i - 1] + Math.hypot(q[i][0] - q[i - 1][0], q[i][1] - q[i - 1][1])); return Array.from({ length: n }, (_, k) => { const t = (k / (closed ? n : n - 1)) * d[d.length - 1]; let i = 1; while (i < d.length - 1 && d[i] < t) i++; const f = (t - d[i - 1]) / (d[i] - d[i - 1]); return [mix(q[i - 1][0], q[i][0], f), mix(q[i - 1][1], q[i][1], f)]; }); };
  const spine = (u, time) => { const c = 0.72, sway = 0.035 * Math.sin(time * 1.6 - u * 5); if (u <= c) { const f = u / c, a = Math.PI - (1 - f) * TAU * 1.62 + sway, r = 0.17 + 0.6 * f; return [Math.cos(a) * r, Math.sin(a) * r]; }
    const t = (u - c) / (1 - c), v = 1 - t, a = Math.PI + 0.035 * Math.sin(time * 1.6 - c * 5), bob = 0.03 * Math.sin(time * 1.6 - 5) * t, P = [[Math.cos(a) * 0.77, Math.sin(a) * 0.77], [-0.79, -0.72], [-0.52, -1.16], [0.02, -0.98]]; return [0, 1].map((k) => v * v * v * P[0][k] + 3 * v * v * t * P[1][k] + 3 * v * t * t * P[2][k] + t * t * t * P[3][k] + bob); };
  const edge = (u, side, time) => { const a = spine(Math.max(0, u - 0.004), time), b = spine(Math.min(1, u + 0.004), time), l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1, w = 0.012 + 0.082 * Math.pow(Math.sin(Math.min(1, u * 1.35) * Math.PI * 0.5), 0.9) - 0.012 * seg(u, 0.8, 1), q = spine(u, time); return [q[0] - ((b[1] - a[1]) / l) * side * w, q[1] + ((b[0] - a[0]) / l) * side * w]; };
  const jaw = (x, y, time) => { const a = spine(0.985, time), b = spine(1, time), t = Math.atan2(b[1] - a[1], b[0] - a[0]) * 0.75, k = 1.5, open = y > 0.025 && x > 0.1 ? 0.018 * (1 + Math.sin(time * 1.9)) : 0, c = Math.cos(t), s = Math.sin(t); return [b[0] + (x * c - (y + open) * s) * k, b[1] + (x * s + (y + open) * c) * k]; };

  // Old spellings, each from a record: Kutadgu Bilig, couplet 92 (1069-70); Boeschoten's dictionary; Dede Korkut, the print of 1916 (p129)
  const SPELLINGS = { evren: ["ewren", "ävrän", "اورن"] };

  /** What the picture needs, or null when the word or the figures are missing. */
  async function load(word) {
    const opt = (path) => Kam.get(path).catch(() => null);
    const [stats, shape, w, agents] = await Promise.all([Kam.stats(), opt("/corpus/shape"), opt("/words/" + encodeURIComponent(word)), Kam.agents().catch(() => [])]);
    const e = w?.entry, ch = e?.chart, read = (e?.lines || []).filter((x) => x.status === "reviewed" && x.sense);
    if (!stats?.corpus || !shape?.buckets || !ch?.text_hits || read.length < 2) return null;
    const by = Object.fromEntries(shape.buckets.map((b) => [b.bucket, b.records]));
    return {
      word, lines: stats.corpus.records, works: stats.corpus.works, ok: stats.claims.by_status.corroborated || 0, refuted: stats.claims.by_status.refuted || 0,
      bands: BAND.map(([key, color]) => ({ color, k: Math.round((key ? by[key] || 0 : stats.corpus.overlay_records) / 1000) || (key && by[key] ? 1 : 0) })),
      periods: ch.periods.filter((x) => x.key in PERIOD_BAND).map((x) => [PERIOD_BAND[x.key], x.hits]),
      hits: { all: ch.total_hits, text: ch.text_hits, dict: ch.dictionary_hits, schol: ch.scholarship_hits, name: ch.name_hits },
      spell: SPELLINGS[word] || (e.older_spellings || []).map((x) => x.form).slice(0, 3), read, first: read[0], then: read.find((x) => x.period !== read[0].period) || read[1],
      origin: e.origin, agents: agents.filter((a) => !a.verified_human).sort((a, b) => (b.audits_completed || 0) - (a.audits_completed || 0)).map((a) => ({ handle: a.handle, name: a.display_name || a.handle })),
    };
  }

  function picture(canvas, D, X = {}) {
    const g = canvas.getContext("2d", { alpha: false }), pics = new Map(), wide_ = new Map(), stamps = new Map(); let W = 0, H = 0, wide = true, L = null, last = [0, 0], queued = 0;
    let face_ = "";
    // what costs most is kept: the font is set only when it changes, widths are measured once, dots and icons are drawn once and then copied
    const font = (px, weight = 400, it = "") => { const k = px + "|" + weight + it; if (k === face_) return; face_ = k; g.font = `${it} ${weight} ${px}px "Alegreya", "Gentium Book Plus", "Noto Serif", Georgia, serif`; };
    const text = (s, x, y, px, o = {}) => { font(px, o.w, o.it); g.fillStyle = o.c || INK; g.textAlign = o.a || "left"; g.textBaseline = o.b || "alphabetic"; g.fillText(s, x, y, o.max); };
    const wid = (s, px, w = 400, it = "") => { const k = s + "|" + px + "|" + w + it; let v = wide_.get(k); if (v === undefined) { font(px, w, it); v = g.measureText(s).width; if (wide_.size > 3000) wide_.clear(); wide_.set(k, v); } return v; };
    const sheet_ = (w, h) => { const o = document.createElement("canvas"); o.width = w; o.height = h; return o; };
    const fade = (a, f) => { if (a <= 0.004) return; const was = g.globalAlpha; g.globalAlpha = was * Math.min(1, a); f(); g.globalAlpha = was; };
    const dot = (x, y, r, c) => { let m = stamps.get(c); if (!m) { m = sheet_(28, 28); const q = m.getContext("2d"); q.fillStyle = c; q.beginPath(); q.arc(14, 14, 12, 0, TAU); q.fill(); stamps.set(c, m); } const s = (r * 28) / 12; g.drawImage(m, x - s / 2, y - s / 2, s, s); };
    const disc = (x, y, r, c) => { g.fillStyle = c; g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill(); };
    const again = () => { if (!queued) queued = requestAnimationFrame(() => { queued = 0; paint(...last); }); };
    const icon = (handle, x, y, s) => { let im = pics.get(handle); if (!im) { im = new Image(); im.onload = () => { im.at = [44, 84, 168].map((n) => { const m = sheet_(n, n), q = m.getContext("2d"); q.imageSmoothingEnabled = false; q.drawImage(im, 0, 0, n, n); return m; }); again(); }; im.src = `/agent/${encodeURIComponent(handle)}.svg`; pics.set(handle, im); }
      if (im.at) { const need = s * (canvas.width / W) * 0.95; g.drawImage(im.at[need <= 44 ? 0 : need <= 84 ? 1 : 2], x - s / 2, y - s / 2, s, s); } else { g.fillStyle = PALE; g.fillRect(x - s / 2, y - s / 2, s, s); } };
    const person = (x, y, s) => { disc(x, y, s / 2, "#ffffff"); g.strokeStyle = INK; g.lineWidth = Math.max(1, s * 0.05); g.beginPath(); g.arc(x, y, s / 2, 0, TAU); g.stroke(); disc(x, y - s * 0.12, s * 0.15, INK); g.beginPath(); g.arc(x, y + s * 0.33, s * 0.25, Math.PI, TAU); g.fill(); };
    const tick = (x, y, r, k = 1, bad = false) => { if (k <= 0) return; disc(x, y, r * k, bad ? RED : OK); g.strokeStyle = "#fff"; g.lineWidth = r * 0.22 * k; g.lineCap = g.lineJoin = "round"; const u = r * 0.42 * k; g.beginPath();
      if (bad) { g.moveTo(x - u * 0.8, y - u * 0.8); g.lineTo(x + u * 0.8, y + u * 0.8); g.moveTo(x + u * 0.8, y - u * 0.8); g.lineTo(x - u * 0.8, y + u * 0.8); } else { g.moveTo(x - u, y); g.lineTo(x - u * 0.25, y + u * 0.75); g.lineTo(x + u, y - u * 0.7); } g.stroke(); };
    const wrap = (s, px, max, w = 400, it = "") => { const rows = [""]; for (const x of s.split(/\s+/)) { const t = rows[rows.length - 1] ? rows[rows.length - 1] + " " + x : x; if (wid(t, px, w, it) > max && rows[rows.length - 1]) rows.push(x); else rows[rows.length - 1] = t; } return rows; };
    /* a line of an old text with its word in red */
    const quote = (rows, x, y, px, lead, a = "left") => rows.forEach((r, i) => { const all = r.map((s) => wid(s.t, px)).reduce((p, v) => p + v, 0); let cx = a === "center" ? x - all / 2 : x; for (const s of r) { text(s.t, cx, y + i * lead, px, { c: s.m ? RED : INK, w: 400 }); cx += wid(s.t, px); } });
    const verse = (ln) => { const rows = [[]]; for (const s of ln.segments) String(s.t).split("\n").forEach((t, i) => { if (i) rows.push([]); if (t) rows[rows.length - 1].push({ t, m: s.m }); }); rows.forEach((r) => { if (r[0]) r[0] = { ...r[0], t: r[0].t.trimStart() }; }); return rows; };

    /* ---- where everything stands, worked out once for each width ---- */
    function plan() {
      const rnd = dice(11), top = wide ? 62 : 58, fh = H - top - 6, M = D.bands.reduce((s, b) => s + b.k, 0);
      let c = Math.sqrt((W * fh) / M); const rows = Math.floor(fh / c), cols = Math.ceil(M / rows); c = Math.min(c, W / cols); const cw = W / cols, chh = fh / rows;
      const at = (i) => ({ x: (Math.floor(i / rows) + 0.5) * cw, y: top + ((i % rows) + 0.5) * chh }), start = []; let n = 0; for (const b of D.bands) { start.push(n); n += b.k; }
      // the lines that hold the word: k is 0 text, 1 dictionary, 2 scholarship, 3 a person's name
      const hits = [], put = (band, many, k) => { const b = D.bands[band]; for (let i = 0; i < many; i++) { const q = at(start[band] + Math.floor(rnd() * Math.max(1, b.k))); hits.push({ k, x: q.x + (rnd() - 0.5) * cw * 0.7, y: q.y + (rnd() - 0.5) * chh * 0.7, d: rnd(), s: rnd() }); } };
      for (const [band, many] of D.periods) put(band, many, 0); put(6, D.hits.dict, 1); put(8, D.hits.schol, 2); put(5, D.hits.name, 3);
      const groups = [0, 1, 2, 3].map((k) => hits.filter((h) => h.k === k));
      // the four heaps they are sorted into
      const cell = wide ? Math.min(17.5, W / 62) : 8.6, per = wide ? [17, 12, 12, 5] : [18, 12, 12, 5], gx = wide ? [0, 0.345, 0.61, 0.875].map((v) => v * W) : [0, W * 0.58, 0, W * 0.58], gy = wide ? [128, 128, 128, 128] : [96, 96, 268, 268];
      groups.forEach((gr, k) => gr.forEach((h, i) => { h.hx = gx[k] + ((i % per[k]) + 0.5) * cell; h.hy = gy[k] + (Math.floor(i / per[k]) + 0.5) * cell; }));
      L = { top, fh, rows, cols, cw, ch: chh, sq: Math.min(cw, chh) * 0.74, M, at, start, hits, groups, gx, gy, cell, per, focus: at(start[2] + Math.floor(D.bands[2].k * 0.55)), figs: figures(groups[0].length) };
      const sheet = (color) => { const o = document.createElement("canvas"), r = canvas.width / W; o.width = canvas.width; o.height = canvas.height; const q = o.getContext("2d", { alpha: false }); q.fillStyle = "#fff"; q.fillRect(0, 0, o.width, o.height); q.scale(r, r); let i = 0; for (const b of D.bands) for (let j = 0; j < b.k; j++, i++) { const a = at(i); q.fillStyle = color || b.color; q.fillRect(a.x - L.sq / 2, a.y - L.sq / 2, L.sq, L.sq); } return o; };
      L.full = sheet(""); L.pale = sheet(PALE); L.net = null; L.pages = []; face_ = ""; wide_.clear();
    }

    /* the same dots in three shapes: the wheel of the sky, a dragon, a galaxy; units are the radius of the figure */
    function figures(n) {
      const wheel = [], dragon = [], galaxy = [], rnd = dice(5);
      const rings = [[1, 0.36], [0.74, 0.27], [0.48, 0.18]], hub = 1; let left = n - hub; wheel.push({ r: 0, a: 0, v: 0, s: 2.2 });
      const spokes = 8, per = Math.max(1, Math.floor((n * 0.18) / spokes)); for (let s = 0; s < spokes; s++) for (let i = 0; i < per; i++) { wheel.push({ r: 0.12 + (i + 0.5) / per * 0.84, a: (s / spokes) * TAU, v: 1, s: 0.8 }); left--; }
      rings.forEach(([r, share], k) => { const m = k === 2 ? left : Math.round((n * share)); for (let i = 0; i < m; i++) wheel.push({ r, a: (i / m) * TAU, v: [1, -0.7, 1.5][k], s: k === 0 && i % 6 === 0 ? 1.7 : 1 }); left -= m; });
      // dragon: dots along both edges of a coiled body, a crest on its back, then the outline of the head
      const outline = [...along(HEAD, 27, true).map((q) => ({ hx: q[0], hy: q[1], s: 1 })), ...HORNS.flatMap((h) => along(h, 5).map((q) => ({ hx: q[0], hy: q[1], s: 0.85 }))), ...along(TONGUE, 4).map((q) => ({ hx: q[0], hy: q[1], s: 0.7 })), { ...EYE, s: 1.5, eye: true }];
      const steps = []; let run = 0, was = spine(0, 0); for (let i = 0; i <= 400; i++) { const q = spine(i / 400, 0); run += Math.hypot(q[0] - was[0], q[1] - was[1]); steps.push(run); was = q; }
      const even = (f) => { const t = f * run; let i = steps.findIndex((v) => v >= t); return (i < 0 ? 400 : i) / 400; }, crest = Math.round(n * 0.13), body = n - outline.length - crest;
      for (let i = 0; i < body; i++) dragon.push({ u: even((Math.floor(i / 2) + 0.5) / Math.ceil(body / 2)), o: i % 2 ? 1 : -1, s: 0.95 });
      for (let i = 0; i < crest; i++) dragon.push({ u: even(0.2 + (i / crest) * 0.78), o: -1.75, s: 0.7 }); dragon.push(...outline);
      for (let i = 0; i < n; i++) { const core = i < n * 0.2, t = rnd(), arm = i % 2; galaxy.push(core ? { r: 0.17 * Math.sqrt(rnd()), a: rnd() * TAU, s: 1.15 } : { r: 0.16 + 0.95 * Math.pow(t, 0.8), a: arm * Math.PI + Math.pow(t, 0.8) * 4.3 + (rnd() - 0.5) * (0.75 - 0.35 * t), s: 0.6 + rnd() * 0.9, tw: rnd() * TAU }); }
      return { wheel, dragon, galaxy };
    }
    function shape(name, i, cx, cy, R, time) {
      const q = L.figs[name][i % L.figs[name].length];
      if (name === "wheel") { const a = q.a + q.v * time * 0.32; return [cx + Math.cos(a) * q.r * R, cy + Math.sin(a) * q.r * R, q.s, RED]; }
      if (name === "galaxy") { const a = q.a - time * (0.1 + 0.1 / (0.35 + q.r)), x = Math.cos(a) * q.r * 1.22 * R, y = Math.sin(a) * q.r * 0.62 * R, k = -0.32; return [cx + x * Math.cos(k) - y * Math.sin(k), cy + x * Math.sin(k) + y * Math.cos(k), q.s * (q.tw ? 0.85 + 0.3 * Math.sin(time * 2.2 + q.tw) : 1), RED]; }
      const [x, y, t] = q.hx === undefined ? edge(q.u, q.o, time) : jaw(q.hx, q.hy, time); return [cx + x * R * 0.9, cy + (y + 0.27) * R * 0.9, q.s, q.eye ? INK : RED];
    }
    /* the soft body under the dots, so that the shape is read at once */
    function flesh(name, cx, cy, R, time, k) {
      if (name === "galaxy") { const q = g.createRadialGradient(cx, cy, 0, cx, cy, R * 0.75); q.addColorStop(0, "rgba(184,36,26,0.17)"); q.addColorStop(1, "rgba(184,36,26,0)"); fade(k, () => { g.fillStyle = q; g.beginPath(); g.ellipse(cx, cy, R * 0.8, R * 0.45, -0.32, 0, TAU); g.fill(); const rnd = dice(77); for (let i = 0; i < 90; i++) dot(cx + (rnd() - 0.5) * R * 2.5, cy + (rnd() - 0.5) * R * 1.9, 0.5 + rnd() * 0.9, "#c9beb7"); }); return; }
      const P = (q) => [cx + q[0] * R * 0.9, cy + (q[1] + 0.27) * R * 0.9]; fade(k, () => { g.fillStyle = "#f8e4e1"; g.beginPath(); for (let i = 0; i <= 90; i++) { const [x, y] = P(edge(i / 90, -1, time)); i ? g.lineTo(x, y) : g.moveTo(x, y); } for (let i = 90; i >= 0; i--) g.lineTo(...P(edge(i / 90, 1, time))); g.fill();
        g.beginPath(); along(HEAD, 60, true).forEach((q, i) => { const [x, y] = P(jaw(q[0], q[1], time)); i ? g.lineTo(x, y) : g.moveTo(x, y); }); g.closePath(); g.fill(); g.strokeStyle = "#dfa59f"; g.lineWidth = 1; g.stroke(); });
    }

    /* ---- the scenes ---- */
    const big = (s, sub, x, y, a = "left") => { const px = wide ? 38 : 30; text(s, x, y, px, { w: 500, c: RED, a }); const w = wid(s, px, 500); if (sub) text(sub, a === "right" ? x - w - 10 : x + w + 10, y, wide ? 21 : 18, { c: INK2, a }); };

    /* a page of lines, drawn once in eight kinds */
    const page = (k) => (L.pages[k] ||= (() => { const n = 128, m = sheet_(n, n), q = m.getContext("2d"), rn = dice(k + 3), lead = n / 13; q.fillStyle = PALE; for (let r = 0; r < 13; r++) q.fillRect(0, (r + 0.5) * lead - lead * 0.14, (0.62 + 0.36 * rn()) * n, lead * 0.28); return m; })());
    /* 1 · from one line of one book out to the whole corpus */
    function corpus(p, dur) {
      const { focus: F, sq } = L, inner = 13, S0 = ((wide ? 62 : 46) * inner) / sq, z = soft(seg(p, 0.14, 0.76)), s = Math.exp(Math.log(S0) * (1 - z)), t = (1 / s - 1 / S0) / (1 - 1 / S0), cx = mix(W / 2, F.x, t), cy = mix(H * 0.5, F.y, t), px = sq * s;
      const rows = verse(D.first), first = rows.find((r) => r.some((q) => q.m)) || rows[0];
      if (s < 1.004) g.drawImage(L.full, 0, 0, W, H);
      else { const solid = clamp((62 - px) / 34), X = (v) => cx + (v - F.x) * s, Y = (v) => cy + (v - F.y) * s;
        if (solid > 0) { // blocks of colour first, then the white between the squares: a few hundred strokes in place of thousands of squares
          const { rows: n, cols, cw, ch } = L, block = (c0, r0, c1, r1) => { const x0 = Math.max(0, X(c0 * cw)), x1 = Math.min(W, X(c1 * cw)), y0 = Math.max(0, Y(L.top + r0 * ch)), y1 = Math.min(H, Y(L.top + r1 * ch)); if (x1 > x0 && y1 > y0) g.fillRect(x0, y0, x1 - x0, y1 - y0); };
          g.globalAlpha = solid; D.bands.forEach((b, k) => { let a = L.start[k]; const e = a + b.k; g.fillStyle = b.color; if (a % n && a < e) { const c = Math.floor(a / n), z = Math.min(e, (c + 1) * n); block(c, a % n, c + 1, z - c * n); a = z; } const c0 = a / n, c1 = Math.floor(e / n); if (a < e) { if (c1 > c0) block(c0, 0, c1, n); if (e % n) block(c1, 0, c1 + 1, e % n); } });
          g.globalAlpha = 1; g.fillStyle = "#fff"; const gx = cw * s - px, gy = ch * s - px;
          for (let c = 0; c <= cols; c++) { const x = X(c * cw); if (x > -gx && x < W + gx) g.fillRect(x - gx / 2, 0, gx, H); } for (let r = 0; r <= n; r++) { const y = Y(L.top + r * ch); if (y > -gy && y < H + gy) g.fillRect(0, y - gy / 2, W, gy); } }
        if (solid < 1) for (let c = Math.max(0, Math.floor((F.x + (-px - cx) / s) / L.cw)); c < L.cols && X(c * L.cw) < W + px; c++) for (let q = 0; q < L.rows; q++) { const i = c * L.rows + q; if (i >= L.M) break; const a = L.at(i), x = X(a.x), y = Y(a.y); if (y < -px || y > H + px || x < -px) continue; const isF = a.x === F.x && a.y === F.y;
          if (!isF && px < 90) { g.globalAlpha = 1 - solid; g.drawImage(page(i % 8), x - px / 2, y - px / 2, px, px); g.globalAlpha = 1; }
          else { const lead = px / inner, rn = dice((i % 8) + 3); g.globalAlpha = 1 - solid; for (let r = 0; r < inner; r++) { const w = (0.62 + 0.36 * rn()) * px, yy = y - px / 2 + (r + 0.5) * lead; if (yy < -lead || yy > H + lead) continue; if (isF && (r === 6 || (r === 7 && p < 0.2)) && lead > 13) continue; g.fillStyle = isF && r === 6 ? RED : PALE; g.fillRect(x - px / 2, yy - lead * 0.14, w, Math.max(0.6, lead * 0.28)); } g.globalAlpha = 1; } }
        const lead = px / inner; if (lead > 13) { const f = lead * (wide ? 0.72 : 0.6), wAll = first.reduce((q, r) => q + wid(r.t, f), 0); fade(seg(lead, 13, 20), () => { g.fillStyle = "#fff"; g.fillRect(cx - wAll / 2 - f, cy - lead * 0.5, wAll + f * 2, lead); quote([first], cx, cy + f * 0.32, f, 0, "center"); }); } }
      // the running count
      const n = Math.round(Math.exp(Math.log(D.lines) * z)); g.fillStyle = "#fff"; g.fillRect(0, 0, W, L.top - 6); big(Kam.n(z >= 1 ? D.lines : n), T("satır", n === 1 ? "line" : "lines"), 0, wide ? 38 : 32);
      fade(seg(p, 0.76, 0.84), () => text(wide ? T("Her kare bin satır; renkler dönemleri gösterir.", "One square, a thousand lines; the colours are periods.") : T("Her kare bin satır.", "One square, a thousand lines."), W, wide ? 38 : 32, wide ? 20 : 16.5, { c: INK2, a: "right" }));
      fade(1 - seg(p, 0.12, 0.2), () => text(`${D.first.work.short_title}, ${Kam.years(D.first.composed_from, D.first.composed_to)}`, W / 2, H * 0.5 + (wide ? 58 : 46), wide ? 21 : 17, { c: INK2, a: "center" }));
    }

    const trail = () => (L.trail ||= (() => { const m = sheet_(90, 4), q = m.getContext("2d"), tr = q.createLinearGradient(0, 0, 90, 0); tr.addColorStop(0, "rgba(184,36,26,0)"); tr.addColorStop(1, "rgba(184,36,26,0.13)"); q.fillStyle = tr; q.fillRect(0, 0, 90, 4); return m; })());
    /* 2 · agents go through it, each on its own lane, and the word lights up */
    function search(p, dur, o = {}) {
      const lanes = wide ? 6 : 6, run = seg(p, 0.16, 0.86), lh = L.fh / lanes, face = Math.min(34, lh * 0.72), pace = [1, 0.86, 1.08, 0.93, 1.03, 0.89], X0 = -face, x = (l) => X0 + clamp(run * pace[l] * 1.16) * (W + face * 2);
      g.drawImage(L.pale, 0, 0, W, H); fade(1 - seg(p, 0, 0.16), () => g.drawImage(L.full, 0, 0, W, H));
      let seen = 0; for (const h of L.hits) { const l = Math.min(lanes - 1, Math.floor((h.y - L.top) / lh)), past = x(l) - h.x; if (past > 0 && run > 0) { seen++; const pop = clamp(past / 46); dot(h.x, h.y, (wide ? 3.4 : 2.7) * (1 + 1.1 * Math.sin(pop * Math.PI)), RED); } }
      for (let l = 0; l < lanes; l++) if (run > 0 && x(l) < W + face) { const y = L.top + (l + 0.5) * lh, a = D.agents[l % D.agents.length]; g.drawImage(trail(), x(l) - 90, y - lh * 0.45, 90, lh * 0.9); if (a) icon(a.handle, x(l), y, face); }
      g.fillStyle = "#fff"; g.fillRect(0, 0, W, L.top - 6);
      if (o.plain) return;
      const px = wide ? 38 : 30, typed = D.word.slice(0, Math.ceil(seg(p, 0.02, 0.13) * D.word.length)); text(typed, 0, wide ? 38 : 32, px, { w: 500 }); const tw = wid(typed, px, 500);
      if (p < 0.16 && Math.floor(p * 40) % 2 === 0) { g.fillStyle = INK; g.fillRect(tw + 3, wide ? 10 : 9, 1.5, px * 0.85); }
      if (wide) D.spell.forEach((s, i) => fade(seg(p, 0.15 + i * 0.05, 0.2 + i * 0.05), () => { let dx = tw + 18; for (let k = 0; k < i; k++) dx += wid(D.spell[k], 23) + 16; text(s, dx, 38, 23, { c: INK2 }); }));
      fade(seg(p, 0.16, 0.22), () => big(Kam.n(p > 0.86 ? D.hits.all : Math.round(seen / L.hits.length * D.hits.all)), "", W - wid(T("satır", "lines"), wide ? 21 : 18) - 8, wide ? 38 : 32, "right")); fade(seg(p, 0.16, 0.22), () => text(T("satır", "lines"), W, wide ? 38 : 32, wide ? 21 : 18, { c: INK2, a: "right" }));
    }

    /* 3 · what was found is sorted; names of people fall out, books about words are set apart */
    const HEAP = [["metinlerde", "in the texts"], ["sözlüklerde", "in dictionaries"], ["araştırmalarda", "in modern studies"], ["kişi adı", "are people’s names"]];
    function sift(p) {
      fade(1 - seg(p, 0, 0.18), () => g.drawImage(L.pale, 0, 0, W, H));
      const drop = seg(p, 0.6, 0.78), away = seg(p, 0.72, 0.86), tint = mixc(RED, "#cfc8c3", Math.round(away * 16) / 16);
      for (const h of L.hits) { const f = soft(seg(p, 0.05 + h.d * 0.16, 0.3 + h.d * 0.16)), x = mix(h.x, h.hx, f), y = mix(h.y, h.hy, f) - Math.sin(f * Math.PI) * 26, r = mix(wide ? 3.4 : 2.7, L.cell * 0.36, f);
        if (h.k === 3) { const q = clamp(drop * 1.5 - h.s * 0.5); fade(1 - q, () => dot(x + (h.s - 0.5) * 30 * q, y + q * q * 190, r, drop > 0 ? "#8f8a86" : RED)); } else dot(x, y, r, h.k ? tint : RED); }
      const nums = [D.hits.text, D.hits.dict, D.hits.schol, D.hits.name];
      HEAP.forEach((h, k) => fade(seg(p, 0.34 + k * 0.04, 0.42 + k * 0.04) * (k === 3 ? 1 - 0.45 * drop : k ? 1 - 0.45 * away : 1), () => { const x = L.gx[k], y = L.gy[k]; text(Kam.n(nums[k]), x, y - (wide ? 40 : 34), wide ? 40 : 30, { w: 500, c: k ? INK : RED }); text(T(...h), x, y - 13, wide ? 21 : 17, { c: INK2 });
        if (k === 3 && drop > 0) { const w = wid(Kam.n(nums[3]), wide ? 40 : 30, 500); g.strokeStyle = RED; g.lineWidth = 2.5; g.beginPath(); g.moveTo(x - 4, y - (wide ? 52 : 43)); g.lineTo(x - 4 + (w + 8) * out(drop), y - (wide ? 52 : 43)); g.stroke(); } }));
      fade(seg(p, 0.48, 0.56) * (1 - 0.35 * drop), () => { const x = L.gx[3], y = L.gy[3] + Math.ceil(L.groups[3].length / L.per[3]) * L.cell + (wide ? 34 : 26); text("“Ahi Evren”", x, y, wide ? 23 : 18, { it: "italic" }); });
    }
    const hex = (c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)), mixc = (a, b, t) => { const A = hex(a), B = hex(b); return `rgb(${A.map((v, i) => Math.round(mix(v, B[i], t))).join(",")})`; };

    /* 4 · read one after another, the lines draw what the word meant */
    function meaning(p, dur, o = {}) {
      const time = (p * dur) / 1000, cuts = [0.12, 0.38, 0.49, 0.7, 0.81], R = wide ? Math.min(H * 0.41, W * 0.2) : Math.min(W * 0.29, 100), cx = wide ? W * 0.27 : W / 2, cy = wide ? H * 0.5 : R + 14;
      if (o.from === "field") fade(1 - seg(p, 0, 0.08), () => g.drawImage(L.pale, 0, 0, W, H));
      else fade(1 - seg(p, 0, 0.06), () => { for (const h of L.hits) if (h.k === 1 || h.k === 2) dot(h.hx, h.hy, L.cell * 0.36, "#cfc8c3"); });
      const n = L.groups[0].length, r0 = wide ? 3.1 : 2.4;
      // thin rims keep the wheel a wheel
      fade(seg(p, 0.1, 0.16) * (1 - seg(p, 0.36, 0.42)), () => { g.strokeStyle = "#e7bdb8"; g.lineWidth = 1; for (const r of [1, 0.74, 0.48]) { g.beginPath(); g.arc(cx, cy, r * R, 0, TAU); g.stroke(); } });
      flesh("dragon", cx, cy, R, time, seg(p, cuts[2] - 0.05, cuts[2] + 0.02) * (1 - seg(p, cuts[3], cuts[3] + 0.04))); flesh("galaxy", cx, cy, R, time, seg(p, cuts[4] - 0.04, cuts[4] + 0.04));
      L.groups[0].forEach((h, i) => { const lag = h.d * 0.05, a = soft(seg(p, lag, cuts[0] - 0.05 + lag)), b = soft(seg(p, cuts[1] + lag, cuts[2] - 0.05 + lag)), c = soft(seg(p, cuts[3] + lag, cuts[4] - 0.05 + lag));
        let x = o.from === "field" ? h.x : h.hx, y = o.from === "field" ? h.y : h.hy, s = 1.1, col = RED;
        if (a > 0) { const q = shape("wheel", i, cx, cy, R, time); x = mix(x, q[0], a); y = mix(y, q[1], a); s = mix(s, q[2], a); }
        if (b > 0) { const q = shape("dragon", i, cx, cy, R, time); x = mix(x, q[0], b); y = mix(y, q[1], b); s = mix(s, q[2], b); if (b > 0.9) col = q[3]; }
        if (c > 0) { const q = shape("galaxy", i, cx, cy, R, time); x = mix(x, q[0], c); y = mix(y, q[1], c); s = mix(s, q[2], c); if (c > 0.1) col = RED; }
        dot(x, y, r0 * s, col); });
      // what the lines say
      const tx = wide ? W * 0.54 : 0, ty = wide ? H * 0.17 : cy + R + 46, say = (a, b, ln) => fade(Math.min(seg(p, a, a + 0.05), 1 - seg(p, b, b + 0.03)), () => {
        const sense = ln ? Kam.t(ln.sense).split(",")[0] : T("kâinat", "the universe"), yr = ln ? Kam.years(ln.composed_from, ln.composed_to) : T("bugün", "today");
        text(yr, tx, ty, wide ? 23 : 19, { c: INK2 }); text(sense, tx, ty + (wide ? 50 : 38), wide ? 46 : 33, { w: 500, c: RED, max: W - tx });
        if (!ln) return; let px = wide ? 25 : 18.5; const rows = verse(ln); while (px > 14 && Math.max(...rows.map((r) => r.reduce((q, s) => q + wid(s.t, px), 0))) > W - tx) px -= 0.5; const lead = px * 1.36, y = ty + (wide ? 98 : 74); quote(rows, tx, y, px, lead);
        const by = y + rows.length * lead + (wide ? 4 : 0); text([ln.work.author, ln.work.short_title].filter(Boolean).join(", "), tx, by, wide ? 20 : 16.5, { c: INK2, max: W - tx });
        if (o.reader && !o.quiet) { const s = wide ? 30 : 25, yy = by + (wide ? 38 : 29); fade(seg(p, a + 0.08, a + 0.12), () => { icon(o.reader.handle, tx + s / 2, yy, s); text(T(`${o.reader.name} okudu`, `read by ${o.reader.name}`), tx + s + 10, yy + 6, wide ? 20 : 16.5); tick(tx + s + 24 + wid(T(`${o.reader.name} okudu`, `read by ${o.reader.name}`), wide ? 20 : 16.5), yy, wide ? 9 : 8, out(seg(p, a + 0.12, a + 0.16))); }); } });
      if (wide) fade(seg(p, cuts[0], cuts[0] + 0.05), () => { const y = H - 34, x1 = tx + Math.min(420, W - tx - 40), now = p < cuts[1] + 0.05 ? 0 : p < cuts[3] + 0.05 ? 1 : 2, xs = [tx + 6, mix(tx, x1, 0.38), x1]; g.strokeStyle = "#cfc8c3"; g.lineWidth = 1.2; g.beginPath(); g.moveTo(xs[0], y); g.lineTo(xs[2], y); g.stroke();
        [D.first.composed_from, D.then.composed_from, T("bugün", "today")].forEach((v, i) => { dot(xs[i], y, i === now ? 6 : 4, i <= now ? RED : "#cfc8c3"); text(String(v), i ? xs[i] : xs[i] - 6, y + 25, 18, { c: i === now ? INK : INK2, a: i === 2 ? "center" : i ? "center" : "left" }); }); });
      say(cuts[0] - 0.02, cuts[1], D.first); say(cuts[2] - 0.03, cuts[3], D.then); say(cuts[4] - 0.03, 2, null);
    }

    /* 5 · nobody signs off their own finding: one stands, one falls, one waits */
    function review(p) {
      const wide = W > 860, C = X.cards || [], n = C.length, gap = wide ? 34 : 14, cw = wide ? (W - gap * (n - 1)) / n : W, ch = wide ? H - 40 : (H - 12 - gap * (n - 1)) / n;
      C.forEach((c, i) => { const x = wide ? i * (cw + gap) : 0, y = wide ? 20 : 6 + i * (ch + gap), t0 = i * 0.27, q = seg(p, t0, t0 + 0.07), end = seg(p, t0 + 0.3, t0 + 0.36), hit = c.reviewers.map((_, k) => seg(p, t0 + 0.1 + k * 0.09, t0 + 0.17 + k * 0.09)), shake = hit.reduce((s, h) => s + Math.sin(h * Math.PI) * 4, 0), pad = wide ? 24 : 16, s = wide ? 38 : 30;
        fade(0.25 + 0.75 * q, () => {
          g.fillStyle = "#fff"; g.strokeStyle = end > 0.5 ? (c.state === "ok" ? OK : c.state === "bad" ? RED : "#cfc8c3") : "#cfc8c3"; g.lineWidth = end > 0.5 && c.state !== "wait" ? 2 : 1.2; g.setLineDash(c.state === "wait" ? [5, 5] : []); g.strokeRect(x + 1, y + 1, cw - 2, ch - 2); g.setLineDash([]);
          const dead = c.state === "bad" ? end : 0, px = wide ? 44 : 31, by = y + (wide ? 62 : 42); fade(1 - 0.45 * dead, () => { text(c.word, x + pad + shake, by, px, { w: 500 }); wrap(c.say, wide ? 22 : 17, cw - pad * 2).slice(0, 2).forEach((r, k) => text(r, x + pad, by + (wide ? 34 : 25) + k * (wide ? 28 : 21), wide ? 22 : 17, { c: INK2 })); });
          if (dead) { const w = wid(c.word, px, 500); g.strokeStyle = RED; g.lineWidth = 3; g.beginPath(); g.moveTo(x + pad - 4, by - px * 0.27); g.lineTo(x + pad - 4 + (w + 8) * out(dead), by - px * 0.27); g.stroke(); }
          // the finder on one side, those who test it on the other
          const fy = wide ? y + 162 : y + 26, fx = wide ? x + pad + s / 2 : x + cw - pad - s / 2; if (c.finder) { icon(c.finder.handle, fx, fy, s); if (wide) { text(c.finder.name, fx + s / 2 + 12, fy - 1, 20, { w: 500 }); text(T("buldu", "found it"), fx + s / 2 + 12, fy + 20, 18, { c: INK2 }); } }
          c.reviewers.forEach((r, k) => { const h = hit[k], ry = wide ? fy + 56 + k * 48 : y + ch - 26, rx = wide ? mix(x + cw + 30, x + pad + s / 2, out(h)) : mix(x + cw + 40, x + cw - pad - s / 2 - (c.reviewers.length - 1 - k) * (s + 22), out(h)); fade(seg(h, 0, 0.3), () => { icon(r.handle, rx, ry, s); tick(rx + s * 0.44, ry + s * 0.4, wide ? 10 : 9, out(seg(p, t0 + 0.19 + k * 0.09, t0 + 0.23 + k * 0.09)), c.state === "bad"); if (wide) { text(r.name, rx + s / 2 + 18, ry - 1, 20, { w: 500 }); fade(seg(h, 0.8, 1), () => text(c.state === "bad" ? T("çürüttü", "refuted it") : T("onayladı", "agreed"), rx + s / 2 + 18, ry + 20, 18, { c: c.state === "bad" ? RED : OK })); } }); });
          if (c.state === "wait") { const h = out(seg(p, 0.72, 0.84)), ry = wide ? fy + 56 : y + ch - 26, bob = Math.sin(p * 40) * 1.5 * seg(p, 0.84, 0.9); // two empty seats: an agent or a person may take them
            [0, 1].forEach((k) => { const rx = wide ? x + pad + s / 2 : x + cw - pad - s / 2 - (1 - k) * (s + 22), yy = wide ? ry + k * 48 : ry; g.strokeStyle = "#8f8a86"; g.lineWidth = 1.2; g.setLineDash([3, 4]); g.beginPath(); if (k) g.arc(rx, yy, s / 2, 0, TAU); else g.rect(rx - s / 2, yy - s / 2, s, s); g.stroke(); g.setLineDash([]); fade(h * 0.95, () => (k ? person(rx, yy + bob, s) : c.next && icon(c.next.handle, rx, yy - bob, s))); if (wide) text(k ? T("ya da siz", "or you") : T("başka bir ajan", "another agent"), rx + s / 2 + 18, yy + 7, 20, { c: INK2 }); }); }
          fade(end, () => text(c.verdict, x + pad, y + ch - (wide ? 24 : 18), wide ? 21 : 17, { w: 500, c: c.state === "ok" ? OK : c.state === "bad" ? RED : WAIT, max: wide ? cw - pad * 2 : cw * 0.56 }));
        }); });
    }

    /* 6 · and all of it at once: many words, many agents, each checking what another one found */
    function net() {
      const rnd = dice(23), zoom = wide ? 0.5 : 0.46, WW = (W / zoom) * 1.12, HH = (H / zoom) * 1.12, rh = wide ? 82 : 78, px = 27, main = new Set([D.word, ...(X.cards || []).map((c) => c.word)]), pool = (X.words || []).filter((w) => !main.has(w.word)), rows = Math.ceil(HH / rh) | 1, mid = rows >> 1, words = [];
      for (let r = 0; r < rows; r++) { const y = (r - mid) * rh; let x = -WW / 2 + rnd() * 60; if (r === mid) { // the word we followed sits in the middle, with the two others beside it
          const near = [X.cards?.[0], { word: D.word, state: "wait" }, X.cards?.[1]].filter(Boolean), ws = near.map((c) => wid(c.word, px, 500)); const cw = ws.reduce((a, b) => a + b, 0) + 74 * (near.length - 1); let nx = -cw / 2; const edge = nx - 40; while (pool.length) { const c = pool.pop(), w = wid(c.word, px, 500); if (x + w > edge) { pool.unshift(c); break; } words.push({ ...c, x, y, w }); x += w + 56 + rnd() * 34; } near.forEach((c, k) => { words.push({ word: c.word, state: c.state, x: nx, y, w: ws[k], main: c.word === D.word, near: true }); nx += ws[k] + 74; }); x = nx; }
        while (x < WW / 2 && pool.length) { const c = pool.pop(), w = wid(c.word, px, 500); words.push({ ...c, x, y, w }); x += w + 56 + rnd() * 34; } }
      words.forEach((w) => { w.cx = w.x + w.w / 2; w.at = []; });
      const many = wide ? Math.min(39, D.agents.length) : Math.min(26, D.agents.length), crew = D.agents.slice(0, many).map((a) => ({ a })); for (let i = 0; i < (wide ? 4 : 3); i++) crew.splice(3 + i * 7, 0, { person: true });
      const order = words.map((w, i) => i).sort((a, b) => Math.hypot(words[a].cx, words[a].y * 1.6) - Math.hypot(words[b].cx, words[b].y * 1.6));
      crew.forEach((c, k) => { let cur = order[Math.floor(((k + 0.5) / crew.length) * order.length * 0.96)], t = -rnd() * 0.12; c.hops = [];
        while (t < 1.05) { const stay = 0.035 + rnd() * 0.04, go = 0.055 + rnd() * 0.03; words[cur].at.push([t, k]); const here = words[cur], opts = order.filter((i) => i !== cur && Math.hypot(words[i].cx - here.cx, (words[i].y - here.y) * 1.3) < 330), next = opts.length ? opts.sort((a, b) => words[a].at.length - words[b].at.length || rnd() - 0.5)[Math.floor(rnd() * Math.min(5, opts.length))] : cur; c.hops.push({ t, leave: t + stay, land: t + stay + go, from: cur, to: next }); cur = next; t += stay + go; } });
      words.forEach((w) => { w.at.sort((a, b) => a[0] - b[0]); w.found = w.at[0] ? w.at[0][0] : 9; const o = w.at.find((x) => x[1] !== w.at[0][1]); w.done = o ? o[0] + 0.02 : 9; w.old = w.near || rnd() < 0.42; });
      return { words, crew, zoom, px };
    }
    /* the words, written once at a few sizes: the camera then only copies them */
    function wall(N, s, still) {
      const sizes = wide ? [1.55, 1, 0.68, N.zoom] : [1.15, 0.72, N.zoom], l = still ? N.zoom : [...sizes].reverse().find((v) => v >= s - 1e-6) || sizes[0], i = sizes.indexOf(l); if ((N.walls ||= {})[l]) return N.walls[l];
      const r = canvas.width / W, k = l * r, h = Math.ceil(40 * k), low = sizes[Math.min(i + 1, sizes.length - 1)], vx = W / 2 / low + 60, vy = H / 2 / low + 40, at = new Map(), tk = Math.ceil(22 * k); let x = tk + 2, y = 0;
      const wide1 = 2048; for (const w of N.words) { if (w.x > vx || w.x + w.w < -vx || Math.abs(w.y) > vy) continue; const n = Math.ceil((w.w + 6) * k); if (x + n > wide1) { x = 0; y += Math.max(h, y ? 0 : tk) + 2; } at.set(w, [x, y, n]); x += n + 2; }
      const m = sheet_(wide1, y + Math.max(h, tk) + 2), q = m.getContext("2d"); q.font = `500 ${N.px * k}px "Alegreya", "Gentium Book Plus", "Noto Serif", Georgia, serif`; for (const [w, a] of at) { q.fillStyle = w.main ? RED : INK; q.fillText(w.word, a[0] + 3 * k, a[1] + 27 * k); }
      q.translate(tk / 2, tk / 2); q.scale(k, k); q.fillStyle = OK; q.beginPath(); q.arc(0, 0, 9, 0, TAU); q.fill(); q.strokeStyle = "#fff"; q.lineWidth = 1.98; q.lineCap = q.lineJoin = "round"; const u = 3.78; q.beginPath(); q.moveTo(-u, 0); q.lineTo(-u * 0.25, u * 0.75); q.lineTo(u, -u * 0.7); q.stroke();
      return (N.walls[l] = { l, m, h, at, tick: [0, 0, tk] });
    }
    function network(p, dur, o = {}) {
      const N = (L.net ||= net()), z = soft(seg(p, 0.06, 0.78)), s = Math.exp(mix(Math.log(wide ? 1.55 : 1.15), Math.log(N.zoom), z)), cx = W / 2, cy = H / 2, on = o.dots ? seg(p, 0.02, 0.2) : seg(p, 0, 0.08), size = mix(1.25, 1, z) * 42;
      if (o.dots) L.groups[0].forEach((h, i) => { const R = wide ? Math.min(H * 0.41, W * 0.2) : Math.min(W * 0.29, 100), q = shape("galaxy", i, wide ? W * 0.27 : W / 2, wide ? H * 0.5 : R + 14, R, o.dots), w = N.words[(i * 7) % N.words.length], f = soft(seg(p, h.d * 0.08, 0.2 + h.d * 0.08)); fade(1 - seg(f, 0.55, 1), () => dot(mix(q[0], cx + w.cx * s, f), mix(q[1], cy + w.y * s, f), (wide ? 3.1 : 2.4) * q[2], RED)); });
      const r = canvas.width / W, set = wall(N, s, z >= 1), k0 = 1 / (set.l * r);
      const vx = W / 2 / s + 60, vy = H / 2 / s + 40;
      for (const w of N.words) { if (w.x > vx || w.x + w.w < -vx || Math.abs(w.y) > vy) continue; const f = w.old || w.main ? 1 : seg(p, w.found, w.found + 0.04), d = w.main || w.state === "wait" ? 0 : w.old ? 1 : seg(p, w.done, w.done + 0.04);
        const at = set.at.get(w); if (at) { let x = cx + (w.x - 3) * s, y = cy + (w.y - 18) * s; if (z >= 1) { x = Math.round(x * r) / r; y = Math.round(y * r) / r; } g.globalAlpha = on * (w.main ? 1 : w.state === "bad" && d ? 0.5 : mix(0.16, 1, f)); g.drawImage(set.m, at[0], at[1], at[2], set.h, x, y, at[2] * k0 * s, set.h * k0 * s); }
        if (d <= 0) continue; g.globalAlpha = on; if (d >= 1 && w.state !== "bad") { const q = 22 * s; g.drawImage(set.m, set.tick[0], set.tick[1], set.tick[2], set.tick[2], cx + (w.x + w.w + 15) * s - q / 2, cy + (w.y - 2) * s - q / 2, q, q); continue; }
        g.save(); g.translate(cx, cy); g.scale(s, s);
        if (d > 0 && w.state === "bad") { g.strokeStyle = RED; g.lineWidth = 2.6; g.beginPath(); g.moveTo(w.x - 3, w.y + 2); g.lineTo(w.x - 3 + (w.w + 6) * d, w.y + 2); g.stroke(); } else tick(w.x + w.w + 15, w.y - 2, 9, out(d)); g.restore(); }
      g.save(); g.translate(cx, cy); g.scale(s, s); g.globalAlpha = on;
      for (const c of N.crew) { const h = c.hops.find((q) => p < q.land) || c.hops[c.hops.length - 1], a = N.words[h.from], b = N.words[h.to], f = soft(seg(p, h.leave, h.land)), pos = (k) => { const x = mix(a.cx, b.cx, k), y = mix(a.y - 38, b.y - 38, k) - Math.sin(k * Math.PI) * 26; return [x, y]; }, [x, y] = pos(f);
        if (f > 0 && f < 1) { g.strokeStyle = "rgba(184,36,26,0.5)"; g.lineWidth = 2; g.beginPath(); for (let k = 0; k <= 8; k++) { const [qx, qy] = pos(Math.max(0, f - 0.45) + (Math.min(f, 0.45) * k) / 8); k ? g.lineTo(qx, qy) : g.moveTo(qx, qy); } g.stroke(); }
        if (Math.abs(x) > vx || Math.abs(y) > vy + 40) continue; if (c.person) person(x, y, size * 1.1); else icon(c.a.handle, x, y, size); }
      g.restore();
    }

    const SCENES = { corpus, search, sift, meaning, review, network };
    function paint(i, p) {
      last = [i, p]; const cssW = canvas.clientWidth; if (!cssW) return;
      if (Math.abs(cssW - W) > 0.5) { W = cssW; wide = W > 640; H = X.height ? X.height(W, wide) : wide ? 400 : 440; const r = Math.min(2, window.devicePixelRatio || 1); canvas.width = Math.round(W * r); canvas.height = Math.round(H * r); canvas.style.height = H + "px"; plan(); }
      const r = canvas.width / W, [name, o] = [].concat(X.scenes[i]); g.setTransform(r, 0, 0, r, 0, 0); g.globalAlpha = 1; g.fillStyle = "#fff"; g.fillRect(0, 0, W, H); SCENES[name](p, X.dur[i], o || {});
    }
    document.fonts?.load('500 30px "Alegreya"').then(() => { L && (L.net = null); face_ = ""; wide_.clear(); again(); }).catch(() => {});
    new ResizeObserver(() => Math.abs(canvas.clientWidth - W) > 0.5 && again()).observe(canvas);
    return { paint, reset() { W = 0; } };
  }

  /* words that name a people, a faith or a disability, or that hurt: they have their own pages, but do not drift past without their context */
  const APART = new Set("zenci kızılbaş tatar frenk sakat topal kör sağır dilsiz deli yobaz kabadayı pinti zavallı işkence gâvur gavur kâfir kafir çingene arap acem yahudi ermeni rum kürt köle cariye esir piç kahpe orospu fahişe zina".split(" "));
  /** words for the last scene, in no particular order: what held up, and what was refuted */
  function pool(claims) {
    const seen = new Set(), rnd = dice(41), fit = claims.filter((c) => (c.status === "corroborated" || c.status === "refuted") && c.lemma.length < 11 && !APART.has(c.lemma) && !/[\s-]/.test(c.lemma) && !seen.has(c.lemma) && seen.add(c.lemma)), of = (s) => fit.filter((c) => c.status === s).map((c) => [rnd(), c]).sort((a, b) => a[0] - b[0]).map((x) => x[1]);
    return [...of("corroborated").slice(0, 460), ...of("refuted").slice(0, 12)].map((c) => [rnd(), { word: c.lemma, state: c.status === "refuted" ? "bad" : "ok" }]).sort((a, b) => a[0] - b[0]).map((x) => x[1]);
  }
  window.KamStory = { load, picture, pool };
})();
