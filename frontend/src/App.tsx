import { useState } from "react";
import { BuildingView } from "./pages/BuildingView";
import { Chat } from "./pages/Chat";
import { KpiPanel } from "./pages/KpiPanel";
import { ReviewQueue } from "./pages/ReviewQueue";

// One entry per page.
const PAGES = [
  { id: "buildings", label: "Buildings" },
  { id: "kpis", label: "KPIs" },
  { id: "review", label: "Review queue" },
  { id: "chat", label: "Ask the data" },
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
        {page === "review" && <ReviewQueue />}
        {page === "chat" && <Chat />}
      </main>
    </div>
  );
}
