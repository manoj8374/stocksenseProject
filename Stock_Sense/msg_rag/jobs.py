"""Daily news job.

Collects today's market news into Qdrant, then asks the API to rebuild the daily
report. Run by a scheduler (Railway cron service):   python jobs.py
Exits non-zero on failure so the scheduler marks the run as failed.
"""
import logging
import os
import sys

import requests

import apis

logger = logging.getLogger("stocksense.jobs")


def main() -> int:
    if not apis.news_pipeline:
        logger.error("News archive is not configured. Set GROQ_API_KEY, QDRANT_URL and QDRANT_API_KEY.")
        return 1
    try:
        stored = apis.news_pipeline.run()
    except Exception:
        logger.exception("News pipeline failed")
        return 1
    logger.info("Stored %d news chunks for %s", stored, apis.today_ist())
    if stored == 0:
        logger.error("No news was stored - see the errors above.")
        return 1

    backend = (os.getenv("BACKEND_URL") or "").strip().rstrip("/")
    if backend:
        if not backend.startswith("http"):
            backend = f"https://{backend}"
        try:
            r = requests.get(f"{backend}/daily-report", params={"refresh": "true"}, timeout=180)
            logger.info("Daily report refresh: HTTP %s", r.status_code)
        except Exception as e:
            logger.warning("Could not refresh the daily report on %s: %s", backend, e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
