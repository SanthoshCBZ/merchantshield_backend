# MerchantShield and Acuris AI API

FastAPI backend combining MongoDB-backed signup/login and report comparisons with the WRM category-field accuracy dashboard and agentic crew workflows. The dashboard scores designed report categories, compares first API vs final, and serves issues and insights on demand. The crew scrapes a merchant site, shares reports with OPS, and turns reviewed gaps into scraper or feature proposals; human approval is required before changes are developed or deployed.

## Configuration

The Agentic AI crew scrapes a merchant website. A person reviews the report
and shares it with the client. An on-demand comparison checks scraped fields against the
final and marks changed or unchanged values. No cron runs that job. AI writes the analysis and
suggestions. A person must approve those suggestions. Approved work is coded
automatically and pushed to GitHub. Production deploy still requires approval.

Set the relevant values in `.env`:

```env
JWT_SECRET_KEY=<private signing secret>
MERCHANTAI_MONGO_URI=mongodb://localhost:27017/
MERCHANTAI_SOURCE_DATABASE=chargebackzero
MERCHANTAI_OWNER_EMAIL=<email registered in user.signup>
MERCHANTAI_COMPARE_BATCH_SIZE=100
MONGO_URI=<Atlas URI for the showcase, if used>
MONGO_DB=acuris_ai
```

Authentication accounts and login events are stored in `user.signup` and `user.login`. Comparison results and resumable progress are stored in `user.comparison_results` and `user.comparison_processed_reports`. The API reads raw records from `raw_analysis_result` and completed reports from `analysis_result` in `MERCHANTAI_SOURCE_DATABASE`. The accuracy dashboard uses a local SQLite store. The showcase uses a dedicated demo Mongo database and leaves existing cluster databases unchanged.

## Run locally (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --env-file .env --host 127.0.0.1 --port 8000
```

Interactive docs: `http://127.0.0.1:8000/docs`.

## Authentication routes

All protected routes require `Authorization: Bearer <token>`. Signup and login return an access token; passwords are stored as hashes.

Cloud Run can serve the API and the built dashboard from one service. Set
`DATA_DIR` to a writable folder, `STATIC_DIR` to the built frontend, and
`MONGO_URI` only as a runtime secret.

## Analysis endpoints

All analysis routes require `Authorization: Bearer <token>`.

- `GET /analysis/overview` — accuracy, issues, pending cases
- `GET /analysis/categories` — designed category scores
- `GET /analysis/fields` — field accuracy, optionally `issuesOnly=1`
- `GET /analysis/insights` — narrative findings and next actions
- `GET /analysis/fields/{reportKey}` — one designed field
- `GET /analysis/fields/{reportKey}/rows` — first API vs final rows
- `POST /analysis/score` — score completed cases now, no cron
- `GET /analysis/export` — CSV of the current issue set

Returns `201 Created` with an access token. Passwords are stored as hashes.

## Crew endpoints

All crew routes need `Authorization: Bearer <token>`.

`POST /auth/login`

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

Set `MONGO_URI` and optional `MONGO_DB` (default `acuris_ai`). The API seeds a dedicated demo database with clients, cases, comparisons, crew runs and walkthrough stories. Existing cluster databases are left unchanged.

- `GET /showcase` — Mongo stories, case list and collection counts
- `POST /showcase/seed` — refresh the demo database from the current local store

## Compare API

`GET /scraping/comparisons` is the single comparison endpoint and requires the Bearer token from signup or login. A request without `batch_id` processes the next batch of reports, then returns stored field results. Each item includes `scraped_value` from `raw_analysis_result`, `edited_value` from `analysis_result`, and `difference: "Yes"` or `"No"`. Workflow metadata is excluded. Identical values return `"No"`; changed values or fields present on only one side return `"Yes"`.

The default batch size is 100 reports per API trigger. Set `batch_size` from 1 to 500 to change it. The API returns up to 100 field-result rows per page by default; `limit` can be set from 1 to 200. For example:

```text
GET http://127.0.0.1:8000/scraping/comparisons
```

Set Authorization to Bearer Token in Postman. The request returns one page of up to 100 results by default. While paging, pass the returned `batch_id` and `next_after_id` as `batch_id` and `after_id`. Page requests with those values only read stored results and do not start another batch. After finishing the pages, make a new request without `batch_id` to compare the next batch.

Optional filters include `case_id`, `tag_id`, `tag_name`, `risk_id`, `website`, `field_name`, and `category`.

Example result item:

```json
{
  "field_name": "businessName",
  "scraped_value": "Old Name",
  "edited_value": "New Name",
  "difference": "Yes",
  "is_different": true
}
```

For equal values, `difference` is `"No"` and `is_different` is `false`. To return only one kind, use `GET /scraping/comparisons?difference=Yes` or `?difference=No`.

The first-page GET processes one batch before returning results. The scheduled job can also process the next batch independently.

## Run one comparison batch

The job processes up to 100 completed reports by default, then exits. It skips reports already processed unless their `updatedAt` value changes. Each scheduled run therefore advances up to 100 reports. Run one batch manually from the repository root:

```powershell

```powershell
.\.venv\Scripts\dotenv.exe run -- .\.venv\Scripts\python.exe -m comparison_jobs --batch-size 100
```

Set `MERCHANTAI_OWNER_EMAIL` to the same account used in Postman before running
the job.

## Schedule recurring batches on Windows

In Windows Task Scheduler, create a task with the repository as **Start in**:

- Trigger: repeat every minute (or your preferred interval).
- Program: `D:\Hackathon\merchantshield_backend\.venv\Scripts\dotenv.exe`
- Arguments: `run -- D:\Hackathon\merchantshield_backend\.venv\Scripts\python.exe -m comparison_jobs --batch-size 100`
- If the task is already running: do not start a new instance.

Each run compares the next batch; repeat until the job reports
`"processed_reports": 0`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```
