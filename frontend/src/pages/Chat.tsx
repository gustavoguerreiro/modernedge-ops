import { FormEvent, useState } from "react";
import { ChatQuery, ChatRecord, ChatReply, ChatTurn, chatApi } from "../api";

// The chatbot (brief, A4). Answers come from the data only: each one lists
// the records it relies on (table, key, the row and where it came from) and
// every query that was run. When the data cannot answer, it says so.

const EXAMPLES = [
  "Which building had the lowest gross margin, and how much was it?",
  "Who called out at Corlett Building on 2026-10-19, and how was it coded?",
  "How much coverage was not billed, by building?",
  "What is the weather forecast for Meridian One?",
];

interface Exchange {
  question: string;
  reply?: ChatReply;
  error?: string;
}

export function Chat() {
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);

  const ask = (text: string) => {
    const q = text.trim();
    if (q.length < 2 || busy) return;
    // Earlier answered turns go along, so follow-up questions have context.
    const history: ChatTurn[] = exchanges
      .filter((e) => e.reply)
      .map((e) => ({ question: e.question, answer: e.reply!.answer }));
    const index = exchanges.length;
    setExchanges((all) => [...all, { question: q }]);
    setQuestion("");
    setBusy(true);
    chatApi
      .ask(q, history)
      .then((reply) => setExchanges((all) => all.map((e, i) => (i === index ? { ...e, reply } : e))))
      .catch((err: Error) => setExchanges((all) => all.map((e, i) => (i === index ? { ...e, error: err.message } : e))))
      .finally(() => setBusy(false));
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    ask(question);
  };

  return (
    <>
      <h1 className="page-title">Ask the data</h1>
      <p className="muted">
        Answers come only from the resolved records, and link the records they rely on. If the data does not
        hold the answer, the chatbot says so.
      </p>
      {exchanges.length === 0 && (
        <div className="examples">
          {EXAMPLES.map((e) => (
            <button key={e} className="chip info" onClick={() => ask(e)}>
              {e}
            </button>
          ))}
        </div>
      )}

      <div className="chat">
        {exchanges.map((e, i) => (
          <div key={i} className="chat">
            <div className="chat-q">{e.question}</div>
            {!e.reply && !e.error && <p className="muted">Looking it up…</p>}
            {e.error && <p className="error">{e.error}</p>}
            {e.reply && <Answer reply={e.reply} />}
          </div>
        ))}
      </div>

      <form className="chat-form" onSubmit={submit}>
        <input
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about buildings, people, call-outs, payroll, billing…"
          maxLength={1000}
        />
        <button className="primary" disabled={busy || question.trim().length < 2}>
          Ask
        </button>
      </form>
    </>
  );
}

function Answer({ reply }: { reply: ChatReply }) {
  return (
    <div className="detail chat-a">
      {!reply.answered && <span className="chip warn">The data cannot answer this</span>}
      {reply.answered && !reply.cited && (
        <span className="chip bad">Not linked to any record: treat with care</span>
      )}
      <p>{reply.answer}</p>

      {reply.sources.length > 0 && (
        <>
          <div className="muted small">Sources</div>
          <ul className="sources small">
            {reply.sources.map((s) => (
              <li key={s.ref}>{s.kind === "record" ? <RecordSource source={s} /> : <QuerySource source={s} />}</li>
            ))}
          </ul>
        </>
      )}

      {reply.queries.length > 0 && (
        <details className="small">
          <summary className="muted">
            How it was found: {reply.queries.length} {reply.queries.length === 1 ? "query" : "queries"}
          </summary>
          <ul className="sources">
            {reply.queries.map((q) => (
              <li key={q.ref}>
                <QuerySource source={q} />
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="muted small">
        {reply.usage.input_tokens ?? 0} input / {reply.usage.output_tokens ?? 0} output tokens
        {reply.usage.cache_read_input_tokens ? ` (${reply.usage.cache_read_input_tokens} from cache)` : ""}
      </div>
    </div>
  );
}

// A record: table and key, then where it came from (client file and row, or
// the system record), with the full row on demand.
function RecordSource({ source }: { source: ChatRecord }) {
  const key = Object.values(source.key).join(" · ");
  const origin = source.row.source_ref ?? source.row.source_file ?? source.row.covering_attendance;
  return (
    <details>
      <summary>
        <span className="source">{source.ref}</span> {source.table} <strong>{key}</strong>
        {origin ? <span className="source"> ← {String(origin)}</span> : null}
      </summary>
      <pre className="record">{JSON.stringify(source.row, null, 2)}</pre>
    </details>
  );
}

function QuerySource({ source }: { source: ChatQuery }) {
  return (
    <details>
      <summary>
        <span className="source">{source.ref}</span> {source.table}: {source.row_count} row
        {source.row_count === 1 ? "" : "s"}
        {source.truncated ? " (more not shown)" : ""}
      </summary>
      <pre className="record">{JSON.stringify(source.query, null, 2)}</pre>
    </details>
  );
}
