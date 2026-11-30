"""HTTP API consumed by the React interface."""

from fastapi import FastAPI

app = FastAPI(title="ModernEdge Operations Platform")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}
