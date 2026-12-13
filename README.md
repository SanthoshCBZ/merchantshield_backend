# Acuris AI API

Python FastAPI backend for the WRM category-field accuracy dashboard.

The original operations screen listed every subscribed schema field and waited
on a nightly cron. This service scores only the designed report categories,
compares first API vs final, and serves issues plus insights on demand.

The Agentic AI crew scrapes a merchant website. A person reviews the report
and shares it with the client. An on-demand comparison checks scraped fields against the
final and marks changed or unchanged values. No cron runs that job. AI writes the analysis and
suggestions. A person must approve those suggestions. Approved work is coded
automatically and pushed to GitHub. Production deploy still requires approval.

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

Put the Atlas URI in `.env` as `MONGO_URI` before starting the API if the demo
should seed MongoDB.
```

Demo login:

- Email: `lijo.john@chargebackzero.com`
- Password: `Accuracy@2026`

Interactive docs: `http://127.0.0.1:8000/docs`

Cloud Run can serve the API and the built dashboard from one service. Set
`DATA_DIR` to a writable folder, `STATIC_DIR` to the built frontend, and
`MONGO_URI` only as a runtime secret.

## Analysis endpoints

All analysis routes need `Authorization: Bearer <token>`.

- `GET /analysis/overview` — accuracy, issues, pending cases
- `GET /analysis/categories` — designed category scores
- `GET /analysis/fields` — field accuracy, optionally `issuesOnly=1`
- `GET /analysis/insights` — narrative findings and next actions
- `GET /analysis/fields/{reportKey}` — one designed field
- `GET /analysis/fields/{reportKey}/rows` — first API vs final rows
- `POST /analysis/score` — score completed cases now, no cron
- `GET /analysis/export` — CSV of the current issue set

## Crew endpoints

All crew routes need `Authorization: Bearer <token>`.

- `GET /crew` — loop, scraper version, OPS queue, insights and feature requests
- `POST /crew/runs` — scrape, write the report and share it with OPS
- `POST /crew/runs/{id}/review` — OPS saves the final report
- `POST /crew/midnight` — compare first report vs OPS final and write insights
- `POST /crew/improvements/{id}/decide` — approve or reject a scraper rule
- `POST /crew/features` — propose a feature; development stays blocked
- `POST /crew/features/{id}/decide` — approve or reject feature development
- `POST /crew/features/{id}/develop` — develop only after human approval
- `POST /crew/deploy` — deploy approved rules and developed features

## Mongo showcase

Set `MONGO_URI` and optional `MONGO_DB` (default `acuris_ai`). The API seeds a
dedicated demo database with clients, cases, comparisons, crew runs and
walkthrough stories. Existing cluster databases are left unchanged.

- `GET /showcase` — Mongo stories, case list and collection counts
- `POST /showcase/seed` — refresh the demo database from the current local store

## Tests

```powershell
py -m pytest
```
