// Types and calls for the backend API. The shapes mirror backend/app/views.

export type Shift = "DAY" | "NIGHT";
export type Role = "ASSIGNED" | "COVERING" | "UNSCHEDULED";
export type Status = "WORKED" | "ABSENT" | "ON_SITE" | "LEFT" | "NOT_ARRIVED";

export interface Period {
  period: string;
  start_date: string;
  end_date: string;
  default_date: string;
}

export interface Summary {
  contracted_posts: number;
  assigned: number;
  present: number;
  absent: number;
  covering: number;
  unscheduled: number;
  open_posts: number;
}

export interface Person {
  employee_id: string;
  name: string;
  job_class: string | null;
  role: Role;
  status: Status;
  first_in: string | null;
  last_out: string | null;
  punch_ref: string | null; // clock file and row of the first punch
  why?: string | null;
  posting_id?: string | null;
  fill_type?: string | null;
  covering_for?: string | null;
  assignment_source?: string | null; // hr_roster or the personnel form applied
  absence_ref?: string | null; // the call-out message: reception_log row or chat timestamp
  absence_code?: string | null; // payroll code decided for it
  absence_decision?: "WRITE" | "HOLD" | null;
}

export interface UnfilledPosting {
  posting_id: string;
  status: string;
  reason: string;
  absent: string | null;
}

export interface BuildingShift {
  building: string;
  client: string;
  date: string;
  shift: Shift;
  scheduled: boolean;
  at: string | null;
  summary: Summary;
  people?: Person[]; // only on the single-building call
  unfilled_postings: UnfilledPosting[];
}

export interface ViewQuery {
  date: string;
  shift: Shift;
  at?: string; // local date-time, e.g. 2026-10-30T18:00
}

async function get<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail ?? `${response.status} ${response.statusText}`);
  }
  return response.json() as Promise<T>;
}

function params(q: ViewQuery): string {
  const p = new URLSearchParams({ date: q.date, shift: q.shift });
  if (q.at) p.set("at", q.at);
  return p.toString();
}

export const api = {
  period: () => get<Period>("/api/period"),
  buildings: (q: ViewQuery) => get<BuildingShift[]>(`/api/buildings?${params(q)}`),
  building: (name: string, q: ViewQuery) =>
    get<BuildingShift>(`/api/buildings/${encodeURIComponent(name)}?${params(q)}`),
};

// --- KPI panel -------------------------------------------------------------

// Decimal figures arrive as strings ("1937.40") so no precision is lost.
export interface KpiRow {
  building: string;
  contracted_headcount: number;
  active_headcount: number;
  headcount_variance: number;
  scheduled_shifts: number;
  callout_shifts: number | null; // null until call-outs are decided (Part B)
  callout_rate: string | null;
  fill_rate: string | null;
  overtime_hours: number;
  overtime_dollars: string;
  revenue: string;
  labor_cost: string;
  gross_margin: string;
  gross_margin_pct: string | null;
  unbilled_coverage_count: number;
  unbilled_coverage_dollars: string;
}

export interface AgingBucket {
  bucket: string;
  open_amount: string;
}

export interface Kpis {
  period: string;
  as_of: string;
  buildings: KpiRow[];
  ar_aging: AgingBucket[];
}

export type Metric =
  | "headcount"
  | "scheduled_shifts"
  | "fill_rate"
  | "overtime"
  | "revenue"
  | "labor_cost"
  | "unbilled_coverage";

export type SourceRecord = Record<string, string | number | boolean | null>;

export const kpiApi = {
  kpis: () => get<Kpis>("/api/kpis"),
  sources: (building: string, metric: Metric) =>
    get<{ records: SourceRecord[] }>(
      `/api/kpis/${encodeURIComponent(building)}/sources?metric=${metric}`,
    ),
  ar: (bucket: string) => get<SourceRecord[]>(`/api/ar?bucket=${bucket}`),
};

// --- Review queue and payroll audit (B6) --------------------------------------

export interface PayrollCode {
  code: string;
  description: string | null;
  paid: boolean | null;
}

// The call-out message as written, and where it is in the source.
export interface CalloutMessage {
  text: string;
  sender: string | null;
  at: string;
  channel: string | null;
  vm_received: string | null;
  ref: string;
}

export interface Review {
  action: "WRITE" | "DISMISS";
  code: string | null;
  note: string;
  reviewed_at: string;
}

export interface PayrollIssue {
  issue: string;
  action_taken: string;
  confidence: number;
}

// open: waits for a reviewer; written / dismissed: a reviewer decided;
// issue: written by the rules, but payroll flagged something.
export type ReviewState = "open" | "written" | "dismissed" | "issue";

export interface ReviewItem {
  source: string;
  source_ref: string;
  employee_id: number | null; // payroll's ID
  date: string | null;
  code: string | null; // the code the rules would give
  decision: "written" | "held_for_review";
  submission_id: string | null;
  final_status: string | null;
  reason: string | null; // why it is held, or why this code
  issues: PayrollIssue[];
  hr_employee_id: string | null;
  full_name: string | null;
  building_name: string | null;
  shift: string | null;
  absence_reason: string | null;
  reason_detail: string | null;
  received_at: string | null;
  received_basis: string | null;
  notice_hours: number | null;
  confidence: number | null;
  employee_match: string | null;
  state: ReviewState;
  review: Review | null;
  message: CalloutMessage | null;
}

export interface ReviewQueueData {
  dry_run: boolean;
  codes: PayrollCode[];
  items: ReviewItem[];
}

export interface AuditRow {
  id: number;
  run_id: string;
  at: string;
  dry_run: boolean;
  action: string;
  source: string | null;
  source_ref: string | null;
  employee_id: number | null;
  date: string | null;
  code: string | null;
  submission_id: string | null;
  detail: string | null;
}

export interface ReviewDecision {
  source: string;
  source_ref: string;
  action: "WRITE" | "DISMISS";
  code: string | null;
  note: string;
}

export interface DecisionResult {
  decision: string;
  submission_id: string | null;
  final_status: string | null;
  reason: string;
  dry_run: boolean;
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    const message = typeof detail.detail === "string" ? detail.detail : `${response.status} ${response.statusText}`;
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export const reviewApi = {
  queue: () => get<ReviewQueueData>("/api/review"),
  decide: (decision: ReviewDecision) => post<DecisionResult>("/api/review", decision),
  audit: (limit = 100) => get<AuditRow[]>(`/api/payroll/audit?limit=${limit}`),
};

// --- Chatbot (A4) ---------------------------------------------------------------

// A query the chatbot ran, and how many rows it returned.
export interface ChatQuery {
  ref: string; // Q1, Q2, ...
  kind: "query";
  table: string;
  query: Record<string, unknown>;
  row_count: number;
  truncated: boolean;
}

// A record the answer relies on: its table, the columns that identify it,
// and the whole row (with its source_ref / source_file where it has one).
export interface ChatRecord {
  ref: string; // R1, R2, ...
  kind: "record";
  table: string;
  key: Record<string, unknown>;
  row: Record<string, unknown>;
}

export interface ChatReply {
  answer: string;
  answered: boolean; // false: the data cannot answer the question
  cited: boolean; // the answer links at least one record or query
  sources: (ChatRecord | ChatQuery)[];
  queries: ChatQuery[];
  usage: Record<string, number>;
}

export interface ChatTurn {
  question: string;
  answer: string;
}

export const chatApi = {
  ask: (question: string, history: ChatTurn[]) => post<ChatReply>("/api/chat", { question, history }),
};
