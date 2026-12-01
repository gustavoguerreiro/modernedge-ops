import { useState } from "react";
import { BuildingView } from "./pages/BuildingView";
import { KpiPanel } from "./pages/KpiPanel";

// One entry per page. The chatbot and review queue are added here
// as they are built.
const PAGES = [
  { id: "buildings", label: "Buildings" },
  { id: "kpis", label: "KPIs" },
] as const;
type PageId = (typeof PAGES)[number]["id"];

export function App() {
  const [page, setPage] = useState<PageId>("buildings");
  return (
    <div className="app">
      <header className="topbar">
        <span className="brand">ModernEdge Operations</span>
        <nav>
          {PAGES.map((p) => (
            <button
              key={p.id}
              className={p.id === page ? "tab active" : "tab"}
              onClick={() => setPage(p.id)}
            >
              {p.label}
            </button>
          ))}
        </nav>
      </header>
      <main>
        {page === "buildings" && <BuildingView />}
        {page === "kpis" && <KpiPanel />}
      </main>
    </div>
  );
}
