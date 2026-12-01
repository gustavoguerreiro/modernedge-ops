import { useEffect, useState } from "react";
import { AuditRow, PayrollCode, ReviewItem, ReviewQueueData, reviewApi } from "../api";

// The review queue (brief, B6). Absences the rules held, each with the
// message as written and the reason it was held. A reviewer writes it to
// payroll with a code, or dismisses it, and must say why. Below, the payroll
// audit log: every request sent to payroll and what payroll answered.

const STATE_LABEL: Record<ReviewItem["state"], string> = {
  open: "Needs a decision",
  written: "Written by a reviewer",
  dismissed: "Dismissed",
  issue: "Payroll issue",
};

const STATE_CLASS: Record<ReviewItem["state"], string> = {
  open: "warn",
  written: "ok",
  dismissed: "muted",
  issue: "bad",
};

export function ReviewQueue() {
  const [queue, setQueue] = useState<ReviewQueueData | null>(null);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    Promise.all([reviewApi.queue(), reviewApi.audit(100)])
      .then(([q, a]) => {
        setQueue(q);
        setAudit(a);
      })
      .catch((e: Error) => setError(e.message));

  useEffect(() => {
    load();
  }, []);

  if (error) return <p className="error">Could not load the review queue: {error}</p>;
  if (!queue) return <p className="muted">Loading…</p>;

  // Open items first; the rest keep their date order.
  const items = [...queue.items].sort((a, b) => Number(b.state === "open") - Number(a.state === "open"));
  const open = items.filter((i) => i.state === "open").length;

  return (
    <>
      <h1 className="page-title">Review queue</h1>
      <p className="muted">
        {open} of {items.length} need a decision. Absences the rules could decide are written to payroll
        automatically; these are the ones a person must look at.
        {queue.dry_run && <strong> Payroll dry run is on: decisions are recorded, nothing is sent.</strong>}
      </p>
      {items.length === 0 && <p className="muted">Nothing to review.</p>}
      <div className="review-list">
        {items.map((item) => (
          <ReviewCard key={`${item.source}|${item.source_ref}`} item={item} codes={queue.codes} onDone={load} />
        ))}
      </div>

      <h2 className="section-title">Payroll audit log</h2>
      <p className="muted small">The latest {audit.length} entries, newest first. Every request is logged before it is sent.</p>
      <div className="detail">
        <table>
          <thead>
            <tr>
              <th>When</th>
              <th>Action</th>
              <th>Absence</th>
              <th>Employee</th>
              <th>Date</th>
              <th>Code</th>
              <th>Submission</th>
              <th>Detail</th>
            </tr>
          </thead>
          <tbody>
            {audit.map((row) => (
              <tr key={row.id}>
                <td className="small">{new Date(row.at).toLocaleString()}</td>
                <td>
                  {row.action}
                  {row.dry_run && <span className="chip info"> dry run</span>}
                </td>
                <td className="source">{row.source ? `${row.source} ${row.source_ref}` : "—"}</td>
                <td>{row.employee_id ?? "—"}</td>
                <td>{row.date ?? "—"}</td>
                <td>{row.code ?? "—"}</td>
                <td className="source">{row.submission_id ?? "—"}</td>
                <td className="small">{row.detail ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function ReviewCard({ item, codes, onDone }: { item: ReviewItem; codes: PayrollCode[]; onDone: () => void }) {
  const [code, setCode] = useState(item.code ?? codes[0]?.code ?? "");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<string | null>(null);

  const canWrite = item.employee_id !== null && item.date !== null;

  const submit = (action: "WRITE" | "DISMISS") => {
    setBusy(true);
    setResult(null);
    reviewApi
      .decide({ source: item.source, source_ref: item.source_ref, action, code: action === "WRITE" ? code : null, note })
      .then((r) => {
        const where = r.submission_id ? ` as ${r.submission_id} (${r.final_status})` : "";
        setResult(`${r.decision === "written" ? "Written" : "Held"}${where}${r.dry_run ? " — dry run" : ""}`);
        onDone();
      })
      .catch((e: Error) => setResult(e.message))
      .finally(() => setBusy(false));
  };

  return (
    <div className="detail review-card">
      <div className="review-head">
        <div>
          <strong>{item.full_name ?? "Employee not identified"}</strong>
          <span className="muted">
            {" "}
            · {item.date ?? "date unknown"} {item.shift ? `· ${item.shift}` : ""}{" "}
            {item.building_name ? `· ${item.building_name}` : ""}
          </span>
        </div>
        <span className={`chip ${STATE_CLASS[item.state]}`}>{STATE_LABEL[item.state]}</span>
      </div>

      <p>
        <span className="muted">{item.decision === "written" ? "Written: " : "Held: "}</span>
        {item.reason}
      </p>
      {item.issues.length > 0 && (
        <ul className="small">
          {item.issues.map((i) => (
            <li key={i.issue}>
              {i.issue} <span className="muted">→ {i.action_taken}</span>
            </li>
          ))}
        </ul>
      )}

      {item.message && (
        <blockquote className="quote">
          {item.message.text}
          <div className="muted small">
            {item.message.sender ?? "unknown sender"} · {item.message.channel} · {item.message.at}
            {item.message.vm_received && ` · voicemail received ${item.message.vm_received}`} ·{" "}
            <span className="source">{item.message.ref}</span>
          </div>
        </blockquote>
      )}

      <div className="facts small">
        <span>Rules' code: <strong>{item.code ?? "—"}</strong></span>
        <span>Reason: {item.absence_reason?.toLowerCase().replace("_", " ") ?? "—"}</span>
        <span>
          Notice: {item.notice_hours ?? "—"}h ({item.received_basis?.toLowerCase().replace("_", " ") ?? "—"})
        </span>
        <span>Employee match: {item.employee_match ?? "—"}</span>
        <span>Confidence: {item.confidence ?? "—"}</span>
        {item.submission_id && <span>Payroll: {item.submission_id} {item.final_status}</span>}
      </div>

      {item.review && (
        <p className="small">
          <span className="muted">Reviewer, {new Date(item.review.reviewed_at).toLocaleString()}: </span>
          {item.review.action === "WRITE" ? `write as ${item.review.code}` : "dismiss"} — {item.review.note}
        </p>
      )}

      {item.state === "open" && (
        <div className="controls review-form">
          <label>
            Code
            <select value={code} onChange={(e) => setCode(e.target.value)} disabled={!canWrite}>
              {codes.map((c) => (
                <option key={c.code} value={c.code}>
                  {c.code} — {c.description}
                </option>
              ))}
            </select>
          </label>
          <label className="grow">
            Why (kept with the decision)
            <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. logged at 12:45, under 4h notice" />
          </label>
          <button className="primary" disabled={busy || !canWrite || note.trim().length < 3} onClick={() => submit("WRITE")}>
            Write to payroll
          </button>
          <button disabled={busy || note.trim().length < 3} onClick={() => submit("DISMISS")}>
            Dismiss
          </button>
        </div>
      )}
      {!canWrite && item.state === "open" && (
        <p className="muted small">The employee or the date is unknown, so this can only be dismissed here.</p>
      )}
      {result && <p className="small">{result}</p>}
    </div>
  );
}
