# CarCam Backend MVP (v1.1)

Backend service for **CarCam**, built with **Python + FastAPI** and packaged in Docker with `ffmpeg` for cloud deployment. Clients create an analysis resource, upload one or more photos/videos, lock uploads to trigger asynchronous processing, and poll for structured damage observations, recommended next steps, and rough repair cost ranges.

---

## API Endpoints

| Method & Path | Purpose | Success Status |
| :--- | :--- | :--- |
| `GET /health` | Health check and feature flag status (`gemini_enabled`, `auth_required`) | `200 OK` |
| `POST /v1/analysis` | Create a new analysis resource and return `analysisId` | `201 Created` |
| `POST /v1/analysis/:analysisId/media` | Upload a single photo or video (`file` in `multipart/form-data`); repeatable until `/process` | `201 Created` |
| `POST /v1/analysis/:analysisId/process` | Stop/lock uploads and start asynchronous frame extraction + AI analysis | `202 Accepted` |
| `GET /v1/analysis/:analysisId/results` | Poll current state (`created`, `uploading`, `processing`, `done`, `failed`) and fetch results | `200 OK` |

Interactive OpenAPI / Swagger documentation is automatically served at `https://<your-domain>/docs`.

---

## Step 1: Set Up Supabase (Database & Private Storage)

CarCam uses Supabase for both **Postgres** (analysis state and metadata) and **private Object Storage** (uploaded photos and videos).

1. Create a new project in [Supabase](https://supabase.com).
2. **Create the private storage bucket:**
   - Go to **Storage → New bucket**.
   - Name it `carcam-media` (or set `SUPABASE_STORAGE_BUCKET` to your chosen name).
   - Leave **Public bucket = OFF** (media must remain private).
3. **Create the database tables:**
   - Go to **SQL Editor → New query**.
   - Paste the contents of [`migrations/001_init.sql`](migrations/001_init.sql) and click **Run**.
4. **Collect your credentials:**
   - `SUPABASE_URL`: **Project Settings → Data API / API** (e.g., `https://<project-ref>.supabase.co`).
   - `SUPABASE_SERVICE_ROLE_KEY`: **Project Settings → API Keys** (secret server-only key—never expose to mobile clients).
   - `DATABASE_URL`: **Connect / Project Settings → Database → Connection string (URI)**. Use the Transaction Pooler URI (port `6543`) or Direct URI and replace `[YOUR-PASSWORD]` with your database password.

---

## Step 2: Deploy to the Cloud (Railway Recommended, or Render)

This service is designed to run 100% in the cloud with **zero local setup**. Because `POST /v1/analysis/:analysisId/process` runs background processing after returning `202 Accepted` and video uploads can reach `100 MB`, deploy on an **always-on container PaaS** rather than request-scoped serverless functions.

### Option A: Deploy on Railway (Recommended)
1. Sign in to [Railway](https://railway.app) and connect your GitHub account.
2. Click **New Project → Deploy from GitHub repo** and select this repository.
3. Railway automatically detects [`Dockerfile`](Dockerfile) and [`railway.toml`](railway.toml) and enables **GitHub auto-deploy** on pushes to `main`.
4. Open your service's **Variables** tab and add the environment variables listed in the table below.
5. Open **Settings → Networking → Generate Domain** to get your public `https://<app>.up.railway.app` URL.

### Option B: Deploy on Render
1. Sign in to [Render](https://render.com) and click **New → Web Service**.
2. Connect this GitHub repository and select **Docker** as the runtime (choose an always-on instance such as **Starter** so background tasks aren't interrupted by free-tier sleep).
3. Add the environment variables from the table below in the **Environment** tab.
4. Once deployed, Render provides your public `https://<app>.onrender.com` URL.

### Environment Variables Reference

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `DATABASE_URL` | Yes | — | Supabase Postgres connection string |
| `SUPABASE_URL` | Yes | — | Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes | — | Supabase service-role secret key |
| `SUPABASE_STORAGE_BUCKET` | No | `carcam-media` | Private Supabase Storage bucket name |
| `GEMINI_ENABLED` | No | `false` | Set `true` to enable Google Gemini AI analysis |
| `GEMINI_API_KEY` | When enabled | — | Google AI Studio API key |
| `GEMINI_MODEL` | No | `gemini-2.5-flash` | Gemini multimodal model ID |
| `AUTH_REQUIRED` | No | `false` | Set `true` before production launch to require Bearer JWTs |
| `SUPABASE_JWT_SECRET` | When auth enabled | — | Supabase JWT Secret for HS256 token verification |
| `MAX_PHOTO_SIZE_BYTES` | No | `15728640` (15 MB) | Max size per uploaded photo |
| `MAX_VIDEO_SIZE_BYTES` | No | `104857600` (100 MB) | Max size per uploaded video |
| `MAX_VIDEO_DURATION_SECONDS` | No | `120` | Max video length in seconds |
| `MAX_MEDIA_PER_ANALYSIS` | No | `10` | Max uploaded files per `analysisId` |
| `VIDEO_FRAME_COUNT` | No | `6` | Representative frames extracted per video |
| `RATE_LIMIT_REQUESTS_PER_MINUTE` | No | `60` | Per-client sliding-window request limit (`429` when exceeded) |

### Verify Deployment
Open `https://<your-public-domain>/health` — you should see:
```json
{"status":"ok","gemini_enabled":false,"auth_required":false}
```
Open `https://<your-public-domain>/docs` to test endpoints directly from your browser.

---

## Step 3: Configure & Enable Google Gemini AI

Google Gemini (`google-genai`) is already integrated in [`app/services/ai_analyzer.py`](app/services/ai_analyzer.py) and is **disabled by default** (`GEMINI_ENABLED=false`).

- **While disabled:** Creating an analysis, uploading photos/videos, locking uploads, downloading media from Supabase, and extracting `ffmpeg` video frames all run normally—then processing stops at the AI step and sets `status: "failed"` with an explicit `GEMINI_ENABLED=false` message.
- **To turn Gemini on (no code changes needed):**
  1. Go to [Google AI Studio](https://aistudio.google.com) and create an API key.
  2. In your Railway or Render **Variables** panel, set:
     - `GEMINI_ENABLED=true`
     - `GEMINI_API_KEY=<your-api-key>`
     - *(Optional)* `GEMINI_MODEL=gemini-2.5-flash`
  3. Let the service redeploy with the updated variables.
  4. Any previously `failed` analysis can be retried immediately by calling `POST /v1/analysis/:analysisId/process` without re-uploading media.

---

## Step 4: Enable Production Authentication (Before Public Launch)

By default (`AUTH_REQUIRED=false`), endpoints are open for initial integration testing. Before production launch:
1. In Supabase, go to **Project Settings → API → JWT Settings** and copy your **JWT Secret**.
2. Set `AUTH_REQUIRED=true` and `SUPABASE_JWT_SECRET=<your-jwt-secret>` in Railway/Render.
3. Requests must then include `Authorization: Bearer <supabase-access-token>`; unauthenticated requests receive `401 Unauthorized`, and users can only access analyses matching their `sub` (`user_id`).

---

## Example 4-Step API Walkthrough (`curl`)

```bash
BASE_URL="https://<your-public-domain>"

# 1. Create an analysis
curl -X POST "$BASE_URL/v1/analysis" \
  -H "Content-Type: application/json" \
  -d '{"vehicle_year": 2018, "vehicle_make": "Toyota", "vehicle_model": "Camry", "user_description": "Cracked front bumper"}'

# 2. Upload one or more photos/videos (repeat as needed)
curl -X POST "$BASE_URL/v1/analysis/<analysisId>/media" \
  -F "file=@bumper_photo.jpg"

curl -X POST "$BASE_URL/v1/analysis/<analysisId>/media" \
  -F "file=@walkaround.mp4"

# 3. Stop uploads and start processing
curl -X POST "$BASE_URL/v1/analysis/<analysisId>/process"

# 4. Poll for status and results
curl "$BASE_URL/v1/analysis/<analysisId>/results"
```

---

## Project Structure & Testing

```text
app/
├── main.py                  # FastAPI app, lifespan, /health, error handlers
├── config.py                # Environment configuration
├── errors.py                # HTTP 400/401/404/409/413/415/429 domain exceptions
├── db/repository.py         # Postgres (Supabase) + in-memory test repository
├── routes/analysis.py       # /v1/analysis endpoints
├── schemas/analysis.py      # Pydantic request/response/AI output schemas
├── security/
│   ├── auth.py              # HS256 JWT verification
│   └── rate_limit.py        # Sliding-window rate limiter
└── services/
    ├── ai_analyzer.py       # Google Gemini vision analyzer
    ├── media.py             # Magic-byte validation, ffprobe, ffmpeg frames
    ├── pipeline.py          # Async processing orchestration
    └── storage.py           # Private Supabase Storage client
migrations/
└── 001_init.sql             # Supabase Postgres schema
tests/                       # Unit & FastAPI HTTP integration tests
```

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs `pytest -v` on every push and pull request to `main`.
