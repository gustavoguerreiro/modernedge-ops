"""HTTP route for the chatbot (A4).

    POST /api/chat   {"question": "...", "history": [{"question", "answer"}, ...]}

Returns the answer, whether the data could answer it, the records it cites
(table, key, the row and its source reference), and every query it ran.
"""

from __future__ import annotations

from functools import lru_cache

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.chat import query as chat_query
from app.chat.agent import ChatAgent, ChatFailed
from app.config import settings
from app.db import get_engine

router = APIRouter(prefix="/api")


class Turn(BaseModel):
    question: str
    answer: str


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    history: list[Turn] = Field(default_factory=list, max_length=20)


@lru_cache(maxsize=1)
def _agent() -> ChatAgent:
    import anthropic

    engine = get_engine()
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=4)
    return ChatAgent(client, settings.anthropic_model, lambda q: chat_query.run(engine, q))


@router.post("/chat")
def chat(body: Question) -> dict:
    if not settings.anthropic_api_key:
        raise HTTPException(503, "The chatbot needs ANTHROPIC_API_KEY (set it in .env)")
    try:
        reply = _agent().ask(body.question, [t.model_dump() for t in body.history])
    except ChatFailed as exc:
        raise HTTPException(502, f"The chatbot could not answer: {exc}") from exc
    return {"answer": reply.answer, "answered": reply.answered, "cited": reply.cited,
            "sources": reply.sources, "queries": reply.queries, "usage": reply.usage}
