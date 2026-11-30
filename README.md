# ModernEdge Operations Platform

Data spine and automated call-out flow for a unionized commercial building
services client. It ingests the client's files and systems into Postgres,
resolves one record per employee, building, department and client, computes
operational and financial KPIs, turns call-outs into payroll absences, and
generates coverage backup notes for cost-plus clients.

> Work in progress. Sections below are filled in as the system is built.

## Quick start

```bash
cp .env.example .env          # add ANTHROPIC_API_KEY
# put the client files in ./data (or point DATA_DIR elsewhere)
docker compose up --build
```

The client systems (payroll, dispatch, finance) must be reachable at
`PAYROLL_URL`, `DISPATCH_URL` and `FINANCE_URL`.

Outputs are written to `./output`.

## Architecture

_TBD_

## Tests

_TBD_

## How margin and unbilled coverage are calculated

_TBD_

## Deferred

_TBD_
