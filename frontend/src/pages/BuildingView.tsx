import { useEffect, useState } from "react";
import { api, BuildingShift, Period, Person, Shift, ViewQuery } from "../api";

// The building view (brief, A2): for each building and shift, who is
// assigned, punched in and out, out and why, and covering, against
// contracted headcount. Every person shows the record behind them.

const STATUS_LABEL: Record<Person["status"], string> = {
  WORKED: "Worked",
  ON_SITE: "On site",
  LEFT: "Left",
  NOT_ARRIVED: "Not arrived",
  ABSENT: "Absent",
};

function time(value: string | null): string {
  return value ? value.slice(11, 16) : "—";
}

export function BuildingView() {
  const [period, setPeriod] = useState<Period | null>(null);
  const [query, setQuery] = useState<ViewQuery | null>(null);
  const [buildings, setBuildings] = useState<BuildingShift[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<BuildingShift | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Start on the last day with punches.
  useEffect(() => {
    api.period()
      .then((p) => {
        setPeriod(p);
        setQuery({ date: p.default_date, shift: "DAY" });
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!query) return;
    api.buildings(query)
      .then((rows) => {
        setBuildings(rows);
        setError(null);
        setSelected((current) => current ?? rows[0]?.building ?? null);
      })
      .catch((e: Error) => setError(e.message));
  }, [query]);

  useEffect(() => {
    if (!query || !selected) return;
    api.building(selected, query).then(setDetail).catch((e: Error) => setError(e.message));
  }, [query, selected]);

  if (error) return <p className="error">Could not load the building view: {error}</p>;
  if (!period || !query) return <p className="muted">Loading…</p>;

  const update = (change: Partial<ViewQuery>) => setQuery({ ...query, ...change });

  return (
    <section>
      <div className="controls">
        <label>
          Date
          <input
            type="date"
            value={query.date}
            min={period.start_date}
            max={period.end_date}
            onChange={(e) => e.target.value && update({ date: e.target.value, at: undefined })}
          />
        </label>
        <div className="segmented" role="group" aria-label="Shift">
          {(["DAY", "NIGHT"] as Shift[]).map((s) => (
            <button
              key={s}
              className={query.shift === s ? "active" : ""}
              onClick={() => update({ shift: s, at: undefined })}
            >
              {s === "DAY" ? "Day 07:00–15:00" : "Night 16:00–00:00"}
            </button>
          ))}
        </div>
        <label>
          Live at
          <input
            type="datetime-local"
            value={query.at ?? ""}
            onChange={(e) => update({ at: e.target.value || undefined })}
          />
        </label>
        {query.at && (
          <button className="link" onClick={() => update({ at: undefined })}>
            Whole shift
          </button>
        )}
      </div>

      {buildings.length > 0 && !buildings[0].scheduled && (
        <p className="muted">No shifts are scheduled on weekends.</p>
      )}

      <div className="cards">
        {buildings.map((b) => (
          <button
            key={b.building}
            className={b.building === selected ? "card selected" : "card"}
            onClick={() => setSelected(b.building)}
          >
            <div className="card-title">{b.building}</div>
            <div className="muted small">{b.client}</div>
            <div className="headcount">
              <strong>{b.summary.present}</strong> / {b.summary.contracted_posts} posts filled
            </div>
            <div className="chips">
              {b.summary.absent > 0 && <span className="chip warn">{b.summary.absent} out</span>}
              {b.summary.covering > 0 && <span className="chip info">{b.summary.covering} covering</span>}
              {b.summary.open_posts > 0 && <span className="chip bad">{b.summary.open_posts} open</span>}
              {b.summary.unscheduled > 0 && (
                <span className="chip bad">{b.summary.unscheduled} unscheduled</span>
              )}
            </div>
          </button>
        ))}
      </div>

      {detail && <Detail view={detail} />}
    </section>
  );
}

function Detail({ view }: { view: BuildingShift }) {
  const s = view.summary;
  return (
    <div className="detail">
      <h2>
        {view.building} · {view.shift === "DAY" ? "Day" : "Night"} shift · {view.date}
        {view.at && <span className="muted"> · at {view.at.replace("T", " ").slice(0, 16)}</span>}
      </h2>
      <div className="stats">
        <Stat label="Contracted posts" value={s.contracted_posts} />
        <Stat label="Assigned" value={s.assigned} />
        <Stat label="Present" value={s.present} />
        <Stat label="Out" value={s.absent} />
        <Stat label="Covering" value={s.covering} />
        <Stat label="Open posts" value={s.open_posts} />
      </div>

      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th>Role</th>
            <th>Status</th>
            <th>In</th>
            <th>Out</th>
            <th>Why / covering for</th>
            <th>Source</th>
          </tr>
        </thead>
        <tbody>
          {view.people?.map((p) => (
            <tr key={`${p.role}-${p.employee_id}`}>
              <td>
                {p.name}
                <div className="muted small">
                  {p.employee_id} · {p.job_class}
                </div>
              </td>
              <td>{p.role.toLowerCase()}</td>
              <td>
                <span className={`status ${p.status.toLowerCase()}`}>{STATUS_LABEL[p.status]}</span>
              </td>
              <td>{time(p.first_in)}</td>
              <td>{time(p.last_out)}</td>
              <td>
                {p.covering_for
                  ? `Covering ${p.covering_for}${p.fill_type === "OT" ? " (overtime)" : ""}`
                  : p.why ?? ""}
              </td>
              <td className="small source">
                {p.punch_ref && <div>punch {p.punch_ref}</div>}
                {p.posting_id && <div>dispatch {p.posting_id}</div>}
                {p.absence_ref && <div>call-out {p.absence_ref}</div>}
                {p.assignment_source && p.assignment_source !== "hr_roster" && (
                  <div>assignment {p.assignment_source}</div>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {view.unfilled_postings.length > 0 && (
        <>
          <h3>Unfilled postings</h3>
          <ul>
            {view.unfilled_postings.map((u) => (
              <li key={u.posting_id}>
                {u.posting_id}: {u.reason.toLowerCase()} for {u.absent ?? "unknown"}, {u.status.toLowerCase()}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="stat">
      <div className="stat-value">{value}</div>
      <div className="muted small">{label}</div>
    </div>
  );
}
