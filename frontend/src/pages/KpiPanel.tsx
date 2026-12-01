import { useEffect, useState } from "react";
import { kpiApi, KpiRow, Kpis, Metric, SourceRecord } from "../api";

// The KPI panel (brief, A3). Every figure opens the records it was computed
// from, each with its source file and row.

const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

function dollars(value: string | null): string {
  return value === null ? "—" : money.format(Number(value));
}

function percent(value: string | null): string {
  return value === null ? "—" : `${(Number(value) * 100).toFixed(1)}%`;
}

interface Column {
  label: string;
  metric: Metric;
  show: (row: KpiRow) => string;
}

const OPERATIONS: Column[] = [
  { label: "Contracted", metric: "headcount", show: (r) => String(r.contracted_headcount) },
  { label: "Active", metric: "headcount", show: (r) => String(r.active_headcount) },
  {
    label: "Variance",
    metric: "headcount",
    show: (r) => (r.headcount_variance > 0 ? `+${r.headcount_variance}` : String(r.headcount_variance)),
  },
  { label: "Scheduled shifts", metric: "scheduled_shifts", show: (r) => String(r.scheduled_shifts) },
  { label: "Call-out rate", metric: "scheduled_shifts", show: (r) => percent(r.callout_rate) },
  { label: "Fill rate", metric: "fill_rate", show: (r) => percent(r.fill_rate) },
  { label: "OT hours", metric: "overtime", show: (r) => String(r.overtime_hours) },
  { label: "OT dollars", metric: "overtime", show: (r) => dollars(r.overtime_dollars) },
];

const FINANCIAL: Column[] = [
  { label: "Revenue", metric: "revenue", show: (r) => dollars(r.revenue) },
  { label: "Labor cost", metric: "labor_cost", show: (r) => dollars(r.labor_cost) },
  { label: "Gross margin", metric: "revenue", show: (r) => dollars(r.gross_margin) },
  { label: "Margin %", metric: "revenue", show: (r) => percent(r.gross_margin_pct) },
  {
    label: "Unbilled coverage",
    metric: "unbilled_coverage",
    show: (r) => `${r.unbilled_coverage_count} · ${dollars(r.unbilled_coverage_dollars)}`,
  },
];

interface Drill {
  title: string;
  records: SourceRecord[];
}

export function KpiPanel() {
  const [data, setData] = useState<Kpis | null>(null);
  const [drill, setDrill] = useState<Drill | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    kpiApi.kpis().then(setData).catch((e: Error) => setError(e.message));
  }, []);

  const open = (building: string, column: Column) =>
    kpiApi
      .sources(building, column.metric)
      .then((r) => setDrill({ title: `${building} · ${column.label}: source records`, records: r.records }))
      .catch((e: Error) => setError(e.message));

  const openBucket = (bucket: string) =>
    kpiApi
      .ar(bucket)
      .then((records) => setDrill({ title: `Open receivables · ${bucket}`, records }))
      .catch((e: Error) => setError(e.message));

  if (error) return <p className="error">Could not load the KPIs: {error}</p>;
  if (!data) return <p className="muted">Loading…</p>;

  const calloutsPending = data.buildings.some((b) => b.callout_shifts === null);

  return (
    <section>
      <h1 className="page-title">
        KPIs · {data.period} <span className="muted small">as of {data.as_of}</span>
      </h1>

      <KpiTable title="Operations" columns={OPERATIONS} rows={data.buildings} onOpen={open} />
      {calloutsPending && (
        <p className="muted small">
          Call-out rate is filled in once call-outs from reception and the managers' chat are decided.
        </p>
      )}
      <KpiTable title="Financial" columns={FINANCIAL} rows={data.buildings} onOpen={open} />

      <h2 className="section-title">AR aging</h2>
      <div className="aging">
        {data.ar_aging.map((b) => (
          <button key={b.bucket} className="stat clickable" onClick={() => openBucket(b.bucket)}>
            <div className="stat-value">{dollars(b.open_amount)}</div>
            <div className="muted small">{b.bucket.replace("_", "–")}</div>
          </button>
        ))}
      </div>

      {drill && <DrillDown drill={drill} onClose={() => setDrill(null)} />}
    </section>
  );
}

function KpiTable(props: {
  title: string;
  columns: Column[];
  rows: KpiRow[];
  onOpen: (building: string, column: Column) => void;
}) {
  return (
    <div className="detail">
      <h2>{props.title}</h2>
      <table>
        <thead>
          <tr>
            <th>Building</th>
            {props.columns.map((c) => (
              <th key={c.label}>{c.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {props.rows.map((row) => (
            <tr key={row.building}>
              <td>{row.building}</td>
              {props.columns.map((c) => (
                <td key={c.label}>
                  <button className="cell" onClick={() => props.onOpen(row.building, c)}>
                    {c.show(row)}
                  </button>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DrillDown({ drill, onClose }: { drill: Drill; onClose: () => void }) {
  const keys = drill.records.length ? Object.keys(drill.records[0]) : [];
  return (
    <div className="detail">
      <h2>
        {drill.title}{" "}
        <button className="link" onClick={onClose}>
          Close
        </button>
      </h2>
      {drill.records.length === 0 ? (
        <p className="muted">No records.</p>
      ) : (
        <table>
          <thead>
            <tr>
              {keys.map((k) => (
                <th key={k}>{k.replace(/_/g, " ")}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {drill.records.map((r, i) => (
              <tr key={i}>
                {keys.map((k) => (
                  <td key={k} className={k.startsWith("source") ? "small source" : "small"}>
                    {r[k] === null ? "" : String(r[k])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
