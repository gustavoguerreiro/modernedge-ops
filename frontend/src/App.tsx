import { useState } from "react";
import { BuildingView } from "./pages/BuildingView";

// One entry per page. The KPI panel, chatbot and review queue are added here
// as they are built.
const PAGES = [{ id: "buildings", label: "Buildings" }] as const;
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
      <main>{page === "buildings" && <BuildingView />}</main>
    </div>
  );
}
