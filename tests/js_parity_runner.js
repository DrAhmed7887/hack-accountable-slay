// Executes parity cases against web/engine.js. stdin: JSON cases. stdout: JSON results.
"use strict";
const path = require("path");
const E = require(path.join(__dirname, "..", "web", "engine.js"));

function scenario(sc) {
  let n = 0;
  const clock = () => { n += 1; return "2026-01-01T00:" + String(Math.floor(n / 60) % 60).padStart(2, "0") + ":" + String(n % 60).padStart(2, "0"); };
  const eng = new E.ReconciliationEngine(clock);
  const trace = [];
  (sc.outages || []).forEach((o) => eng.trigger_outage(o.stay, o.t_down, o.t_up));
  sc.steps.forEach((st) => {
    try {
      if (st.op === "note") {
        const r = eng.process_paper_note({ note_id: "N", stay_id: st.stay || sc.stay, raw_text: st.text, entered_by: "rn",
          client_retry_token: st.token || "" }, sc.pre, sc.reference_date);
        trace.push({ ok: JSON.parse(JSON.stringify(r)) });
      } else if (st.op === "override") trace.push({ ok: JSON.parse(JSON.stringify(eng.approve_override(st.id, st.who, st.reason))) });
      else if (st.op === "reject") trace.push({ ok: JSON.parse(JSON.stringify(eng.reject_duplicate(st.id, st.who, st.reason))) });
      else if (st.op === "undo") trace.push({ ok: JSON.parse(JSON.stringify(eng.undo_action(st.id, st.who, st.reason))) });
      else if (st.op === "tamper") { eng.audit_log[st.seq - 1].reason = "edited after the fact"; trace.push({ verify: eng.verify_audit_chain() }); }
      else if (st.op === "verify") trace.push({ verify: eng.verify_audit_chain() });
    } catch (e) {
      if (e instanceof E.GuardError) trace.push({ error: [e.name, e.message] });
      else throw e;
    }
  });
  return { trace, audit_log: JSON.parse(JSON.stringify(eng.audit_log)), verify: eng.verify_audit_chain(),
    mar: eng.committed_mar(), undo_records: JSON.parse(JSON.stringify(eng.undo_records)) };
}

let buf = "";
process.stdin.on("data", (d) => { buf += d; });
process.stdin.on("end", () => {
  const c = JSON.parse(buf);
  const out = {
    extract: c.extract.map((x) => E.extract_dose(x.text, x.ref)),
    normalize: c.normalize.map((t) => E.normalize_drug(t)),
    sha: c.sha.map((s) => E.sha256(s)),
    keys: c.keys.map((k) => E.idempotency_key(k[0], k[1], k[2], k[3], k[4])),
    iso: c.iso.map((k) => E.compute_iso14971(k[0], k[1], k[2], k[3])),
    scenarios: c.scenarios.map(scenario),
    naive_batch: c.naive_batch ? E.run_naive_batch(c.naive_batch.pre, c.naive_batch.ref, c.naive_batch.notes, c.naive_batch.guard_results) : [],
  };
  process.stdout.write(JSON.stringify(out));
});
