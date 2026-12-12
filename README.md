# Acuris AI API

Python FastAPI backend for the WRM category-field accuracy dashboard.

The original operations screen listed every subscribed schema field and waited
on a nightly cron. This service scores only the designed report categories,
compares first API vs final, and serves issues plus insights on demand.

## Run locally

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Demo login:

- Email: `lijo.john@chargebackzero.com`
- Password: `Accuracy@2026`

Interactive docs: `http://127.0.0.1:8000/docs`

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

## Tests

```powershell
py -m pytest
```
