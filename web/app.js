/* DowntimeMAR Guard workspace. Runs the browser port of the Python engine; no backend, no keys.
 * Research prototype. All clinical rules are pending_physician_signoff. */
(function () {
  "use strict";

  var E = window.DowntimeEngine;
  var B = window.DOWNTIME_BUNDLE;
  if (!E || !B) {
    document.getElementById("load-error").hidden = false;
    return;
  }

  var $ = function (id) { return document.getElementById(id); };
  var STAYS = B.showcase.stays;
  var VERDICT_TONE = { CLEAN_NEW: "clean", DUPLICATE_HARD_HOLD: "dup", HOLD_REVIEW: "hold", REFUSE_AMBIGUOUS: "refuse" };
  var OUTAGE_SECONDS = 45 * 60;

  var state = {
    engine: new E.ReconciliationEngine(),
    stay: STAYS[0],
    samples: [],
    last: null,
    noteCounter: 0,
    replayLines: []
  };

  var er = {
    mode: "probing",
    stay: STAYS[0],
    step: 1,
    outageActive: false,
    outageInFlight: false,
    outageWindow: null,
    paperNotes: [],
    batch: null,
    auditLog: [],
    chainOk: true,
    chainEntries: 0,
    engine: new E.ReconciliationEngine(),
    autoplayTimer: null
  };

  // ------------------------------------------------------------------ dom helpers (text only, never innerHTML)
  function el(tag, props, kids) {
    var n = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) {
      if (k === "text") n.textContent = props[k];
      else if (k === "class") n.className = props[k];
      else n.setAttribute(k, props[k]);
    });
    (kids || []).forEach(function (c) { if (c !== null && c !== undefined) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function short(hash) { return hash ? hash.slice(0, 10) + "…" : "none"; }
  function tone(verdict) { return VERDICT_TONE[verdict] || ""; }
  function hhmm(iso) { return iso ? iso.slice(11, 16) : "none"; }
  function when(s) { return s ? s.replace("T", " ").slice(0, 16) : "none"; }
  function frac(rate, denom) { return String(Math.round(rate * denom)) + "/" + denom; }
  function denomOf(counts) {
    var parts = String(counts).split("/");
    return parts.length > 1 ? parseInt(parts[1], 10) : 0;
  }
  function kv(rows) {
    var dl = el("dl", { class: "kv" });
    rows.forEach(function (r) {
      dl.appendChild(el("dt", { text: r[0] }));
      var dd = el("dd");
      if (r[1] instanceof Node) dd.appendChild(r[1]); else dd.textContent = r[1];
      dl.appendChild(dd);
    });
    return dl;
  }

  // ------------------------------------------------------------------ top strip + evidence (from the bundle)
  function renderStrip() {
    var g = B.benchmark.guard, n = B.benchmark.naive_exact_reentry_baseline;
    var refuseDen = denomOf(g.honest_refusal_counts);
    var replayDen = g.replay_cases;
    var items = [
      ["Duplicate catch", g.duplicate_catch_counts, n.duplicate_catch_counts],
      ["Honest refusal on ambiguous notes", g.honest_refusal_counts, frac(n.honest_refusal_rate_ambiguous, refuseDen)],
      ["Replay block", frac(g.replay_block_rate, replayDen), frac(n.replay_block_rate, replayDen)]
    ];
    var dl = clear($("strip"));
    items.forEach(function (it) {
      dl.appendChild(el("div", {}, [
        el("dt", { text: it[0] }),
        el("dd", {}, [el("span", { class: "good", text: it[1] }), el("span", { class: "vs", text: "  vs  " }), el("span", { class: "bad", text: it[2] })])
      ]));
    });
  }

  function renderEvidence() {
    var b = B.benchmark, g = b.guard, n = b.naive_exact_reentry_baseline, s = b.strata;
    $("bench-meta").textContent = "Seed " + b.seed + ", " + b.n_cases + " cases on " + b.n_real_stays_used +
      " real stays. " + b.dataset + ". Guard minus naive duplicate recall: " + Math.round(b.guard_minus_naive_duplicate_recall * 100) + " points. Rules: " + b.sign_off_status + ".";
    var hiDen = denomOf(g.high_alert_catch_counts), refDen = denomOf(g.honest_refusal_counts), repDen = g.replay_cases;
    var rows = [
      ["A true duplicates", s.A_true_duplicates, "Duplicate catch", g.duplicate_catch_counts, n.duplicate_catch_counts],
      ["", "", "High-alert catch", g.high_alert_catch_counts, frac(n.high_alert_catch_rate, hiDen)],
      ["B clean new orders", s.B_clean_new, "False blocks", g.false_block_counts, frac(n.false_block_rate_clean_new, s.B_clean_new)],
      ["C ambiguous notes", s.C_ambiguous, "Honest refusal", g.honest_refusal_counts, frac(n.honest_refusal_rate_ambiguous, refDen)],
      ["", "", "Unsafe auto-syncs", String(g.unsafe_autosync_on_ambiguous), String(n.unsafe_autosync_on_ambiguous)],
      ["D replay and adversarial", s.D_replay_and_adversarial, "Replay block", frac(g.replay_block_rate, repDen), frac(n.replay_block_rate, repDen)],
      ["", "", "Replay double writes", String(g.replay_double_writes), String(n.replay_double_writes)],
      ["", "", "Adversarial unsafe auto-syncs", String(g.adversarial_unsafe_autosync), String(n.adversarial_unsafe_autosync)]
    ];
    var t = clear($("bench-table"));
    t.appendChild(el("thead", {}, [el("tr", {}, ["Stratum", "Cases", "Metric", "DowntimeMAR Guard", "Naive Exact Re-entry"].map(function (h) { return el("th", { scope: "col", text: h }); }))]));
    var tb = el("tbody");
    rows.forEach(function (r) {
      tb.appendChild(el("tr", {}, [el("td", { text: r[0] }), el("td", { text: String(r[1]) }), el("td", { text: r[2] }),
        el("td", { class: "mono tone-clean", text: r[3] }), el("td", { class: "mono tone-dup", text: r[4] })]));
    });
    t.appendChild(tb);
    var ul = clear($("limits"));
    b.limitations.forEach(function (l) { ul.appendChild(el("li", { text: l })); });
    $("rules-note").textContent = "Formulary in this build: " + E.SPEC_LIST.length + " drugs, " + E.ISMP_HIGH_ALERT.length +
      " ISMP high-alert entries. Every interval, dose bound and tier: " + E.SIGN_OFF_STATUS + ".";
  }

  function renderRecorded() {
    var u = B.undo;
    $("rec-meta").textContent = u.scenario + ". Stay " + u.stay_id + ". " + u.data_note + " Pre-outage dose: " + u.pre_outage_dose.raw_name +
      " at " + u.pre_outage_dose.charttime.slice(0, 16) + ". Rules: " + u.sign_off_status + ".";
    var ol = clear($("rec-steps"));
    u.steps.forEach(function (s) {
      ol.appendChild(el("li", {}, [el("strong", { text: s.step.replace(/^\d+_/, "").replace(/_/g, " ") }), ": " + s.status + " (audit seq " + s.audit_seq + "). " + s.note + "."]));
    });
    var v = u.audit_chain.verify_audit_chain, t = u.tamper_detection.verify_audit_chain_after_tamper;
    $("rec-facts").textContent = "Committed MAR after undo: " + u.committed_mar_after_undo.join(", ") + ". Chain valid: " + v[0] + " (" + v[1] +
      " entries). After editing entry " + u.tamper_detection.edited_seq + ": valid " + t[0] + ", breaks at seq " + t[1] + ".";
    var tb = clear($("rec-log"));
    u.audit_log.forEach(function (e) {
      tb.appendChild(el("tr", {}, [el("td", { text: String(e.seq) }), el("td", { class: "mono", text: e.action_type }), el("td", { text: e.actor }),
        el("td", { class: "tone-" + tone(e.verdict), text: e.verdict || "none" }), el("td", { text: e.reason }), el("td", { class: "hash", text: short(e.entry_hash) })]));
    });
  }

  // ------------------------------------------------------------------ stay panel
  function ismpTier(canon) {
    var c = E.safety_class_for(canon);
    return E.ISMP_HIGH_ALERT.indexOf(canon) >= 0 ? c + ", high-alert" : c;
  }

  function renderStay() {
    var s = state.stay, pre = s.pre_outage_doses;
    $("stay-meta").textContent = "stay_id " + s.stay_id + " · acuity " + (s.acuity || "not recorded") + " · " + pre.length + " pre-outage doses · outage starts " + when(s.outage.t_down);
    var tb = clear($("pyxis-body"));
    pre.forEach(function (d) {
      tb.appendChild(el("tr", {}, [el("td", { class: "mono", text: d.charttime.slice(0, 16) }), el("td", { text: d.raw_name }),
        el("td", { class: "mono", text: d.canonical_drug }), el("td", { text: d.drug_class }), el("td", { text: ismpTier(d.canonical_drug) })]));
    });
    renderOutage();
  }

  function locked() { return Object.prototype.hasOwnProperty.call(state.engine.windows, state.stay.stay_id); }

  function renderOutage() {
    var btn = $("outage-btn"), st = clear($("outage-status"));
    if (locked()) {
      var w = state.engine.windows[state.stay.stay_id];
      btn.textContent = "EHR Reconnecting: Lock Active";
      btn.className = "btn locked";
      btn.setAttribute("aria-disabled", "true");
      st.appendChild(el("span", { class: "dot locked" }));
      st.appendChild(el("span", { text: "Reconciliation lock active. Outage " + hhmm(w.t_down) + " to " + hhmm(w.t_up) + "." }));
    } else {
      btn.textContent = "Simulate 45-min EHR Outage";
      btn.className = "btn primary";
      btn.removeAttribute("aria-disabled");
      st.appendChild(el("span", { class: "dot" }));
      st.appendChild(el("span", { text: "EHR connected. No outage on this stay." }));
    }
  }

  // ------------------------------------------------------------------ samples
  var CLASS_PARTNERS = {
    opioid_analgesic: ["hydromorphone", "morphine", "fentanyl", "oxycodone"],
    anticoagulant: ["enoxaparin", "heparin", "warfarin"],
    benzodiazepine: ["lorazepam", "midazolam", "diazepam"]
  };
  function nameFor(canon) {
    var sp = E.SPECS[canon];
    var b = sp.brands[0];
    return b ? b.charAt(0).toUpperCase() + b.slice(1) : (sp.abbreviations[0] || canon.replace(/_/g, " ")).toUpperCase();
  }
  function noteFor(canon, timeText, dose) {
    var sp = E.SPECS[canon], td = E.typical_dose(canon);
    var d = dose === undefined ? td[0] : dose;
    return nameFor(canon) + " " + E.fmtG(d) + " " + sp.dose_unit + " " + sp.typical_route + " " + timeText;
  }
  function noteTime(stay) {
    var down = stay.outage.t_down;
    return down.slice(0, 10) === stay.outage.reference_date ? down.slice(11, 16) : down.slice(0, 10) + " " + down.slice(11, 16);
  }

  function buildSamples(stay) {
    var allSpecs = Object.keys(E.SPECS);
    var pre = (stay.pre_outage_doses || []).filter(function (d) { return d.canonical_drug && Object.prototype.hasOwnProperty.call(E.SPECS, d.canonical_drug); });
    var tdown = E.parseTs(stay.outage.t_down), tt = noteTime(stay);
    var inWindow = pre.filter(function (d) {
      var sp = E.SPECS[d.canonical_drug];
      return (tdown - E.parseTs(d.charttime)) / 60 <= sp.min_interval_minutes + E.DEFAULT_CLOCK_SKEW_MINUTES;
    });
    var focus = inWindow.length ? inWindow[inWindow.length - 1].canonical_drug : (pre.length ? pre[pre.length - 1].canonical_drug : (allSpecs[0] || "morphine"));
    var present = Object.create(null);
    pre.forEach(function (d) { present[d.canonical_drug] = true; });
    var freePool = ["pantoprazole", "furosemide", "thiamine", "lisinopril", "metoprolol"].concat(allSpecs);
    var freeDrugs = freePool.filter(function (c, i) { return !present[c] && freePool.indexOf(c) === i; });
    var cleanDrug = freeDrugs[0] || allSpecs[0] || "pantoprazole";
    var replayDrug = freeDrugs[1] || cleanDrug;
    var risky = pre.filter(function (d) { return d.drug_class && Object.prototype.hasOwnProperty.call(CLASS_PARTNERS, d.drug_class); });
    var anchorClass = risky.length ? risky[risky.length - 1].drug_class : "opioid_analgesic";
    var anchorDrug = risky.length ? risky[risky.length - 1].canonical_drug : null;
    var partner = CLASS_PARTNERS[anchorClass].filter(function (c) { return c !== anchorDrug; })[0] || "hydromorphone";
    var clean = noteFor(cleanDrug, tt);
    return [
      { label: "Brand Duplicate", text: noteFor(focus, tt) },
      { label: "Clean New Order", text: clean },
      { label: "Illegible Dose (Honest Refusal)", text: focus.replace(/_/g, " ") + " ?mg " + E.SPECS[focus].typical_route },
      { label: "Ambiguous 12h Time (Refusal)", text: noteFor(focus, "2:10") },
      { label: "Same-Class Opioid Overlap", text: noteFor(partner, tt),
        hint: risky.length ? "" : "This stay has no opioid, anticoagulant or benzodiazepine on record, so an overlap hold is not expected." },
      { label: "Double-Click Replay", text: noteFor(replayDrug, tt), repeat: 2 }
    ];
  }

  function renderSamples() {
    state.samples = buildSamples(state.stay);
    var sel = clear($("sample-select"));
    state.samples.forEach(function (s, i) { sel.appendChild(el("option", { value: String(i), text: s.label })); });
    applySample();
  }
  function applySample() {
    var s = state.samples[parseInt($("sample-select").value || "0", 10)];
    $("note-text").value = s.text;
    $("run-hint").textContent = s.hint || (s.repeat ? "Sends the same note twice with one retry token." : "");
  }

  // ------------------------------------------------------------------ decision map
  function shardCard(num, title, sub, body, cls) {
    return el("div", { class: "shard" + (cls ? " " + cls : "") }, [el("h3", { text: num + " " + title }), el("p", { class: "sub", text: sub })].concat(body));
  }

  function renderMap() {
    var host = clear($("shards")), r = state.last;
    if (!r) {
      host.appendChild(shardCard("1", "Shard 1 Extract", "shard1_extract.py", [el("p", { class: "meta", text: "Reads the note into drug, dose, route and time. Never guesses; names every failed field." })]));
      host.appendChild(shardCard("2", "Shard 2 Reconcile + ISO 14971 P1xP2", "shard2_reconcile.py", [el("p", { class: "meta", text: "Compares with pre-outage doses inside the safety window and scores severity × P1 × P2." })]));
      host.appendChild(shardCard("3", "Shard 3 Action / Hold / Undo", "shard3_actions.py", [el("p", { class: "meta", text: "Auto-sync, hold for a human, refuse, or block a replay. Every step is hash-chained." })]));
      return;
    }
    var ex = r.extracted, rv = r.reconciliation, vt = rv ? tone(rv.verdict) : "";
    var s1;
    if (ex) {
      s1 = [kv([
        ["note", el("span", { class: "mono", text: ex.raw_text })],
        ["drug", ex.canonical_drug ? ex.raw_drug + " → " + ex.canonical_drug : (ex.raw_drug || "none") + " (unresolved)"],
        ["dose", ex.dose_value === null ? "missing" : E.fmtG(ex.dose_value) + " " + (ex.dose_unit || "")],
        ["route", ex.route || "not stated"], ["time", when(ex.timestamp_iso)],
        ["confidence", ex.confidence.toFixed(2) + " (floor 0.80)"]]),
        el("ul", { class: "reasons" }, ex.ambiguity_reasons.length ? ex.ambiguity_reasons.map(function (x) { return el("li", { text: x }); }) : [el("li", { text: "no ambiguity flags" })])];
    } else {
      s1 = [el("p", { class: "meta", text: "Skipped: this stay is not in a reconciliation lock." })];
    }
    var s2;
    if (rv) {
      var iso = rv.iso14971;
      s2 = [el("p", { class: "verdict-line tone-" + vt, text: rv.verdict }),
        kv([["gap", rv.interval_minutes === null ? "no same-drug dose found" : rv.interval_minutes + " min since nearest match"],
          ["safety window", rv.safety_window_minutes === null ? "not computed" : rv.safety_window_minutes + " min incl. 20 min skew buffer"],
          ["clock skew", rv.clock_skew_applied ? "decided the hold" : "not needed"],
          ["matched", rv.matched_pre_outage ? rv.matched_pre_outage.raw_name + " at " + hhmm(rv.matched_pre_outage.charttime) : "none"],
          ["ISO 14971", iso.severity + " × " + iso.p1_hazard_to_situation + " × " + iso.p2_situation_to_harm + " = " + iso.risk_score],
          ["tier", iso.safety_class + ", " + iso.control_tier], ["sign-off", iso.signoff_status]]),
        el("ul", { class: "reasons" }, rv.reasons.map(function (x) { return el("li", { text: x }); }))];
    } else {
      s2 = [el("p", { class: "meta", text: ex ? "Skipped: identical dose already recorded or pending (idempotency key)." : "Skipped: no extraction." })];
    }
    var s3 = [el("p", { class: "verdict-line" + (vt ? " tone-" + vt : ""), text: r.status }),
      kv([["action", r.action_id], ["audit seq", String(r.audit_seq)], ["idempotency", short(r.idempotency_key)],
        ["undoable", r.undoable ? "yes" : "no"]]), el("p", { class: "meta", text: r.message })];
    host.appendChild(shardCard("1", "Shard 1 Extract", "shard1_extract.py", s1));
    host.appendChild(shardCard("2", "Shard 2 Reconcile + ISO 14971 P1xP2", "shard2_reconcile.py", s2, vt ? "verdict-" + vt : ""));
    host.appendChild(shardCard("3", "Shard 3 Action / Hold / Undo", "shard3_actions.py", s3, vt ? "verdict-" + vt : ""));
  }

  // ------------------------------------------------------------------ queue + audit
  function showError(msg, focusId) {
    var box = $("human-error");
    if (!msg) { box.hidden = true; box.textContent = ""; return; }
    box.textContent = msg;
    box.hidden = false;
    if (focusId) $(focusId).focus();
  }

  function humanAction(fn, id) {
    var who = $("clin-id").value, why = $("reason").value;
    try {
      fn.call(state.engine, id, who, why);
      showError("");
      $("reason").value = "";
    } catch (e) {
      if (!(e instanceof E.GuardError)) throw e;
      showError("Refused by the Guard: " + e.message + ".", /clinician_id/.test(e.message) ? "clin-id" : "reason");
    }
    renderAll();
  }

  function renderQueue() {
    var host = clear($("queue")), sid = state.stay.stay_id, any = false;
    state.engine.actions.forEach(function (a) {
      if (a.stay_id !== sid) return;
      if (a.status === "HELD_FOR_HUMAN") {
        any = true;
        var rv = a.reconciliation;
        host.appendChild(el("div", { class: "item" }, [
          el("div", { class: "item-head" }, [el("strong", { text: a.action_id + " held" }), el("span", { class: "tone-" + tone(rv.verdict), text: rv.verdict })]),
          el("p", { text: a.extracted.raw_text + " · " + (rv.interval_minutes === null ? "interval unknown" : rv.interval_minutes + " min") + " after " + (rv.matched_pre_outage ? rv.matched_pre_outage.raw_name : "a prior dose") + " · window " + rv.safety_window_minutes + " min" }),
          el("div", { class: "actions" }, [
            (function () { var b = el("button", { class: "btn danger", type: "button", text: "Reject Duplicate" }); b.addEventListener("click", function () { humanAction(state.engine.reject_duplicate, a.action_id); }); return b; })(),
            (function () { var b = el("button", { class: "btn", type: "button", text: "Approve Override" }); b.addEventListener("click", function () { humanAction(state.engine.approve_override, a.action_id); }); return b; })()
          ])]));
      } else if ((a.status === "AUTO_SYNCED" || a.status === "OVERRIDDEN_APPROVED") && a.undoable) {
        any = true;
        var ub = el("button", { class: "btn", type: "button", text: "UNDO" });
        ub.addEventListener("click", function () { humanAction(state.engine.undo_action, a.action_id); });
        host.appendChild(el("div", { class: "item synced" }, [
          el("div", { class: "item-head" }, [el("strong", { text: a.action_id + " " + a.status.toLowerCase().replace(/_/g, " ") }), el("span", { class: "meta", text: "in MAR" })]),
          el("p", { text: a.extracted.raw_text + " · " + a.message }), el("div", { class: "actions" }, [ub])]));
      }
    });
    if (!any) host.appendChild(el("p", { class: "empty", text: "Nothing waiting on this stay. Held duplicates and undoable MAR entries appear here." }));
  }

  function renderChain(res, label) {
    var b = $("chain-badge");
    res = res || state.engine.verify_audit_chain();
    b.className = "chain " + (res[0] ? "ok" : "bad");
    b.textContent = res[0] ? (label || "Chain valid") + ": " + res[1] + " entries" : (label || "Chain broken") + " at seq " + res[1];
  }

  function renderAudit() {
    var tb = clear($("audit-body")), log = state.engine.audit_log;
    if (!log.length) tb.appendChild(el("tr", {}, [el("td", { colspan: "5", class: "empty", text: "No entries yet. Simulate the outage to write the first one." })]));
    log.forEach(function (e) {
      tb.appendChild(el("tr", {}, [el("td", { text: String(e.seq) }), el("td", { class: "mono", text: e.action_type }),
        el("td", { class: "tone-" + tone(e.verdict), text: e.verdict || "none" }),
        el("td", { class: "hash", title: e.prev_hash, text: short(e.prev_hash) }), el("td", { class: "hash", title: e.entry_hash, text: short(e.entry_hash) })]));
    });
    renderChain();
  }

  function renderReplayLines() {
    var ol = clear($("replay-steps"));
    state.replayLines.forEach(function (l) { ol.appendChild(el("li", { text: l })); });
  }

  function renderAll() { renderOutage(); renderMap(); renderQueue(); renderAudit(); renderReplayLines(); }

  // ------------------------------------------------------------------ actions
  function startOutage() {
    if (locked()) return;
    var o = state.stay.outage;
    state.engine.trigger_outage(state.stay.stay_id, o.t_down, E.fmtTs(E.parseTs(o.t_down) + OUTAGE_SECONDS));
    renderAll();
  }

  function runCheck() {
    if (!locked()) { $("run-hint").textContent = "Simulate the EHR outage first: the Guard only reconciles stays that are in a lock."; $("outage-btn").focus(); return; }
    var text = $("note-text").value;
    if (!text.trim()) { $("run-hint").textContent = "Enter a paper note first."; return; }
    var sample = state.samples[parseInt($("sample-select").value, 10)];
    var reps = sample && sample.repeat && text === sample.text ? sample.repeat : 1;
    state.noteCounter += 1;
    var token = "retry-" + state.noteCounter, out = [];
    for (var i = 0; i < reps; i++) {
      out.push(state.engine.process_paper_note({ note_id: "N" + state.noteCounter, stay_id: state.stay.stay_id, raw_text: text,
        entered_by: "sandbox_rn", client_retry_token: token }, state.stay.pre_outage_doses, state.stay.outage.reference_date));
    }
    state.last = out[out.length - 1];
    $("run-summary").textContent = reps > 1 ? "Sent " + reps + " times with one retry token: " + out.map(function (r) { return r.status; }).join(", then ") + "." : "Result: " + state.last.status + ".";
    $("run-hint").textContent = "";
    showError("");
    renderAll();
  }

  function replayRecorded() {
    var rec = B.undo, stay = STAYS.filter(function (s) { return s.stay_id === rec.stay_id; })[0];
    if (!stay) return;
    var n = 0;
    var eng = new E.ReconciliationEngine(function () { n += 1; return "2026-01-01T09:" + ("0" + n).slice(-2) + ":00"; });
    var out = stay.outage;
    eng.trigger_outage(stay.stay_id, out.t_down, out.t_up);
    var morph = (stay.pre_outage_doses || []).filter(function (d) { return d.canonical_drug === "morphine"; }).pop();
    if (!morph) {
      $("run-summary").textContent = "Cannot replay: recorded stay has no pre-outage morphine dose.";
      return;
    }
    var t = E.fmtTs(E.parseTs(morph.charttime) + 25 * 60).slice(11, 16);
    var hydro = "Dilaudid 1 mg IV " + t, lines = [];
    function submit(text, id) {
      return eng.process_paper_note({ note_id: id, stay_id: stay.stay_id, raw_text: text, entered_by: "rn_a", client_retry_token: "retry-" + id }, stay.pre_outage_doses, out.reference_date);
    }
    var r1 = submit(hydro, "N1");
    lines.push("Paper note held: " + r1.status + " (seq " + r1.audit_seq + "), " + r1.reconciliation.interval_minutes + " min after the charted morphine.");
    eng.approve_override(r1.action_id, "rn_a", "pt reports 9/10 pain, approving");
    lines.push("Premature override approved (the wrong decision): " + r1.status + " (seq " + r1.audit_seq + ").");
    var r2 = submit("Zofran 4 mg IV " + t, "N2");
    lines.push("Unrelated clean note: " + r2.status + " (seq " + r2.audit_seq + ").");
    eng.undo_action(r1.action_id, "pharmacist_b", "second check: morphine given 25 min earlier, override was premature");
    lines.push("Second reviewer undoes the override: " + r1.status + " (seq " + r1.audit_seq + "). The clean note stays in the MAR.");
    var r3 = submit(hydro, "N3");
    lines.push("Retry after undo: " + r3.status + " (seq " + r3.audit_seq + "). The guard still holds the duplicate.");
    var same = 0;
    eng.audit_log.forEach(function (e, i) { if (rec.audit_log[i] && rec.audit_log[i].entry_hash === e.entry_hash) same += 1; });
    lines.push("Hash check against the recorded Python run: " + same + " of " + rec.audit_log.length + " entry hashes identical.");
    state.engine = eng;
    state.stay = stay;
    state.last = r3;
    state.replayLines = lines;
    $("stay-select").value = stay.stay_id;
    renderStay();
    renderSamples();
    $("run-summary").textContent = "Replay finished. The map shows step 5.";
    showError("");
    renderAll();
  }

  function verifyTampered() {
    var log = JSON.parse(JSON.stringify(state.engine.audit_log));
    if (log.length < 2) { renderChain([true, log.length], "Nothing to tamper with yet. Chain valid"); return; }
    var idx = Math.min(2, log.length - 1);
    log[idx].reason = "edited after the fact";
    var res = E.verify_chain(log);
    renderChain(res, "Tampered copy: chain broken");
    $("run-summary").textContent = "Edited the reason of entry " + (idx + 1) + " in a copy of the log: the chain fails at seq " + res[1] + ". The live log is untouched.";
  }

  // ------------------------------------------------------------------ ER Bedside eMAR Workstation
  var STEP_CAPTIONS = {
    1: "Step 1 of 5: Normal ER shift. Pre-outage Pyxis administrations are live in the bedside eMAR.",
    2: "Step 2 of 5: Hospital network drops. Auto-charting locks so nurses chart on paper until reconnect.",
    3: "Step 3 of 5: Nurse charts 4 paper entries (duplicate, clean order, ambiguous note, double-click retry). Edit or add any custom text.",
    4: "Step 4 of 5: Connection returns. Compare Standard EHR re-entry (left) against Connected DowntimeMAR Guard (right).",
    5: "Step 5 of 5: Nurse resolves held duplicates with Cancel or Override (requires ID + 5-char reason), or clicks Undo."
  };

  function probeBackend() {
    if (typeof fetch !== "function" || location.protocol === "file:") {
      er.mode = "js";
      renderErTransport("Offline Browser Parity Mode (Verified JS Engine)");
      return;
    }
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var t0 = Date.now(), timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 1200) : null;
    fetch("/api/health", ctrl ? { signal: ctrl.signal } : {})
      .then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.json(); })
      .then(function () {
        if (timer) clearTimeout(timer);
        er.mode = "api";
        renderErTransport("Connected: Live FastAPI Backend (/api/*, " + (Date.now() - t0) + " ms)");
      })
      .catch(function () {
        if (timer) clearTimeout(timer);
        er.mode = "js";
        renderErTransport("Offline Browser Parity Mode (Verified JS Engine)");
      });
  }

  function renderErTransport(msg) {
    if ($("er-transport-label")) $("er-transport-label").textContent = msg;
  }

  function apiPost(path, payload) {
    var t0 = Date.now();
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) {
          var err = new Error((data.detail && data.detail.message) || String(data.detail || r.status));
          err.isGuard = true;
          throw err;
        }
        renderErTransport("Connected: Live FastAPI Backend (" + path + ", " + (Date.now() - t0) + " ms)");
        return data;
      });
    });
  }

  function defaultPaperNotesFor(stay) {
    var s = buildSamples(stay);
    var notes = [s[0].text, s[1].text, s[2].text, s[1].text];
    if (s[4] && s[4].hint === "") notes[0] = s[4].text;
    return notes;
  }

  function showErError(msg, focusId) {
    var box = $("er-human-error");
    if (!msg) { box.hidden = true; box.textContent = ""; return; }
    box.textContent = msg;
    box.hidden = false;
    if (focusId && $(focusId)) $(focusId).focus();
  }

  function renderErStay() {
    var s = er.stay, pre = s.pre_outage_doses;
    $("er-stay-meta").textContent = "ED Bay · stay_id " + s.stay_id + " · acuity " + (s.acuity || "n/a") + " · " + pre.length + " doses";
    var tb = clear($("er-emar-body"));
    pre.forEach(function (d) {
      tb.appendChild(el("tr", {}, [
        el("td", { class: "mono", text: d.charttime.slice(0, 16) }),
        el("td", { text: d.raw_name }),
        el("td", { class: "mono", text: d.canonical_drug }),
        el("td", { text: d.drug_class }),
        el("td", { text: ismpTier(d.canonical_drug) })
      ]));
    });
  }

  function renderErPaper() {
    var ul = clear($("er-paper-list"));
    er.paperNotes.forEach(function (txt, idx) {
      var rm = el("button", { class: "btn", type: "button", text: "Remove" });
      rm.addEventListener("click", function () {
        er.paperNotes.splice(idx, 1);
        renderErPaper();
      });
      ul.appendChild(el("li", { class: "paper-row" }, [
        el("code", { text: String(idx + 1) + ". " + txt }),
        rm
      ]));
    });
    if (!er.paperNotes.length) {
      ul.appendChild(el("li", { class: "empty", text: "No paper entries yet. Add a custom note below." }));
    }
  }

  function renderErStepState() {
    for (var i = 1; i <= 5; i++) {
      var b = $("er-step-" + i);
      if (b) b.className = "btn step-btn" + (i === er.step ? " active" : "");
    }
    $("er-story-caption").textContent = STEP_CAPTIONS[er.step] || "";
    var dot = $("er-conn-dot"), lbl = $("er-conn-label"), banner = $("er-outage-banner");
    if (er.step === 1 && !er.outageActive) {
      dot.className = "dot";
      lbl.textContent = "CONNECTED: HL7/FHIR eMAR Sync OK";
      banner.hidden = true;
    } else if (er.step <= 3 || !er.batch) {
      dot.className = "dot offline";
      lbl.textContent = "CONNECTION LOST: Paper Downtime Mode (45-min Lock)";
      banner.hidden = false;
    } else {
      dot.className = "dot recovering";
      lbl.textContent = "RECONNECTING: Uptime Reconciliation (" + hhmm(er.outageWindow && er.outageWindow.t_down) + " to " + hhmm(er.outageWindow && er.outageWindow.t_up) + ")";
      banner.hidden = false;
    }
  }

  function renderErComparison() {
    var wo = clear($("er-without-list")), wi = clear($("er-with-list")), dl = clear($("er-delta")), ab = clear($("er-audit-body"));
    if (!er.batch) {
      $("er-without-badge").textContent = "Awaiting reconnect";
      $("er-with-badge").textContent = "Awaiting reconnect";
      wo.appendChild(el("p", { class: "empty", text: "Click Step 4 or Reconnect above to see what standard EHR re-entry lets through." }));
      wi.appendChild(el("p", { class: "empty", text: "Click Step 4 or Reconnect above to inspect the 3-shard Guard holds, refusals, and controls." }));
      $("er-chain-badge").className = "chain " + (er.chainOk ? "ok" : "bad");
      $("er-chain-badge").textContent = "Chain valid: " + er.chainEntries + " entries";
      renderErAuditRows(ab);
      return;
    }

    var b = er.batch, sum = b.summary;
    var unsafeCount = sum.naive_duplicates_missed + sum.naive_ambiguous_auto_charted + sum.naive_double_writes;
    $("er-without-badge").textContent = unsafeCount + " unsafe entries charted";
    $("er-with-badge").textContent = (sum.guard_duplicates_held + sum.guard_ambiguous_refused + sum.guard_replays_blocked) + " hazards intercepted";
    $("er-without-reaction").textContent = unsafeCount > 0
      ? "Nurse reaction: re-keys paper sheet manually under ED crowding; " + unsafeCount + " hazardous entries slip into the eMAR without a stop."
      : "Nurse reaction: manual cross-check required on every paper line.";
    $("er-with-reaction").textContent = "Nurse reaction: clean orders sync automatically; held duplicates open an inline hard-stop drawer with pre-outage context and one-click Cancel or reasoned Override.";

    b.naive_results.forEach(function (nr, idx) {
      var cls = nr.safe ? "risk-clean" : "risk-high";
      var toneCls = nr.safe ? "tone-clean" : "tone-dup";
      wo.appendChild(el("div", { class: "er-entry " + cls }, [
        el("div", { class: "er-entry-head" }, [
          el("span", { class: "mono", text: String(idx + 1) + ". " + nr.raw_text }),
          el("span", { class: toneCls, text: nr.naive_status })
        ]),
        el("p", { text: nr.nurse_risk_note })
      ]));
    });

    b.guard_results.forEach(function (gr, idx) {
      var st = gr.status, cls = "risk-clean", toneCls = "tone-clean";
      if (st === "HELD_FOR_HUMAN") { cls = "risk-hold"; toneCls = "tone-dup"; }
      else if (st === "REFUSED_ESCALATED") { cls = "risk-refuse"; toneCls = "tone-refuse"; }
      else if (st === "BLOCKED_IDEMPOTENT_REPLAY") { cls = "risk-hold"; toneCls = "tone-hold"; }
      else if (st === "REJECTED_DUPLICATE" || st === "UNDONE_ROLLED_BACK") { cls = "risk-hold"; toneCls = "tone-hold"; }

      var kids = [
        el("div", { class: "er-entry-head" }, [
          el("span", { class: "mono", text: String(idx + 1) + ". " + (gr.extracted ? gr.extracted.raw_text : er.paperNotes[idx]) }),
          el("span", { class: toneCls, text: st })
        ])
      ];
      if (gr.reconciliation) {
        var rv = gr.reconciliation, iso = rv.iso14971;
        var detail = (rv.matched_pre_outage ? "Matched " + rv.matched_pre_outage.raw_name + " (" + hhmm(rv.matched_pre_outage.charttime) + ", gap " + rv.interval_minutes + " min vs window " + rv.safety_window_minutes + " min). " : "") +
          "ISO 14971: " + iso.severity + "x" + iso.p1_hazard_to_situation + "x" + iso.p2_situation_to_harm + "=" + iso.risk_score + " (" + iso.safety_class + ", " + iso.signoff_status + ").";
        kids.push(el("p", { text: detail }));
      }
      kids.push(el("p", { text: gr.message }));

      var btns = [];
      if (st === "HELD_FOR_HUMAN") {
        var bCancel = el("button", { class: "btn danger", type: "button", text: "Cancel Duplicate" });
        bCancel.addEventListener("click", function () { erHumanAction("reject", idx); });
        var bOver = el("button", { class: "btn", type: "button", text: "Override Hold" });
        bOver.addEventListener("click", function () { erHumanAction("override", idx); });
        btns.push(bCancel, bOver);
      } else if ((st === "AUTO_SYNCED" || st === "OVERRIDDEN_APPROVED") && gr.undoable) {
        var bUndo = el("button", { class: "btn", type: "button", text: "Undo Sync" });
        bUndo.addEventListener("click", function () { erHumanAction("undo", idx); });
        btns.push(bUndo);
      }
      if (btns.length) kids.push(el("div", { class: "actions tight" }, btns));
      wi.appendChild(el("div", { class: "er-entry " + cls }, kids));
    });

    var deltas = [
      ["Duplicates stopped", String(sum.guard_duplicates_held) + " held", String(sum.naive_duplicates_missed) + " missed"],
      ["Ambiguous refused", String(sum.guard_ambiguous_refused) + " refused", String(sum.naive_ambiguous_auto_charted) + " guessed"],
      ["Double-writes blocked", String(sum.guard_replays_blocked) + " blocked", String(sum.naive_double_writes) + " double-wrote"],
      ["Audit integrity", (er.chainOk ? "Verified" : "Broken"), String(er.chainEntries) + " SHA-256 entries"]
    ];
    deltas.forEach(function (d, i) {
      dl.appendChild(el("div", {}, [
        el("dt", { text: d[0] }),
        i < 3
          ? el("dd", {}, [el("span", { class: "good", text: d[1] }), el("span", { class: "vs", text: " vs " }), el("span", { class: "bad", text: d[2] })])
          : el("dd", {}, [el("span", { class: er.chainOk ? "good" : "bad", text: d[1] }), el("span", { class: "vs", text: " (" + d[2] + ")" })])
      ]));
    });

    $("er-chain-badge").className = "chain " + (er.chainOk ? "ok" : "bad");
    $("er-chain-badge").textContent = (er.chainOk ? "Chain valid: " : "Chain broken: ") + er.chainEntries + " entries";
    renderErAuditRows(ab);
  }

  function renderErAuditRows(tb) {
    if (!er.auditLog.length) {
      tb.appendChild(el("tr", {}, [el("td", { colspan: "6", class: "empty", text: "No audit entries yet. Trigger Step 2 or Step 4." })]));
      return;
    }
    er.auditLog.forEach(function (e) {
      tb.appendChild(el("tr", {}, [
        el("td", { text: String(e.seq) }),
        el("td", { class: "mono", text: e.action_type }),
        el("td", { class: "tone-" + tone(e.verdict), text: e.verdict || "none" }),
        el("td", { text: e.actor }),
        el("td", { text: e.reason }),
        el("td", { class: "hash", title: e.entry_hash, text: short(e.entry_hash) })
      ]));
    });
  }

  function renderErAll() { renderErStay(); renderErPaper(); renderErStepState(); renderErComparison(); }

  function erTriggerOutage(cb) {
    if (er.outageInFlight) return;
    var s = er.stay;
    if (er.mode === "api") {
      er.outageInFlight = true;
      apiPost("/api/outage", { stay_id: s.stay_id, outage_minutes: 45, reset_first: true }).then(function (d) {
        er.outageInFlight = false;
        er.outageActive = true;
        er.outageWindow = d.window;
        er.auditLog = d.audit_log;
        er.chainOk = d.audit_chain_ok;
        er.chainEntries = d.audit_entries;
        er.batch = null;
        renderErAll();
        if (cb) cb();
      }).catch(function () { er.outageInFlight = false; er.mode = "js"; erTriggerOutage(cb); });
      return;
    }
    er.engine = new E.ReconciliationEngine();
    var o = s.outage;
    er.outageWindow = er.engine.trigger_outage(s.stay_id, o.t_down, E.fmtTs(E.parseTs(o.t_down) + OUTAGE_SECONDS));
    er.outageActive = true;
    er.auditLog = er.engine.audit_log.slice();
    var vc = er.engine.verify_audit_chain();
    er.chainOk = vc[0]; er.chainEntries = vc[1];
    er.batch = null;
    renderErAll();
    if (cb) cb();
  }

  function erRunReconnect(targetStep) {
    if (!er.paperNotes.length) { $("er-batch-status").textContent = "Add at least one paper note first."; return; }
    $("er-batch-status").textContent = "Reconciling...";
    var s = er.stay;
    if (er.mode === "api") {
      apiPost("/api/reconcile-batch", { stay_id: s.stay_id, notes: er.paperNotes, outage_minutes: 45, reset_stay: true }).then(function (d) {
        er.outageActive = true;
        er.outageWindow = d.outage;
        er.batch = d;
        er.auditLog = d.audit_log;
        er.chainOk = d.audit_chain_ok;
        er.chainEntries = d.audit_entries;
        er.step = targetStep || 4;
        $("er-batch-status").textContent = "Reconciled " + d.summary.total_notes + " paper entries live via FastAPI.";
        showErError("");
        renderErAll();
      }).catch(function () { er.mode = "js"; erRunReconnect(targetStep); });
      return;
    }
    er.engine = new E.ReconciliationEngine();
    var o = s.outage;
    er.outageWindow = er.engine.trigger_outage(s.stay_id, o.t_down, E.fmtTs(E.parseTs(o.t_down) + OUTAGE_SECONDS));
    er.outageActive = true;
    var gRes = er.paperNotes.map(function (txt, idx) {
      return er.engine.process_paper_note({ note_id: "BATCH-" + (idx + 1), stay_id: s.stay_id, raw_text: txt, entered_by: "er_nurse", client_retry_token: "batch-" + (idx + 1) }, s.pre_outage_doses, o.reference_date);
    });
    var nRes = E.run_naive_batch(s.pre_outage_doses, o.reference_date, er.paperNotes, gRes);
    var vc = er.engine.verify_audit_chain();
    er.batch = {
      stay_id: s.stay_id,
      outage: er.outageWindow,
      guard_results: gRes,
      naive_results: nRes,
      summary: {
        total_notes: er.paperNotes.length,
        guard_duplicates_held: gRes.filter(function (r) { return r.status === "HELD_FOR_HUMAN"; }).length,
        guard_ambiguous_refused: gRes.filter(function (r) { return r.status === "REFUSED_ESCALATED"; }).length,
        guard_clean_synced: gRes.filter(function (r) { return r.status === "AUTO_SYNCED"; }).length,
        guard_replays_blocked: gRes.filter(function (r) { return r.status === "BLOCKED_IDEMPOTENT_REPLAY"; }).length,
        naive_duplicates_missed: nRes.filter(function (r) { return r.naive_status === "UNSAFE_DUPLICATE_CHARTED"; }).length,
        naive_ambiguous_auto_charted: nRes.filter(function (r) { return r.naive_status === "UNSAFE_AMBIGUOUS_CHARTED"; }).length,
        naive_double_writes: nRes.filter(function (r) { return r.naive_status === "DOUBLE_WRITE"; }).length
      }
    };
    er.auditLog = er.engine.audit_log.slice();
    er.chainOk = vc[0]; er.chainEntries = vc[1];
    er.step = targetStep || 4;
    $("er-batch-status").textContent = "Reconciled " + er.paperNotes.length + " paper entries via verified JS parity engine.";
    showErError("");
    renderErAll();
  }

  function erHumanAction(kind, idx) {
    if (!er.batch || !er.batch.guard_results[idx]) return;
    var gr = er.batch.guard_results[idx];
    var who = $("er-clin-id").value, why = $("er-reason").value;
    if (kind === "reject" && !who.trim()) who = "rn_charge_1";
    if (kind === "reject" && why.trim().length < E.MIN_REASON_CHARS) why = "duplicate cancelled after bedside MAR review";
    if (kind === "undo" && !who.trim()) who = "pharm_reviewer";
    if (kind === "undo" && why.trim().length < E.MIN_REASON_CHARS) why = "rolled back after second-reviewer check";

    if (er.mode === "api") {
      apiPost("/api/" + kind, { action_id: gr.action_id, clinician_id: who, reason: why }).then(function (updated) {
        er.batch.guard_results[idx] = updated;
        showErError("");
        return fetch("/api/audit").then(function (r) { return r.json(); });
      }).then(function (a) {
        er.auditLog = a.audit_log;
        er.chainOk = a.chain_ok;
        er.chainEntries = a.entries;
        er.step = 5;
        renderErAll();
      }).catch(function (err) {
        if (err && err.isGuard) showErError("Refused by the Guard: " + err.message + ".", /clinician_id/.test(err.message) ? "er-clin-id" : "er-reason");
      });
      return;
    }
    try {
      var fn = kind === "override" ? er.engine.approve_override : (kind === "reject" ? er.engine.reject_duplicate : er.engine.undo_action);
      er.batch.guard_results[idx] = fn.call(er.engine, gr.action_id, who, why);
      var vc = er.engine.verify_audit_chain();
      er.auditLog = er.engine.audit_log.slice();
      er.chainOk = vc[0]; er.chainEntries = vc[1];
      er.step = 5;
      showErError("");
      renderErAll();
    } catch (e) {
      if (!(e instanceof E.GuardError)) throw e;
      showErError("Refused by the Guard: " + e.message + ".", /clinician_id/.test(e.message) ? "er-clin-id" : "er-reason");
    }
  }

  function stopAutoPlay() {
    if (er.autoplayTimer) { clearInterval(er.autoplayTimer); er.autoplayTimer = null; }
    if ($("er-autoplay-btn")) $("er-autoplay-btn").textContent = "Auto-Play Shift Story";
  }

  function goErStep(step) {
    er.step = step;
    if (step === 1) {
      er.outageActive = false; er.outageWindow = null; er.batch = null; er.auditLog = []; er.chainEntries = 0; er.chainOk = true;
      showErError("");
      $("er-batch-status").textContent = "";
      renderErAll();
    } else if (step === 2) {
      erTriggerOutage();
    } else if (step === 3) {
      if (!er.outageActive && !er.outageInFlight) erTriggerOutage(function () { er.step = 3; renderErStepState(); });
      else renderErStepState();
    } else if (step === 4) {
      erRunReconnect(4);
    } else if (step === 5) {
      if (!er.batch) erRunReconnect(5);
      else renderErStepState();
    }
  }

  function toggleAutoPlay() {
    if (er.autoplayTimer) { stopAutoPlay(); return; }
    var delay = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 400 : 2200;
    goErStep(1);
    var cur = 1;
    $("er-autoplay-btn").textContent = "Pause Story";
    er.autoplayTimer = setInterval(function () {
      cur += 1;
      if (cur > 5) { stopAutoPlay(); return; }
      goErStep(cur);
    }, delay);
  }

  // ------------------------------------------------------------------ tabs
  var TABS = ["er", "sandbox", "evidence", "map"];
  function selectTab(name, focus) {
    TABS.forEach(function (t) {
      var on = t === name, btn = $("tab-btn-" + t);
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
      $("panel-" + t).hidden = !on;
      if (on && focus) btn.focus();
    });
  }

  // ------------------------------------------------------------------ init
  function init() {
    STAYS.forEach(function (s) {
      var optText = s.stay_id + " · acuity " + (s.acuity || "n/a") + " · " + s.pre_outage_doses.length + " doses";
      $("stay-select").appendChild(el("option", { value: s.stay_id, text: optText }));
      $("er-stay-select").appendChild(el("option", { value: s.stay_id, text: "ED Bay · " + optText }));
    });
    er.paperNotes = defaultPaperNotesFor(er.stay);
    renderStrip(); renderEvidence(); renderRecorded(); renderStay(); renderSamples(); renderAll(); renderErAll();
    probeBackend();

    $("er-stay-select").addEventListener("change", function () {
      stopAutoPlay();
      er.stay = STAYS.filter(function (s) { return s.stay_id === $("er-stay-select").value; })[0];
      er.paperNotes = defaultPaperNotesFor(er.stay);
      goErStep(1);
    });
    for (var sIdx = 1; sIdx <= 5; sIdx++) {
      (function (num) {
        $("er-step-" + num).addEventListener("click", function () { stopAutoPlay(); goErStep(num); });
      })(sIdx);
    }
    $("er-autoplay-btn").addEventListener("click", toggleAutoPlay);
    $("er-reset-btn").addEventListener("click", function () {
      stopAutoPlay();
      er.paperNotes = defaultPaperNotesFor(er.stay);
      goErStep(1);
    });
    $("er-add-note-btn").addEventListener("click", function () {
      var v = $("er-custom-note").value.trim();
      if (!v) return;
      er.paperNotes.push(v);
      $("er-custom-note").value = "";
      if (er.step < 3) er.step = 3;
      renderErPaper();
      renderErStepState();
    });
    $("er-reconcile-btn").addEventListener("click", function () { stopAutoPlay(); erRunReconnect(4); });

    $("stay-select").addEventListener("change", function () {
      state.stay = STAYS.filter(function (s) { return s.stay_id === $("stay-select").value; })[0];
      state.last = null; $("run-summary").textContent = ""; $("run-hint").textContent = ""; showError("");
      renderStay(); renderSamples(); renderAll();
    });
    $("sample-select").addEventListener("change", applySample);
    $("outage-btn").addEventListener("click", startOutage);
    $("run-btn").addEventListener("click", runCheck);
    $("replay-btn").addEventListener("click", replayRecorded);
    $("verify-btn").addEventListener("click", function () { renderChain(); });
    $("tamper-btn").addEventListener("click", verifyTampered);
    TABS.forEach(function (t, i) {
      var btn = $("tab-btn-" + t);
      btn.addEventListener("click", function () { selectTab(t, false); });
      btn.addEventListener("keydown", function (ev) {
        if (ev.key === "ArrowRight") { ev.preventDefault(); selectTab(TABS[(i + 1) % TABS.length], true); }
        if (ev.key === "ArrowLeft") { ev.preventDefault(); selectTab(TABS[(i + TABS.length - 1) % TABS.length], true); }
      });
    });
  }
  init();
})();
