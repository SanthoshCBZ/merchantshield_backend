# MerchantShield Authentication and Comparison API

FastAPI signup/login backed by MongoDB, with a scheduled job that compares raw
snapshots against completed analysis reports.

## Configuration

Set these values in `.env`:

```env
JWT_SECRET_KEY=<private signing secret>
MERCHANTAI_MONGO_URI=mongodb://localhost:27017/
MERCHANTAI_SOURCE_DATABASE=chargebackzero
MERCHANTAI_OWNER_EMAIL=<email registered in user.signup>
MERCHANTAI_COMPARE_BATCH_SIZE=100
```

The API stores accounts in `user.signup` and successful login events in
`user.login`. It stores comparison rows in the separate
`user.comparison_results` collection. The comparison job reads source records
from `raw_analysis_result` and completed reports from `analysis_result` in
`MERCHANTAI_SOURCE_DATABASE`, then stores one result for every comparable field,
including unchanged fields (`difference: "No"`). Its resumable progress is
stored in `user.comparison_processed_reports`. The API creates these output
collections and indexes at startup; result documents are added when a batch is
triggered.

## Run the API (Windows PowerShell)

From the project root, with MongoDB running:

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --env-file .env --host 127.0.0.1 --port 8000
```

Use port `8001` if `8000` is already occupied. The API docs are at
`http://127.0.0.1:8000/docs`.

## Authentication routes

All request bodies use **Body → raw → JSON**.

### Signup

`POST /auth/register`

```json
{
  "email": "alex@example.com",
  "password": "StrongPass123",
  "full_name": "Alex Smith"
}
```

Returns `201 Created` with an access token. Passwords are stored as hashes.

### Login

`POST /auth/login`

```json
{
  "email": "alex@example.com",
  "password": "StrongPass123"
}
```

Returns `200 OK` with a fresh access token. Invalid credentials return `401`.

## Compare API

`GET /scraping/comparisons` is the single comparison endpoint and requires the
Bearer token from signup or login. A request without `batch_id` processes the
next batch of reports, then returns stored field results. Each item includes
`scraped_value` from `raw_analysis_result`, `edited_value` from
`analysis_result`, and `difference: "Yes"` or `"No"`. Workflow metadata is
excluded. Identical values return `"No"`; changed values or fields present on
only one side return `"Yes"`.

The default batch size is 100 reports per API trigger. Set `batch_size` from
1 to 500 to change it. The API returns up to 100 field-result rows per page by
default; `limit` can be set from 1 to 200. For example:

```text
GET http://127.0.0.1:8000/scraping/comparisons
```

Set Authorization to Bearer Token in Postman. The request returns one page of
up to 100 results by default. While paging, pass the
returned `batch_id` and `next_after_id` as `batch_id` and `after_id`. Page
requests with those values only read stored results and do not start another
batch. After finishing the pages, make a new request without `batch_id` to
compare the next batch.

Optional filters include `case_id`, `tag_id`, `tag_name`, `risk_id`, `website`,
`field_name`, and `category`.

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

For equal values, `difference` is `"No"` and `is_different` is `false`.
To return only one kind, use
`GET /scraping/comparisons?difference=Yes` or `?difference=No`.

The first-page GET processes one batch before returning results. The scheduled
job can also process the next batch independently.

## Run one comparison batch

The job processes up to 100 completed reports by default, then exits. It skips
reports already processed unless their `updatedAt` value changes. Each scheduled
run therefore advances up to 100 reports. Run one batch manually from the repository root:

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
