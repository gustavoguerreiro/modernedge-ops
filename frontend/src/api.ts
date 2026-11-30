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
