# Decisions Log

Every place the sources conflicted or the materials were ambiguous, what was
decided and why. Newest entries at the bottom of each section.

## Setup and configuration

### D-001 Client data is not committed

**Ambiguity:** The system must read `./data`, but the package rules say not to
share the package.
**Decision:** `data/` is git-ignored. The client files are supplied at run time
through `DATA_DIR` and mounted read-only into the backend container.
**Why:** The repository may be shared with reviewers. Client data should not
travel with it, and a read-only mount guarantees the system never alters its
inputs.

### D-002 Mock system credentials ship as committed defaults, not in code

**Ambiguity:** The package README lists the environment variables the evaluator
will set (`DATA_DIR`, the three URLs, the model key). The client systems'
credentials are not on that list, but each `API.md` publishes them, and the
systems are to be treated "as the client's production systems".
**Decision:** No credentials or URLs in code or in `docker-compose.yml`. They
live in the committed `.env.example`, which the application reads as its
lowest-priority layer. A local `.env` and shell variables override it.
**Why:** Leaving the credentials out of the repository would break a fresh run
that sets only the variables the README lists. Hard-coding them would treat
production credentials carelessly. These are test credentials already published
for the assessment, so committing them as clearly labelled defaults keeps
`docker compose up` working while the code itself holds no secrets. At a real
client they would live in a secret store and `.env.example` would hold blanks.
