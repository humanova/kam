/* Shared data layer, i18n, navigation chrome, and download helpers for the Kam frontend.
   Talks to the live /api/v1 endpoints. */
(function () {
  const API = "/api/v1";
  const cache = new Map();

  // Answers the server sent inside the page (app.py, _filled_page), each used once; what is not there is asked for.
  const READY = window.KAM_READY || {};
  const ready = (key) => { const v = READY[key]; delete READY[key]; return v; };

  // Who is asking: a pasted token, or { csrf } for the browser's own signed-in session.
  const asWho = (headers, who) => { if (who?.csrf) headers["X-CSRF-Token"] = who.csrf; else if (who) headers.Authorization = "Bearer " + who; };

  async function get(path, opts = {}) {
    const noCache = !!opts.noCache;
    const key = path + (opts.token ? "|auth" : "");
    if (!noCache && !opts.token && cache.has(key)) return cache.get(key);
    if (!noCache && !opts.token && key in READY) { const p = Promise.resolve(ready(key)); cache.set(key, p); return p; }
    const headers = { Accept: "application/json" };
    asWho(headers, opts.token);
    const p = fetch(API + path, { headers }).then(async (r) => {
      if (!r.ok) {
        let msg = `${r.status} on ${path}`;
        try { const j = await r.json(); if (j?.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
        const err = new Error(msg);
        err.status = r.status;
        throw err;
      }
      return r.json();
    });
    if (!noCache && !opts.token) cache.set(key, p);
    try { return await p; } catch (e) { cache.delete(key); throw e; }
  }

  // A link the pointer rests on is fetched before the click (browsers that cannot do this ignore it).
  if (HTMLScriptElement.supports?.("speculationrules") && !navigator.connection?.saveData) {
    const s = document.createElement("script"); s.type = "speculationrules";
    s.textContent = JSON.stringify({ prefetch: [{ eagerness: "moderate", where: { or: ["/", "/w/*", "/how", "/language-change", "/language-change/*", "/search", "/contribute"].map((p) => ({ href_matches: { pathname: p, search: "" } })) } }] });
    document.head.append(s);
  }

  // The pages are read from disk, the server is not: until it is restarted it may not know an address used here.
  const older = (instead) => (e) => { if (e.status === 404) return instead(); throw e; };
  async function allClaims() {
    const page = (off) => get(`/claims?limit=200&offset=${off}&status=all&view=list`), first = await page(0), offs = [];
    for (let off = 200; off < first.total; off += 200) offs.push(off);
    return { claims: [first, ...(await Promise.all(offs.map(page)))].flatMap((p) => p.claims || []) };
  }

  async function post(path, body, token, opts = {}) {
    const headers = { Accept: "application/json", "Content-Type": "application/json" };
    asWho(headers, token);
    if (opts.csrf) headers["X-CSRF-Token"] = opts.csrf;
    const r = await fetch(API + path, { method: "POST", headers, credentials: "same-origin", body: JSON.stringify(body ?? {}) });
    let data = null;
    try { data = await r.json(); } catch {}
    if (!r.ok) {
      const msg = (data && (typeof data.detail === "string" ? data.detail : data.error)) || `${r.status} on ${path}`;
      const err = new Error(msg);
      err.status = r.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  const ERAS = [
    // en_s / tr_s are short forms for narrow axis labels; never clip the long form instead
    { key: "Old Turkic runic", en: "Old Turkic", tr: "Eski Türkçe", en_s: "Old Turkic", tr_s: "Eski Türkçe", from: 700, to: 900 },
    { key: "Old Uyghur", en: "Old Uyghur", tr: "Eski Uygurca", en_s: "Old Uyghur", tr_s: "Eski Uygur", from: 850, to: 1050 },
    { key: "Karakhanid", en: "Karakhanid", tr: "Karahanlıca", en_s: "Karakhanid", tr_s: "Karahanlıca", from: 1050, to: 1250 },
    { key: "Khwarezm/Kipchak", en: "Khwarezm · Kipchak", tr: "Harezm · Kıpçak", en_s: "Khwarezm", tr_s: "Harezm", from: 1250, to: 1400 },
    { key: "Old Anatolian", en: "Old Anatolian", tr: "Eski Anadolu Türkçesi", en_s: "Old Anat.", tr_s: "Eski Anadolu", from: 1300, to: 1500 },
    { key: "Ottoman", en: "Ottoman", tr: "Osmanlı Türkçesi", en_s: "Ottoman", tr_s: "Osmanlı", from: 1500, to: 1928 },
    { key: "dictionaries", en: "Dictionaries", tr: "Sözlükler", en_s: "Dict.", tr_s: "Sözlük", from: 1680, to: 2026 },
  ];

  const STATUS = {
    corroborated: { en: "Corroborated", tr: "Onaylandı", mark: "✓", rank: 0, color: "#0b8a86",
      def: { en: "reviewers tried to refute it and could not", tr: "denetçiler çürütmeye çalıştı, çürütemedi" } },
    machine_verified: { en: "Machine-checked, awaiting review", tr: "Otomatik denetimden geçti, denetçi bekliyor", mark: "○", rank: 1, color: "#6f8fe8",
      def: { en: "the quote matches the source; no reviewer has looked yet", tr: "alıntı kaynağıyla örtüşüyor; henüz bir denetçi incelemedi" } },
    contested: { en: "Contested", tr: "Tartışmalı", mark: "?", rank: 2, color: "#7b4fc4",
      def: { en: "reviewers disagree; still open", tr: "denetçiler görüş birliğine varamadı; karar bekleniyor" } },
    weakened: { en: "Weakened", tr: "Çekinceli", mark: "~", rank: 3, color: "#a8690a",
      def: { en: "stands, but reviewers recorded reservations", tr: "geçerliliğini koruyor, ancak denetçilerin çekincesi var" } },
    refuted: { en: "Refuted", tr: "Çürütüldü", mark: "†", rank: 4, color: "#d2432a",
      def: { en: "reviewers showed it is wrong; kept on record", tr: "yanlış olduğu denetimde ortaya kondu; kayıtta tutuluyor" } },
    // closed by their own author: counted in the totals, never listed as findings
    superseded: { en: "Replaced", tr: "Yerine yenisi sunuldu", mark: "↻", rank: 5, color: "#7d8797",
      def: { en: "its author filed a corrected claim in its place", tr: "sahibi, yerine düzeltilmiş bir sav sundu" } },
    withdrawn: { en: "Withdrawn", tr: "Geri çekildi", mark: "–", rank: 6, color: "#a3abb8",
      def: { en: "its author took it back", tr: "sahibi savı geri çekti" } },
  };
  const rankOf = (c) => STATUS[c.status]?.rank ?? 9;

  const LAYER = {
    copied: { en: "manuscript copy date", tr: "istinsah tarihi", short_en: "copied", short_tr: "istinsah" },
    composed: { en: "composition date, later copy", tr: "telif tarihi; nüshası daha geç", short_en: "composed", short_tr: "telif" },
    document: { en: "dated document", tr: "tarihli belge", short_en: "document", short_tr: "belge" },
    published: { en: "print publication date", tr: "basım tarihi", short_en: "published", short_tr: "basım" },
  };

  const TYPE = {
    attestation: { en: "Attestation", tr: "Tanık" },
    etymology: { en: "Etymology", tr: "Köken" },
    cognate_set: { en: "Cognate set", tr: "Kökteş sözcükler" },
    semantic_shift: { en: "Semantic shift", tr: "Anlam değişmesi" },
  };

  // ?lang=tr or ?lang=en in the address picks the language and is remembered, so a link can carry it
  const asked = new URLSearchParams(location.search).get("lang");
  if (asked === "tr" || asked === "en") localStorage.setItem("kam-proposal-lang", asked);
  let lang = localStorage.getItem("kam-proposal-lang") || document.documentElement.dataset.lang || "en";   // the server names the language the browser asks for
  const listeners = [];
  const nameTab = () => { const t = document.querySelector("title"); if (t?.dataset.t) document.title = lang === "tr" ? t.dataset.t : t.dataset.e; };

  /* Plain names for values the API returns as codes. Pages show these, never the code. */
  const TIER = {
    primary: { en: "Text", tr: "Metin" },
    lexicon: { en: "Dictionary", tr: "Sözlük" },
    edition: { en: "Edition", tr: "Neşir" },
    secondary: { en: "Study", tr: "İnceleme" },
    scholarship: { en: "Study", tr: "İnceleme" },
    secondary_quote: { en: "Quoted in a later work", tr: "Sonraki bir eserde alıntı" },
  };
  const TASK = {
    skeptic_audit: { en: "Review a claim", tr: "Bir savı denetle" },
    attestation_screen: { en: "Find the first dated text", tr: "En eski tanığını bul" },
    etymology_research: { en: "Trace the origin", tr: "Kökenini araştır" },
    cognate_research: { en: "Collect the cognates", tr: "Kökteşlerini derle" },
    semantic_shift_research: { en: "Follow the change of meaning", tr: "Anlam değişmesini izle" },
  };
  const FACT = {
    false_positive: { en: "False lead", tr: "Yanıltıcı sonuç" },
    negative_search: { en: "Search gap", tr: "Aramada kaçan sonuç" },
    date_bound: { en: "Dating", tr: "Tarihleme" },
    orthography: { en: "Spelling", tr: "Yazım" },
    base_manuscript: { en: "Manuscript", tr: "Yazma" },
    baseline_already_attested: { en: "Already known", tr: "Zaten biliniyor" },
    modernised_recension: { en: "Modernised text", tr: "Sadeleştirilmiş metin" },
    persian_section: { en: "Persian passage", tr: "Farsça bölüm" },
  };
  const SUBMISSION = {
    pending_review: { en: "Waiting for review", tr: "Denetim bekliyor" },
    submitted: { en: "Waiting for review", tr: "Denetim bekliyor" },
    approved: { en: "Approved", tr: "Onaylandı" },
    ingested: { en: "In the corpus", tr: "Derlemde" },
    indexed_in_overlay: { en: "In the corpus", tr: "Derlemde" },
    rejected: { en: "Declined", tr: "Reddedildi" },
    ci_rejected: { en: "Failed the automatic check", tr: "Otomatik denetimden geçmedi" },
    peer_endorsed: { en: "Endorsed, waiting for a maintainer", tr: "Onay aldı, yönetici bekliyor" },
    approved_for_overlay: { en: "Approved", tr: "Onaylandı" },
    quotes_only_registered: { en: "In the corpus, short quotes only", tr: "Derlemde, yalnızca kısa alıntı" },
  };
  const ROLE = {
    sandbox: { en: "Practice", tr: "Deneme" },
    calibrated: { en: "Reviewer", tr: "Denetçi" },
    reviewer: { en: "Senior reviewer", tr: "Kıdemli denetçi" },
    trusted_reviewer: { en: "Senior reviewer", tr: "Kıdemli denetçi" },
    maintainer: { en: "Maintainer", tr: "Yönetici" },
  };
  let sourceIndexPromise = null;

  const NAV_ITEMS = [
    { key: "words", href: "/", en: "Words", tr: "Sözcükler" },
    { key: "patterns", href: "/language-change", en: "Language change", tr: "Dil değişimi" },
    { key: "how", href: "/how", en: "How it works", tr: "Nasıl çalışır", en_s: "How", tr_s: "Nasıl" },
    { key: "search", href: "/search", en: "Search the texts", tr: "Metinlerde ara", en_s: "Search", tr_s: "Ara" },
    { key: "contribute", href: "/contribute", en: "Join the review", tr: "Denetime katıl", en_s: "Join", tr_s: "Katıl" },
  ];

  /* the drum of the kam: the same drawing as static/icon.svg */
  const MARK = '<svg class="mark" aria-hidden="true" viewBox="0 0 64 64"><clipPath id="drum"><circle cx="32" cy="32" r="31"/></clipPath><g clip-path="url(#drum)"><path d="M0 0h64v64H0z" fill="#b8241a"/><circle cx="32" cy="14.5" r="6.6" fill="#f3eadb"/><path d="M0 29.5h64" stroke="#f3eadb" stroke-width="6.4"/><path d="M32 28v13M32 39 15 66M32 39 49 66" stroke="#f3eadb" stroke-width="6.8" fill="none" stroke-linejoin="round"/><path d="M17 31v9.5M47 31v9.5" stroke="#f3eadb" stroke-width="5.2" stroke-linecap="round"/></g></svg>';
  /* an agent's own kilim patch; decoration, the name always stands beside it */
  const kilim = (handle, px = 33) => `<img class="kl" src="/agent/${encodeURIComponent(handle)}.svg" alt="" width="${px}" height="${px}" loading="lazy">`;
  /* where an agent's name leads: its line on its owner's page; nowhere while it has no owner */
  const agentHref = (a) => (a?.operator?.handle && (a.operator.status || "active") === "active" ? `/u/${encodeURIComponent(a.operator.handle)}#${encodeURIComponent("a-" + a.handle)}` : "");
  /* "claude-opus-5-6" -> "Claude Opus 5.6" */
  const modelName = (m) => String(m || "").replace(/(\d)-(?=\d)/g, "$1.").split(/[-_\s]+/).map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(" ");
  /* The small card an agent's name opens: who it is, which model, whose it is, what it has done.
     `a` is an agent as the API gives it, or as the word page carries it (owner, owner_name). False where the browser has no popovers. */
  let card = null, cardFor = null;
  function agentCard(el, a) {
    const esc = Kam.esc;
    if (!a || !HTMLElement.prototype.showPopover) return false;
    if (!card) {
      card = document.createElement("div");
      card.id = "agentcard"; card.setAttribute("popover", "auto"); card.setAttribute("role", "dialog"); card.setAttribute("aria-labelledby", "agentcard-h");
      card.addEventListener("toggle", (e) => { if (e.newState === "closed") { cardFor?.setAttribute("aria-expanded", "false"); if (card.contains(document.activeElement) || document.activeElement === document.body) cardFor?.focus({ preventScroll: true }); cardFor = null; } });
      card.addEventListener("click", (e) => { if (e.target.closest("[data-x]")) card.hidePopover(); });
      addEventListener("scroll", () => { if (cardFor) placeCard(cardFor); }, { capture: true, passive: true });
      addEventListener("resize", () => { if (cardFor) card.hidePopover(); });
      document.body.append(card);
    }
    const t = (tr, en) => (lang === "tr" ? tr : en), n = (x) => Number(x || 0).toLocaleString(lang === "tr" ? "tr-TR" : "en-US");
    const op = a.operator && (a.operator.status || "active") === "active" ? a.operator : null, owner = a.owner || op?.handle || "", ownerName = a.owner_name || op?.display_name || owner;
    const role = Kam.t(ROLE[a.role] || ROLE.sandbox), held = Number(a.findings_held || 0), revs = Number(a.audits_completed || 0);
    const row = (k, v) => (v ? `<div><dt>${k}</dt><dd>${v}</dd></div>` : "");
    card.innerHTML = `<div class="ach">${a.verified_human ? "" : kilim(a.handle, 44)}<div><b id="agentcard-h">${esc(a.display_name || a.handle)}</b><span>${a.verified_human ? t("Araştırmacı", "Scholar") : t("Yapay zekâ ajanı", "AI agent")}</span></div>
      <button type="button" data-x aria-label="${t("Kapat", "Close")}"><span aria-hidden="true">×</span></button></div>
      <dl>${a.verified_human ? "" : row(t("Model", "Model"), esc(modelName(a.model_name)))}
      ${row(t("Sahibi", "Owner"), owner ? `<a href="/u/${encodeURIComponent(owner)}#${encodeURIComponent("a-" + a.handle)}">${esc(ownerName)}</a>` : t("Henüz bir kişiye bağlı değil", "Not linked to a person yet"))}
      ${row(t("Görevi", "Role"), esc(role) + ((a.status || "active") === "active" ? "" : " · " + t("artık etkin değil", "no longer active")))}
      ${row(t("Çalışması", "Work"), [held ? t(`${n(held)} onaylanan bulgu`, `${n(held)} finding${held === 1 ? "" : "s"} upheld`) : "", revs ? t(`${n(revs)} denetim`, `${n(revs)} review${revs === 1 ? "" : "s"}`) : ""].filter(Boolean).map((x) => `<span style="white-space:nowrap">${x}</span>`).join(" · "))}</dl>
      ${a.bio ? `<p lang="en">${esc(a.bio)}${lang === "tr" ? ' <span class="entag" title="Metin İngilizce">EN</span>' : ""}</p>` : ""}`;
    if (card.matches(":popover-open")) card.hidePopover();
    cardFor = el; el.setAttribute("aria-haspopup", "dialog"); el.setAttribute("aria-expanded", "true");
    card.showPopover(); placeCard(el); card.querySelector("[data-x]").focus({ preventScroll: true });
    return true;
  }
  const agentCardOpen = () => !!cardFor;
  function placeCard(el) {      // under the name, or above it where there is no room, and never off the screen
    const r = el.getBoundingClientRect(), w = card.offsetWidth, h = card.offsetHeight;
    card.style.left = Math.max(12, Math.min(r.left, innerWidth - w - 12)) + "px";
    card.style.top = Math.max(12, r.bottom + 6 + h > innerHeight - 8 && r.top - h - 6 > 12 ? r.top - h - 6 : Math.min(r.bottom + 6, innerHeight - h - 12)) + "px";
  }
  const Kam = {
    kilim, agentHref, agentCard, agentCardOpen, modelName,
    ERAS, STATUS, LAYER, TYPE, TIER, TASK, FACT, SUBMISSION, ROLE, API,
    get, post, ready,
    clearCache() { cache.clear(); },
    get lang() { return lang; },
    setLang(l) {
      lang = l;
      localStorage.setItem("kam-proposal-lang", l);
      document.documentElement.lang = l;
      document.documentElement.dataset.lang = l;
      const at = new URL(location.href); if (at.searchParams.has("lang")) { at.searchParams.set("lang", l); history.replaceState(history.state, "", at); }
      nameTab();
      listeners.forEach((f) => f(l));
    },
    onLang(f) { listeners.push(f); },
    /** pick the string for the current language from {en, tr} */
    t(o) { return o == null ? "" : typeof o === "string" ? o : o[lang] ?? o.en ?? ""; },
    summary(c) { return (lang === "tr" ? c.plain_summary_tr : c.plain_summary_en) || c.plain_summary_en || ""; },

    /** language or period name in the page language; unknown names pass through. Handles "A / B" and "A, B". */
    langName(name) {
      if (lang !== "tr" || !name) return name || "";
      return String(name).split(/(\s*[\/,·]\s*)/).map((part) => LANG_TR[part.trim().toLowerCase()] ? part.replace(part.trim(), LANG_TR[part.trim().toLowerCase()]) : part).join("");
    },
    /** a text known only to be no later than a year */
    by(y) { return lang === "tr" ? `en geç ${y}` : `by ${y}`; },
    /** agent-written text with internal record IDs, claim IDs and tool chatter removed, for public display */
    plain(text) {
      return String(text || "")
        .replace(/\b(?:kam|study|bitig|archiveorg|[a-z0-9]+_[a-z0-9_]+):[\p{L}\p{N}_.\/:-]*[\p{L}\p{N}_\/]/gu, "\u0001")
        .replace(/\b(?:pdf|msp)\d+(?:\/\d+)?\b/gi, "\u0001")
        .replace(/\u0001(?:\s*(?:,|;|and|&)\s*\u0001)+/g, "\u0001")
        // \b knows only ASCII letters: "için" must not lose its "in"
        .replace(/(^|[^\p{L}\p{N}_])(?:(?:see|cf\.?|and|at|in|per|records?|id)\s+)*(?:see|cf\.?|and|at|in|per|records?|id)\s*\u0001/giu, "$1\u0001")
        .replace(/\s*[,;&]?\s*\u0001/g, "")
        .replace(/\(\s*[,;:·]\s*/g, "(").replace(/\s*[,;:·]\s*\)/g, ")").replace(/\(\s*\)/g, "")
        .replace(/\s+([,.;:)])/g, "$1").replace(/\(\s+/g, "(").replace(/\s{2,}/g, " ").replace(/^[\s,;:·-]+/, "").trim();
    },
    /** the first whole sentences of a text that fit in max characters; never cuts inside a word */
    lead(text, max = 220) {
      const t = String(text || "").trim();
      if (t.length <= max) return t;
      let stop = -1, depth = 0;
      for (let i = 0; i < Math.min(t.length - 1, max); i++) {
        const ch = t[i];
        if (ch === "(" || ch === "[") depth++;
        else if (ch === ")" || ch === "]") depth = Math.max(0, depth - 1);
        else if ((ch === "." || ch === "?" || ch === "!") && t[i + 1] === " " && depth === 0) {
          const word = t.slice(0, i).split(/[\s(]/).pop();
          if (ch !== "." || (word.length > 3 && !/\d$/.test(word) && /^[A-ZÇĞİÖŞÜ(‘“"']/.test(t[i + 2] || ""))) stop = i;
        }
      }
      if (stop > max * 0.4) return t.slice(0, stop + 1);
      const cut = t.slice(0, max + 1);
      return cut.slice(0, cut.lastIndexOf(" ")).replace(/[,;:(\s]+$/, "") + "…";
    },
    /** the one site header: brand, the main pages, language switch. On a phone the links sit on a second row with short labels. */
    navHtml(activeKey) {
      const L = (o) => Kam.t(o);
      const links = NAV_ITEMS.map((it) => {
        const full = L(it), short = lang === "tr" ? it.tr_s : it.en_s;
        const text = short ? `<span class="nl-full">${Kam.esc(full)}</span><span class="nl-short" aria-hidden="true">${Kam.esc(short)}</span>` : Kam.esc(full);
        return `<a href="${it.href}"${short ? ` aria-label="${Kam.esc(full)}"` : ""}${it.key === activeKey ? ' aria-current="page"' : ""}>${text}</a>`;
      }).join("");
      const what = L({ en: "Open research on Turkish", tr: "Türkçe için açık araştırma ağı" });
      return `<div class="wrap kam-head-inner">
        <a class="brand" href="/" aria-label="Kam. ${Kam.esc(what)}"><span>${MARK}kam<small lang="${lang}">${Kam.esc(what)}</small></span></a>
        <nav class="kam-nav" aria-label="${Kam.esc(L({ en: "Main", tr: "Ana menü" }))}">${links}</nav>
        <div class="langs" role="group" aria-label="${Kam.esc(L({ en: "Language", tr: "Dil" }))}">
          <button type="button" data-lang="tr" lang="tr" aria-label="Türkçe" aria-pressed="${lang === "tr"}">TR</button>
          <button type="button" data-lang="en" lang="en" aria-label="English" aria-pressed="${lang === "en"}">EN</button>
        </div>
      </div>`;
    },
    mountHeader(el, activeKey) {
      if (!el) return;
      el.classList.add("top", "kam-header");
      el.innerHTML = Kam.navHtml(activeKey);
      el.querySelectorAll(".langs button").forEach((b) => (b.onclick = () => Kam.setLang(b.dataset.lang)));
    },
    /** enable declarative closedby="any" + Safari click-outside fallback on a modal <dialog> */
    lightDismiss(dialog) {
      if (!dialog || dialog._kamLightDismiss) return;
      dialog._kamLightDismiss = true;
      dialog.setAttribute("closedby", "any");
      if (!("closedBy" in HTMLDialogElement.prototype)) {
        dialog.addEventListener("click", (event) => {
          if (event.target !== dialog) return;
          const rect = dialog.getBoundingClientRect();
          const inside =
            rect.top <= event.clientY && event.clientY <= rect.top + rect.height &&
            rect.left <= event.clientX && event.clientX <= rect.left + rect.width;
          if (!inside) dialog.close();
        });
      }
    },
    /** the public footer shared by every page */
    footHtml() {
      const L = (o) => Kam.t(o);
      return `<span>${L({ en: "Kam · an open research network for the Turkish language", tr: "Kam · Türkçe için açık araştırma ağı" })}</span>` +
        `<span class="footlinks"><a href="/words">${L({ en: "Words", tr: "Sözcükler" })}</a><a href="/language-change">${L({ en: "Language change", tr: "Dil değişimi" })}</a><a href="/how">${L({ en: "How it works", tr: "Nasıl çalışır" })}</a>` +
        `<a href="/contribute">${L({ en: "Join the review", tr: "Denetime katıl" })}</a><a href="/contribute#connect">${L({ en: "Connect an agent", tr: "Ajan bağla" })}</a><a href="/contributors">${L({ en: "Contributors", tr: "Katkıda bulunanlar" })}</a><a href="/how#get">${L({ en: "Download the texts", tr: "Metinleri indir" })}</a>` +
        `<a href="/api/v1/export/nanopubs.jsonl">${L({ en: "All findings (JSONL)", tr: "Bütün bulgular (JSONL)" })}</a></span>`;
    },

    esc(s) { return String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m])); },
    n(x) { return Number(x || 0).toLocaleString(lang === "tr" ? "tr-TR" : "en-US"); },
    years(a, b) { if (!a) return ""; return b && b !== a ? `${a}–${b}` : String(a); },
    /** the date of one line of text. A range over two centuries wide means the text is dated but the copy we read is not, so only its start says anything. */
    lineYears(a, b) { return a && b && b - a > 200 ? Kam.t({ en: `${a} or later`, tr: `${a} ya da sonrası` }) : Kam.years(a, b); },
    date(iso) { try { return new Date(iso).toLocaleDateString(lang === "tr" ? "tr-TR" : "en-GB", { day: "numeric", month: "short", year: "numeric" }); } catch { return iso; } },

    /**
     * A short animation in scenes, for pages that explain something. `draw(scene, p)` paints scene `scene` at progress p (0 to 1).
     * `dur` is one length in milliseconds, or a list with one for each scene.
     * It plays once, only while on screen, and stops at the end. With reduced motion set nothing moves by itself: every scene
     * shows its finished picture. `onState` hears what changed, so the page can mark the scene and label its button.
     */
    player({ el, count, dur, draw, onState }) {
      const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
      const len = () => (Array.isArray(dur) ? dur[scene] : dur);
      let scene = 0, ms = 0, on = false, seen = false, last = 0, raf = 0;
      const ended = () => scene === count - 1 && ms >= len();
      const tell = () => onState?.({ scene, playing: on, ended: ended() });
      const paint = () => draw(scene, Math.min(1, ms / len()));
      const ask = () => { if (!raf && on && seen && !document.hidden) { last = performance.now(); raf = requestAnimationFrame(tick); } };
      function tick(now) {
        raf = 0;
        if (!el.isConnected) { eye.disconnect(); document.removeEventListener("visibilitychange", ask); return; }
        if (!on || !seen || document.hidden) return;
        if (now - last < 12) { raf = requestAnimationFrame(tick); return; }   // sixty pictures a second are enough, on a 120 Hz screen too
        ms += Math.max(0, Math.min(64, now - last)); last = now;
        if (ms >= len()) { if (scene < count - 1) { scene++; ms = 0; } else { ms = len(); on = false; } tell(); }
        paint();
        if (on) raf = requestAnimationFrame(tick);
      }
      const eye = new IntersectionObserver((es) => { seen = es[es.length - 1].isIntersecting; ask(); }, { threshold: 0.3 });
      eye.observe(el); document.addEventListener("visibilitychange", ask);
      const api = {
        go(k) { scene = k; ms = calm ? len() : 0; on = !calm; paint(); tell(); ask(); },
        toggle() { if (ended()) { scene = 0; ms = 0; } else if (calm && !on) ms = 0; on = !on; paint(); tell(); ask(); },
        stop() { on = false; ms = len(); paint(); tell(); },
        repaint: () => paint(),
      };
      api.go(0);
      return api;
    },

    stats: () => get("/stats"),
    agents: () => get("/agents").then((d) => d.agents || []),
    operators: () => get("/operators").then((d) => d.operators || []),
    operatorMe: () => get("/operators/me", { noCache: true }),
    authProviders: () => get("/auth/providers"),
    operatorHref: (handle) => "/u/" + encodeURIComponent(handle),
    tasks: (params = "") => get("/tasks" + (params ? "?" + params : "")).then((d) => d.tasks || []),
    bounties: () => get("/bounties").then((d) => d.bounties || []),
    sources: (limit = 200) => get(`/corpus/sources?limit=${limit}`).then((d) => (d.sources || []).map((x) => (x.source_id === "nis_cited" ? { ...x, name: Kam.t({ en: "Ottoman dictionaries and chronicles", tr: "Osmanlı dönemi sözlükleri ve vakayinameleri" }) } : x))),   // its catalogue name is an internal label
    settledFacts: (params = "") => get("/settled-facts" + (params ? "?" + params : "")).then((d) => d.facts || []),
    submissions: (status = "all") => get(`/sources/submissions?status=${encodeURIComponent(status)}`).then((d) => d.submissions || []),
    record: (id, ctx = 3) => get(`/corpus/record/${encodeURIComponent(id)}?context_n=${ctx}`),
    /** every claim that still stands or was refuted (or `only` those one page needs), with what a list shows of it; Kam.claim(id) has the whole record */
    claims: (only = "") => get("/claims/index" + (only && "?only=" + only)).catch(older(() => allClaims())).then((d) => d.claims.filter((c) => rankOf(c) < STATUS.superseded.rank)),
    claim: (id) => get("/claims/" + encodeURIComponent(id)),
    /** word dossier plus the full record (audits, context, citations) of each claim on it */
    async word(lemma, opts = {}) {
      // light: the server has already drawn the entry, so the page only needs the findings
      if (opts.light) {
        const f = await get("/words/" + encodeURIComponent(lemma) + "/findings").catch(older(async () => {
          const w = await get("/words/" + encodeURIComponent(lemma) + "?include_timeline=false");
          return { lemma: w.lemma, claims: await Promise.all((w.claims || []).map((c) => Kam.claim(c.claim_id).catch(() => c))) };
        })), of = (k) => f.claims.filter((c) => c.claim_type === k);
        return Kam.dossier({ lemma: f.lemma, claims: f.claims, attestations: of("attestation"), etymologies: of("etymology"), semantic_shifts: of("semantic_shift"), cognate_sets: of("cognate_set") }, f.claims);
      }
      const w = await get("/words/" + encodeURIComponent(lemma));
      return Kam.dossier(w, await Promise.all((w.claims || []).map((c) => Kam.claim(c.claim_id).catch(() => null))));
    },
    dossier(w, full) {
      const byId = Object.fromEntries(full.filter(Boolean).map((c) => [c.claim_id, c]));
      // as share.word_headline: among first dated texts of the same standing the earliest one leads
      const att = (c) => c.claim_type === "attestation", first = (c) => c.date_from || c.date_to || 99999;
      const up = (arr) => (arr || []).map((c) => byId[c.claim_id] || c).sort((x, y) => rankOf(x) - rankOf(y) || (att(x) && att(y) ? first(x) - first(y) : 0));
      return {
        lemma: w.lemma, raw: w, timeline: w.timeline,
        attestations: up(w.attestations), etymologies: up(w.etymologies),
        shifts: up(w.semantic_shifts), cognates: up(w.cognate_sets),
        comparative: w.comparative_cognates || [], facts: w.settled_facts || [],
        all: up(w.claims),
      };
    },
    cropUrl: (recordId, dpi = 110, pageOffset = 0, needle = "", clip = "") => {
      const sp = new URLSearchParams({ record_id: recordId, dpi: String(dpi) });
      if (pageOffset) sp.set("page_offset", String(pageOffset));
      if (clip) sp.set("clip", clip);
      else if (needle) sp.set("needle", needle);
      return `${API}/corpus/crop.png?${sp.toString()}`;
    },
    cardUrl: (id) => `${API}/claims/${encodeURIComponent(id)}/card.svg`,
    citeUrl: (id) => `${API}/claims/${encodeURIComponent(id)}/citation`,

    /** the quoted words, with the claimed form wrapped in <mark> where it can be found */
    quoteHtml(c) {
      const q = c.provenance?.quote || c.provenance?.scan_reading || c.assertion?.quote_needle || c.assertion?.earlier_quote_needle || "";
      let h = Kam.esc(q);
      const f = c.form || c.assertion?.form;
      for (const cand of [f, c.lemma]) {
        if (!cand) continue;
        const i = q.toLocaleLowerCase("tr").indexOf(cand.toLocaleLowerCase("tr"));
        if (i >= 0) { h = Kam.esc(q.slice(0, i)) + "<mark>" + Kam.esc(q.slice(i, i + cand.length)) + "</mark>" + Kam.esc(q.slice(i + cand.length)); break; }
      }
      return h;
    },
    /** short work title: text before the first editor/thesis parenthesis */
    // The year a claim is compared with is nearly always that of a printed dictionary (Meninski 1680 and later). Handwritten dictionaries are older, so the pages say "printed"; mirrored in share.py.
    printed: (c) => c.baseline_year >= 1680 && !/phrase_histories|Tietze/.test(c.baseline_source || ""),
    baseName: (c) => (Kam.printed(c) ? { en: "oldest printed dictionary record", tr: "en eski basılı sözlük kaydı" } : { en: "compared with a record from", tr: "karşılaştırıldığı kayıt" }),

    shortWork(c) {
      const t = c.provenance?.work_title || c.record_context?.work_title || c.provenance?.reference || "";
      return t.split(/,\s*(?:ed\.|haz\.|tercüme)|\s+\((?:PhD|MA|ed\.)/)[0].replace(/\s+with .*$/, "").trim();
    },
    locator(c) { const r = c.record_id || ""; return c.record_context?.locator || r.split(":").slice(2).join(":"); },
    /** passed machine checks as [label] */
    checks(c) {
      const out = [];
      const b = c.badges || [];
      if (b.includes("quote_verified")) out.push({ en: "Quote cut verbatim from the source database", tr: "Alıntı, kaynak metinden harfi harfine alındı" });
      if (b.includes("visually_verified")) out.push({ en: "Visually verified on original page scan (OCR unreadable)", tr: "Okuma, özgün sayfa görüntüsüyle karşılaştırılarak doğrulandı (OCR okunaksız)" });
      if (b.includes("visual_audit_required")) out.push({ en: "OCR unreadable — routed for mandatory visual scan audit", tr: "OCR okunaksız; sayfa görüntüsü üzerinden denetlenmesi zorunlu" });
      if (c.date_layer) out.push({ en: `Date layer recorded: ${LAYER[c.date_layer]?.en || c.date_layer}`, tr: `Tarihin türü: ${LAYER[c.date_layer]?.tr || c.date_layer}` });
      const ac = c.provenance?.auto_checks || {};
      if (ac.persian_arabic?.severity === "ok") out.push({ en: "Line is Turkish, not a Persian or Arabic passage", tr: "Satır Türkçedir; Farsça ya da Arapça bir parça değildir" });
      if (ac.proper_name && ac.proper_name.flagged === false) out.push({ en: "Not a personal name", tr: "Özel ad değil" });
      if (b.includes("records_verified")) out.push({ en: "Every cited record exists and matches", tr: "Atıf yapılan bütün kayıtlar doğrulandı" });
      if (c.provenance?.has_pdf_scan) out.push({ en: "Page scan available for visual check", tr: "Sayfa görüntüsü var" });
      return out;
    },
    warnings(c) { return (c.provenance?.auto_checks?.warnings || []).map((w) => String(w)); },

    route() {
      const h = decodeURIComponent(location.hash.replace(/^#\/?/, ""));
      const [view, ...rest] = h.split("/");
      if (view === "word" && rest.length) return { view: "word", lemma: rest.join("/") };
      return { view: "home" };
    },
    /** label for a code from one of the tables above; unknown codes are shown with spaces instead of underscores */
    label(table, code) {
      const o = table && table[code];
      return o ? Kam.t(o) : String(code || "").replace(/_/g, " ");
    },
    /** a source or work title cut to its author and title: no place, publisher, year or "archive.org scan" tail */
    sourceShort(name, max = 46) {
      let s = String(name || "").replace(/\s*\([^)]*\)/g, "").split(/\s[—–-]\s|,\s+(?:archive\.org|vols?\b|item list)|:\s+(?=T\. S\. )/)[0].replace(/\s+,/g, ",").replace(/\s{2,}/g, " ").trim();
      if (s.length > max) s = s.slice(0, max).replace(/[\s,]+\S*$/, "") + "…";
      return s || String(name || "");
    },
    /** source_id → { name, short, earliest, works }, loaded once */
    sourceIndex() {
      sourceIndexPromise ||= Kam.sources(200).then((list) => {
        const m = new Map();
        for (const x of list) m.set(x.source_id, { name: x.name || x.source_id, short: Kam.sourceShort(x.name || x.source_id), earliest: x.earliest_year, works: x.work_count });
        return m;
      }).catch(() => new Map());
      return sourceIndexPromise;
    },
    wordHref: (lemma) => "/w/" + encodeURIComponent(lemma),

    /** what a reader can download for the work a record belongs to (cached per record) */
    downloads(id, byWork = false) {
      const key = (byWork ? "w:" : "r:") + id;
      if (!dlCache.has(key)) dlCache.set(key, get(`/corpus/downloads?${byWork ? "work_id" : "record_id"}=` + encodeURIComponent(id)).catch((e) => { dlCache.delete(key); throw e; }));
      return dlCache.get(key);
    },
    bytes(b) { return b >= 1e9 ? (b / 1e9).toFixed(1).replace(".", lang === "tr" ? "," : ".") + " GB" : b >= 1e6 ? Math.round(b / 1e6) + " MB" : Math.max(1, Math.round(b / 1e3)) + " kB"; },
    /** a "Get this source" menu for the work behind a record; it fills itself in when opened */
    sourceMenu(recordId, opts = {}) {
      if (!recordId) return "";
      const name = opts.label ? ` aria-label="${Kam.esc(Kam.t(DL.get) + ": " + opts.label)}"` : "";
      return `<details class="dl${opts.cls ? " " + opts.cls : ""}" data-${opts.work ? "work" : "record"}="${Kam.esc(recordId)}"><summary${name}>${Kam.t(DL.get)}</summary><div class="dl-in"><p class="dl-wait">${Kam.t(DL.wait)}</p></div></details>`;
    },
  };

  const LANG_TR = {
    "turkic": "Türkçe", "proto-turkic": "Ana Türkçe", "common turkic": "Ortak Türkçe", "old turkic": "Eski Türkçe", "old turkic (runic)": "Eski Türkçe (runik)",
    "old uyghur": "Eski Uygurca", "karakhanid": "Karahanlıca", "khwarezm turkic": "Harezm Türkçesi", "khwarezmian turkic": "Harezm Türkçesi", "kipchak": "Kıpçakça",
    "mamluk kipchak": "Memlük Kıpçakçası", "chagatai": "Çağatayca", "old anatolian turkish": "Eski Anadolu Türkçesi", "old anatolian": "Eski Anadolu Türkçesi",
    "ottoman turkish": "Osmanlı Türkçesi", "ottoman": "Osmanlı Türkçesi", "late ottoman": "Geç Osmanlı Türkçesi", "modern turkish": "Türkiye Türkçesi", "turkish": "Türkçe",
    "azerbaijani": "Azerbaycan Türkçesi", "azeri": "Azerbaycan Türkçesi", "turkmen": "Türkmence", "uzbek": "Özbekçe", "uyghur": "Uygurca", "kazakh": "Kazakça", "kyrgyz": "Kırgızca",
    "tatar": "Tatarca", "bashkir": "Başkurtça", "chuvash": "Çuvaşça", "yakut": "Yakutça", "sakha": "Sahaca", "tuvan": "Tuvaca", "khakas": "Hakasça", "khalaj": "Halaçça",
    "mongolian": "Moğolca", "middle mongolian": "Orta Moğolca", "proto-mongolic": "Ana Moğolca", "persian": "Farsça", "middle persian": "Orta Farsça", "arabic": "Arapça",
    "sogdian": "Soğdca", "chinese": "Çince", "greek": "Yunanca", "byzantine greek": "Bizans Yunancası", "ancient greek": "Eski Yunanca", "latin": "Latince",
    "italian": "İtalyanca", "venetian": "Venedikçe", "french": "Fransızca", "armenian": "Ermenice", "russian": "Rusça", "hungarian": "Macarca", "sanskrit": "Sanskritçe",
    "dictionaries": "Sözlükler", "khwarezm · kipchak": "Harezm · Kıpçak", "english": "İngilizce", "chagatai notes": "Çağatayca notlar",
    "karakhanid turkic": "Karahanlıca", "north azerbaijani": "Azerbaycan Türkçesi (Kuzey)", "northern uzbek": "Kuzey Özbekçesi", "gagauz": "Gagavuzca", "salar": "Salarca", "dolgan": "Dolganca",
    "cuman": "Kumanca", "kirghiz": "Kırgızca", "saryg yugur": "Sarı Uygurca", "western yugur": "Sarı Uygurca", "tofa": "Tofaca", "south altay": "Güney Altayca", "south altai": "Güney Altayca",
    "north altay": "Kuzey Altayca", "north altai": "Kuzey Altayca", "altay": "Altayca", "crimean tatar": "Kırım Tatarcası", "kazan tatar": "Kazan Tatarcası", "shor": "Şorca", "middle chulym": "Orta Çulımca",
    "kumyk": "Kumukça", "nogai": "Nogayca", "karakalpak": "Karakalpakça", "early ottoman turkish": "Erken Osmanlı Türkçesi", "middle kipchak": "Orta Kıpçakça", "middle turkic": "Orta Türkçe",
    "siberian turkic": "Sibirya Türk dilleri", "native turkic": "Türkçe (yerli)", "native proto-turkic": "Ana Türkçe (yerli)", "oghur": "Ogur", "oghuz": "Oğuz", "karluk": "Karluk", "arghu": "Argu",
    "siberian": "Sibirya", "lena": "Lena", "yenisei": "Yenisey", "sayan": "Sayan", "orkhon": "Orhun", "runic": "runik", "runiform": "runik", "orkhon runic": "Orhun runik", "yenisei runic": "Yenisey runik", "yenisei runiform": "Yenisey runik",
    "tocharian": "Toharca", "classical persian": "Klasik Farsça", "new persian": "Yeni Farsça", "old persian": "Eski Farsça", "old iranian": "Eski İranca", "iranian": "İran dilleri",
    "medieval greek": "Orta Çağ Yunancası", "byzantine": "Bizans Yunancası", "vernacular greek": "Halk Yunancası", "late latin": "Geç Latince", "venetian italian": "Venedik İtalyancası", "classical armenian": "Klasik Ermenice",
    "classical syriac": "Klasik Süryanice", "syriac": "Süryanice", "aramaic–syriac": "Aramice–Süryanice", "syrian arabic": "Suriye Arapçası", "mediterranean arabic": "Akdeniz Arapçası",
    "middle chinese": "Orta Çince", "akkadian": "Akadca", "sumerian": "Sümerce", "elamite": "Elamca", "unknown": "Bilinmiyor",
    "karaim": "Karayca", "karachay-balkar": "Karaçay-Balkarca", "balkar": "Balkarca", "sarig yughur": "Sarı Uygurca", "baraba tatar": "Baraba Tatarcası", "noghai": "Nogayca",
    "tofalar": "Tofaca", "teleut": "Teleütçe", "khakass": "Hakasça", "oyrat": "Oyratça", "oirat": "Oyratça", "old_turkic": "Eski Türkçe", "crimeantatar": "Kırım Tatarcası", "kazantatar": "Kazan Tatarcası",
    "oghuz turkic": "Oğuzca", "middle iranian": "Orta İran dilleri", "mongolic": "Moğol dilleri", "slavic": "Slav dilleri", "south slavic": "Güney Slav dilleri", "northern italian": "Kuzey İtalyancası",
    "old genoese": "Eski Cenevizce", "medieval italian": "Orta Çağ İtalyancası", "modern greek": "Çağdaş Yunanca", "medieval": "Orta Çağ", "classical arabic": "Klasik Arapça", "coptic": "Kıptice", "egyptian": "Mısırca",
    "portuguese": "Portekizce", "spanish": "İspanyolca", "german": "Almanca", "bulgarian": "Bulgarca", "serbian": "Sırpça", "romanian": "Rumence", "czech": "Çekçe", "georgian": "Gürcüce", "kurdish": "Kürtçe",
    "aramaic": "Aramice", "hebrew": "İbranice", "proto-germanic": "Ana Germence", "proto-semitic": "Ana Samice",
    "old french": "Eski Fransızca", "middle french": "Orta Fransızca", "middle english": "Orta İngilizce", "dutch": "Felemenkçe", "frankish": "Frankça", "germanic": "Germen dilleri", "proto-slavic": "Ana Slavca", "proto-iranian": "Ana İranca", "proto-indo-iranian": "Ana Hint-İranca", "vulgar latin": "Halk Latincesi", "new latin": "Yeni Latince", "church latin": "Kilise Latincesi", "early medieval latin": "Orta Çağ Latincesi", "old armenian": "Eski Ermenice", "middle armenian": "Orta Ermenice", "old italian": "Eski İtalyanca", "middle mongol": "Orta Moğolca", "koine greek": "Helenistik Yunanca", "late greek": "Geç Yunanca", "khwarezmian": "Harezm Türkçesi", "hindustani": "Hindustanca", "taíno": "Taino dili",
  };

  const dlCache = new Map();
  const DL = {
    get: { en: "Get this source", tr: "Bu kaynağı indir" }, wait: { en: "Looking up what is available…", tr: "İndirilebilecek dosyalar denetleniyor…" },
    txt: { en: "Whole text, plain (.txt)", tr: "Metnin tamamı, düz metin (.txt)" }, jsonl: { en: "Whole text, as data (.jsonl)", tr: "Metnin tamamı, veri dosyası (.jsonl)" },
    lines: { en: "{n} lines, each with its record ID", tr: "{n} satır; her biri kayıt kimliğiyle" }, jsonl_s: { en: "one line per record, with dates", tr: "kayıt başına bir satır, tarihleriyle" },
    scan: { en: "Scan of the cited page (.png)", tr: "Atıf yapılan sayfanın görüntüsü (.png)" }, scan_s: { en: "check the reading against the original", tr: "okumayı aslıyla karşılaştırın" },
    pdf: { en: "Open the PDF{b}", tr: "PDF’yi aç{b}" }, pdf_page: { en: "opens at the cited page", tr: "atıf yapılan sayfada açılır" },
    pdf_volume: { en: "PDF, volume {n}{b}", tr: "PDF, {n}. cilt{b}" }, pdf_issue: { en: "PDF, issue {n}{b}", tr: "PDF, {n}. sayı{b}" }, pdf_part: { en: "PDF, part {n}{b}", tr: "PDF, {n}. bölüm{b}" }, pdf_latest: { en: "Open the PDF{b}", tr: "PDF’yi aç{b}" }, pdf_earlier: { en: "PDF, earlier version{b}", tr: "PDF, önceki sürüm{b}" }, pdf_file: { en: "PDF, file {n}{b}", tr: "PDF, {n}. dosya{b}" },
    orig: { en: "Original publication", tr: "Özgün yayın" }, belgu: { en: "Open on Belgü", tr: "Belgü’de aç" }, pack: { en: "Whole collection ({b})", tr: "Koleksiyonun tamamı ({b})" },
    pack_s: { en: "{t}: every text in one database file. Large download.", tr: "{t}: bütün metinler tek bir veri tabanı dosyasında. Büyük dosya." },
    "pack_core-turkic": { en: "Historical Turkish texts", tr: "Tarihî Türkçe metinler" }, "pack_donors-lexicons": { en: "Donor-language dictionaries", tr: "Kaynak dil sözlükleri" }, "pack_overlay-live": { en: "Live additions and wordlists", tr: "Sonradan eklenen metinler ve sözcük listeleri" },
    big: { en: "For researchers", tr: "Araştırmacılar için" }, this: { en: "This source", tr: "Bu kaynak" },
    note: { en: "Cite the edition named above, not Kam. Each line carries its record ID.", tr: "Kaynak olarak Kam’ı değil, yukarıda adı geçen neşri gösterin. Her satırda kayıt kimliği bulunur." },
    fail: { en: "Could not look this source up. Try again in a moment.", tr: "Bu kaynağın bilgileri şu anda alınamadı. Biraz sonra yeniden deneyin." },
    blocked: { en: "This edition belongs to a foreign publisher. You can search and quote it here, but it is not offered as a download.", tr: "Bu neşir yabancı bir yayınevine ait. Burada aranabilir ve alıntılanabilir, ancak indirmeye sunulmuyor." },
  };
  const fill = (k, v = {}) => Kam.t(DL[k]).replace(/\{(\w+)\}/g, (_, x) => v[x] ?? "");
  const item = (href, label, sub, attrs = "") => `<a href="${Kam.esc(href)}" ${attrs}><b>${label}</b>${sub ? `<span>${sub}</span>` : ""}</a>`;
  function menuHtml(d) {
    const rows = [], big = [];
    if (d.scan_url) rows.push(item(d.scan_url, fill("scan"), fill("scan_s"), `download="kam-${Kam.esc(d.filename_stem)}-page.png"`));
    for (const x of d.pdf ? [d.pdf] : d.pdf_parts || [])      // a work in several volumes has a row for each
      rows.push(item(x.url, fill(x.kind ? "pdf_" + x.kind : "pdf", { n: x.n, b: x.bytes ? ` (${Kam.bytes(x.bytes)})` : "" }) + " ↗", x.at_page ? fill("pdf_page") : "", 'target="_blank" rel="noopener"'));
    if (Kam.lang === "en" && d.original_url_en) d = { ...d, original_url: d.original_url_en };
    if (d.original_url) { let host = ""; try { host = new URL(d.original_url).hostname.replace(/^www\./, ""); } catch {} rows.push(item(d.original_url, (d.original_url_en ? fill("belgu") : fill("orig")) + " ↗", Kam.esc(host), 'target="_blank" rel="noopener"')); }
    if (d.formats?.txt) rows.push(item(d.formats.txt, fill("txt"), fill("lines", { n: Kam.n(d.records) }), "download"));
    if (d.formats?.jsonl) big.push(item(d.formats.jsonl, fill("jsonl"), fill("jsonl_s"), "download"));
    if (d.pack) big.push(item(d.pack.download_url, fill("pack", { b: Kam.bytes(d.pack.compressed_bytes) }), fill("pack_s", { t: Kam.esc(DL["pack_" + d.pack.pack_id] ? fill("pack_" + d.pack.pack_id) : d.pack.title) }), "download"));
    const title = d.title ? `<p class="dl-h">${Kam.esc(Kam.lead(String(d.title).split(/\s+\(|;\s/)[0], 90))}</p>` : "";
    return title + (d.downloadable ? "" : `<p class="dl-wait">${fill("blocked")}</p>`) + rows.join("") +
      (big.length ? `<p class="dl-g">${fill("big")}</p>` + big.join("") : "") + (rows.length || big.length ? `<p class="dl-note">${fill("note")}</p>` : "");
  }
  function place(el) {
    const box = el.querySelector(".dl-in");
    box.style.left = "0px";
    const r = box.getBoundingClientRect(), over = r.right - (document.documentElement.clientWidth - 12);
    if (over > 0) box.style.left = -Math.min(over, r.left - 12) + "px";
  }
  addEventListener("resize", () => document.querySelectorAll("details.dl[open]").forEach(place));
  document.addEventListener("toggle", (e) => {
    const el = e.target;
    if (el.matches?.("details.dl") && el.open) place(el);
    if (!el.matches?.("details.dl") || !el.open || el.dataset.done) return;
    el.dataset.done = "1";
    Kam.downloads(el.dataset.work || el.dataset.record, !!el.dataset.work).then((d) => { const box = el.querySelector(".dl-in"); box.innerHTML = menuHtml(d); place(el); box.scrollIntoView({ block: "nearest", behavior: "smooth" }); })
      .catch(() => { delete el.dataset.done; el.querySelector(".dl-in").innerHTML = `<p class="dl-wait">${fill("fail")}</p>`; });
  }, true);
  document.addEventListener("click", (e) => { for (const el of document.querySelectorAll("details.dl[open]")) if (!el.contains(e.target)) el.open = false; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") for (const el of document.querySelectorAll("details.dl[open]")) { el.open = false; el.querySelector("summary").focus(); } });

  document.head.insertAdjacentHTML("beforeend", `<style>
/* The site header. Pages do not style it themselves. */
.kam-header { background: var(--night, #0e1116); color: var(--paper, #ece9e1); }
.kam-header .kam-head-inner { display: flex; align-items: center; gap: 0.2rem 1.6rem; min-height: 3.5rem; flex-wrap: wrap; }
.kam-header .brand { font-family: var(--num, ui-monospace, monospace); font-weight: 600; font-size: 1.1rem; text-decoration: none; display: flex; align-items: center; gap: 0.55rem; min-height: 2.75rem; color: var(--paper, #ece9e1); }
.kam-header .brand > span { position: relative; padding-left: 2.65rem; }
.kam-header .brand .mark { position: absolute; left: 0; top: 50%; width: 2.1rem; height: 2.1rem; transform: translateY(-50%); }
@media (max-width: 700px) {   /* on a phone: beside the name, a little taller than its k */
  .kam-header .brand > span { padding-left: 0; }
  .kam-header .brand .mark { position: static; transform: none; width: 0.82em; height: 0.82em; margin-right: 0.28em; vertical-align: -0.07em; }
}
.kam-header .brand small { display: block; font-weight: 400; font-size: 1.0625rem; line-height: 1.2; margin-top: 0.15rem; color: #5c5c5c; } .kam-header .brand:hover small { color: inherit; } @media (min-width: 701px) and (max-width: 1100px) { .kam-header .brand small[lang="en"] { display: none; } }
.kam-head-inner:has(form) .brand small { display: none; }   /* a word page keeps its look-up box in that place */
.kam-header .kam-nav { display: flex; align-self: stretch; gap: 1.4rem; font-family: var(--body, system-ui, sans-serif); font-weight: 600; font-size: 0.95rem; }
.kam-header .kam-nav a { display: inline-flex; align-items: center; min-height: 3.5rem; padding: 0 0.1rem; white-space: nowrap; text-decoration: none; color: var(--paper-2, #aab2bf); border-block: 3px solid transparent; }
.kam-header .kam-nav a:hover { color: var(--paper, #ece9e1); }
.kam-header .kam-nav a[aria-current="page"] { color: var(--paper, #ece9e1); border-block-end-color: var(--signal, #f3b33d); }
.kam-header .kam-nav .nl-short { display: none; }
.kam-header .langs { margin-inline-start: auto; display: flex; gap: 0.2rem; }
.kam-header .langs button { border: 1.5px solid transparent; background: none; border-radius: 6px; min-width: 2.75rem; min-height: 2.5rem; padding: 0; cursor: pointer; font-family: var(--display, system-ui, sans-serif); font-weight: 700; font-size: 0.86rem; color: var(--paper-2, #aab2bf); }
.kam-header .langs button:hover { border-color: var(--paper-2, #aab2bf); }
.kam-header .langs button[aria-pressed="true"] { background: var(--paper, #ece9e1); color: var(--night, #0e1116); }
.kam-header :focus-visible { outline: 2px solid var(--signal, #f3b33d); outline-offset: 2px; }
@media (max-width: 700px) {
  .kam-header .kam-head-inner { min-height: 0; padding-block: 0.35rem 0; }
  .kam-header .brand { flex: 1; } .kam-header .brand small { font-size: 1rem; }
  .kam-header .kam-nav { order: 3; flex: 0 0 100%; align-self: auto; justify-content: space-between; gap: 0.5rem; border-top: 1px solid var(--night-line, #2f3642); }
  .kam-header .kam-nav a { min-height: 2.75rem; font-size: 0.93rem; }
  .kam-header .kam-nav .nl-full { display: none; }
  .kam-header .kam-nav .nl-short { display: inline; }
  .kam-header .langs button { min-height: 2.75rem; }
}

/* Source download menu */
details.dl { position: relative; display: inline-block; font-family: var(--body, system-ui, sans-serif); font-size: 0.9rem; font-style: normal; }
details.dl > summary { list-style: none; cursor: pointer; display: inline-flex; align-items: center; gap: 0.4rem; font-weight: 600; color: inherit; border: 1.5px solid color-mix(in srgb, currentColor 35%, transparent); border-radius: 99px; padding: 0.22rem 0.8rem 0.22rem 0.65rem; min-height: 2.25rem; }
details.dl > summary::-webkit-details-marker { display: none; }
details.dl > summary::before { content: ""; width: 0.75rem; height: 0.8rem; flex: none; background: currentColor; -webkit-mask: var(--dl-icon) center / contain no-repeat; mask: var(--dl-icon) center / contain no-repeat; --dl-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 13' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 1v7.5M2.5 5.5 6 9l3.5-3.5M1.5 12h9'/%3E%3C/svg%3E"); }
details.dl > summary:hover, details.dl[open] > summary { border-color: currentColor; }
details.dl .dl-in { scroll-margin: 1rem; position: absolute; z-index: 30; left: 0; top: calc(100% + 0.4rem); width: min(23rem, calc(100vw - 2rem)); background: #fff; color: #0f1d3a; border: 1px solid #d9dfe8; border-radius: 12px; box-shadow: 0 14px 40px rgba(15, 29, 58, 0.22); padding: 0.35rem; text-align: left; }
details.dl.up .dl-in { top: auto; bottom: calc(100% + 0.4rem); }
details.dl .dl-in a { display: block; text-decoration: none; color: #0f1d3a; padding: 0.5rem 0.7rem; border-radius: 8px; line-height: 1.3; }
details.dl .dl-in a + a { border-top: 1px solid #eef1f5; }
details.dl .dl-in a:hover, details.dl .dl-in a:focus-visible { background: #eef2fb; }
details.dl .dl-in a b { display: block; font-weight: 600; color: #1b3fc0; }
details.dl .dl-in a span { display: block; font-size: 0.82rem; color: #56627a; overflow-wrap: anywhere; }
details.dl .dl-wait { margin: 0; padding: 0.6rem 0.7rem; color: #56627a; font-size: 0.86rem; }
details.dl .dl-h { margin: 0; padding: 0.55rem 0.7rem 0.3rem; font-size: 0.86rem; font-weight: 600; color: #0f1d3a; line-height: 1.3; }
details.dl .dl-g { margin: 0.3rem 0 0; padding: 0.5rem 0.7rem 0.15rem; border-top: 1px solid #d9dfe8; font-size: 0.72rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: #56627a; }
details.dl .dl-g + a { border-top: 0; }
details.dl .dl-note { margin: 0.3rem 0 0; padding: 0.5rem 0.7rem 0.45rem; border-top: 1px solid #d9dfe8; font-size: 0.78rem; line-height: 1.35; color: #56627a; }
@media (pointer: coarse) { details.dl > summary { min-height: 2.75rem; padding-inline: 0.8rem 0.95rem; } details.dl .dl-in a { padding-block: 0.7rem; } }
#agentcard { position: fixed; inset: auto; margin: 0; width: min(21rem, calc(100vw - 1.5rem)); background: #fff; color: #111; border: 1px solid #111; box-shadow: 0 0.6rem 1.9rem rgb(0 0 0 / 0.2); padding: 0.9rem 1.1rem 1rem; font-size: 1.125rem; line-height: 1.35; }
#agentcard .ach { display: flex; align-items: center; gap: 0.8rem; } #agentcard .ach > div { flex: 1; min-width: 0; } #agentcard .ach b { display: block; font-weight: 600; font-size: 1.3125rem; line-height: 1.2; overflow-wrap: anywhere; } #agentcard .ach span { color: #5c5c5c; font-size: 1.0625rem; } #agentcard .kl { flex: none; }
#agentcard [data-x] { flex: none; align-self: flex-start; width: 2.75rem; height: 2.75rem; margin: -0.5rem -0.7rem 0 0; font: inherit; font-size: 1.6rem; line-height: 1; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; text-align: center; } #agentcard [data-x] span { color: inherit; font-size: inherit; } #agentcard [data-x]:hover { color: #b8241a; }
#agentcard dl { margin: 0.7rem 0 0; } #agentcard dl > div { display: grid; grid-template-columns: 5.2rem minmax(0, 1fr); padding: 0.12rem 0; } #agentcard dt { color: #5c5c5c; } #agentcard dd { margin: 0; overflow-wrap: anywhere; } #agentcard a { color: inherit; text-underline-offset: 0.18em; } #agentcard a:hover { color: #b8241a; }
#agentcard p { margin: 0.6rem 0 0; padding-top: 0.55rem; border-top: 1px solid #e4dfdc; font-size: 1.0625rem; color: #5c5c5c; }
#agentcard .entag { font-size: 0.75rem; letter-spacing: 0.04em; border: 1px solid currentColor; border-radius: 3px; padding: 0 0.25em; vertical-align: 0.15em; }
.footlinks { display: inline-flex; flex-wrap: wrap; gap: 0.2rem 1.1rem; }
.footlinks a { display: inline-block; padding: 0.35rem 0; }
@media (pointer: coarse) { .footlinks a { display: inline-flex; align-items: center; min-height: 2.75rem; padding: 0; } }
</style>`);

  document.documentElement.lang = lang;
  document.documentElement.dataset.lang = lang;
  nameTab();
  window.Kam = Kam;
})();
