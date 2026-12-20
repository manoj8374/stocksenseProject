# StockSense

An AI assistant for the Indian stock market: live index dashboard, market chat, an AI-written
daily market report, and watchlist alerts.

| Part | Folder | Stack |
|---|---|---|
| Backend API | `Stock_Sense/msg_rag/` | FastAPI, Groq LLM, Qdrant, fastembed, Yahoo Finance |
| Dashboard | `marketmosaic-dashboard/` | React, TypeScript, Vite, Tailwind, shadcn/ui |

## Features

- **Dashboard** - NIFTY 50, BANK NIFTY and SENSEX levels with 30-day charts.
- **Chat** - stock / index / crypto / commodity prices with charts, company news, market news,
  GDP by country, and general finance questions.
- **Daily report** - an AI-written market summary built from the day's news and verified index data.
- **Alerts** - notable moves (1%+) across a watchlist of indices, large caps, gold, crude and USD/INR.
- **Daily news job** - collects, scrapes, embeds and stores the day's news in Qdrant.

## Keys

Put these in `Stock_Sense/msg_rag/.env` (copy `.env.example`).

| Variable | Needed for | Get it from |
|---|---|---|
| `GROQ_API_KEY` | Chat and daily report (required) | https://console.groq.com/keys |
| `QDRANT_URL`, `QDRANT_API_KEY` | Daily news archive (optional) | https://cloud.qdrant.io |
| `NEWS_API_KEY` | Google News search for the archive (optional, falls back to Yahoo headlines) | https://serper.dev |
| `EODHD_API_KEY` | Company news (optional, falls back to Yahoo) | https://eodhd.com |

Prices, charts, alerts and GDP need no key (Yahoo Finance and the World Bank API). Without the
news-archive keys, reports are written from live headlines instead.

## Run locally

Backend (http://localhost:8000):

```bash
cd Stock_Sense
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cd msg_rag
uvicorn apis:app --port 8000
```

Dashboard (http://localhost:8080):

```bash
cd marketmosaic-dashboard
npm install
npm run dev
```

The dashboard talks to port 8000 on the same host by default. Set `VITE_API_URL` to point it elsewhere.

## API

| Endpoint | Purpose |
|---|---|
| `GET /health` | Which features and keys are configured |
| `GET /market-data` | Index snapshot and 30-day series |
| `GET /alerts` | Watchlist moves and top headlines |
| `POST /query` `{"query": "..."}` | Chat |
| `GET /daily-report[?refresh=true]` | Daily market report |
| `POST /storing_articles` | Collect today's news into Qdrant now |

## Deploy on Railway

Live: https://frontend-production-927d8ed1.up.railway.app (API: https://backend-production-eec14213.up.railway.app)

Three services in one Railway project, each built from its `Dockerfile`:

| Service | Deployed from | Settings |
|---|---|---|
| `backend` | `Stock_Sense` | Healthcheck `/health`. Variables: the keys above, `ENABLE_SCHEDULER=false` |
| `news-job` | `Stock_Sense` | Start command `python jobs.py`, cron `35 3,10 * * *` UTC (09:05 and 16:05 IST). Variables: the same keys, `BACKEND_URL` |
| `frontend` | `marketmosaic-dashboard` | Variable `VITE_API_URL` = the backend's public URL (baked in at build time) |

`news-job` stores the day's news in Qdrant, then asks the backend to rebuild the daily report.
Redeploy after code changes:

```bash
railway up Stock_Sense --path-as-root --service backend
railway up Stock_Sense --path-as-root --service news-job
railway up marketmosaic-dashboard --path-as-root --service frontend
```

Running the backend without `ENABLE_SCHEDULER=false` (e.g. locally) collects news in-process at
the `NEWS_CRON_HOURS` hours (IST) instead.

## Notes

- `Stock_Sense/manage.py` and `Stock_Sense/Stock_Sense_Backend/` are an unused Django scaffold; the API is FastAPI.
- `Stock_Sense/msg_rag/reports.py` is a standalone company-fundamentals script, not part of the API.
- Nothing here is investment advice.
