"""Stock Sense API.

Run from this folder:   uvicorn apis:app --host 0.0.0.0 --port 8000
Configuration is read from a .env file in this folder (see .env.example).
"""
import html
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))  # allow `uvicorn msg_rag.apis:app` from the parent folder too

from dotenv import load_dotenv

load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR.parent / ".env")

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

import market
from llm import LLM, LLMUnavailable
import storage
import vision
from news_processor import ANSWER_SYSTEM, NewsPipeline, NewsSummarizer, answer_prompt, today_ist

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("stocksense")


def env(name: str) -> Optional[str]:
    value = (os.getenv(name) or "").strip()
    return value or None


GROQ_API_KEY = env("GROQ_API_KEY")
GROQ_MODEL = env("GROQ_MODEL")
QDRANT_URL = env("QDRANT_URL")
QDRANT_API_KEY = env("QDRANT_API_KEY")
QDRANT_COLLECTION = env("QDRANT_COLLECTION") or "News_Articles"
NEWS_API_KEY = env("NEWS_API_KEY") or env("SERPER_API_KEY")  # serper.dev key
EODHD_API_KEY = env("EODHD_API_KEY")
NEWS_CRON_HOURS = env("NEWS_CRON_HOURS") or "9,16"  # IST
# Set ENABLE_SCHEDULER=false when an external cron job (jobs.py) collects the news instead.
ENABLE_SCHEDULER = (env("ENABLE_SCHEDULER") or "true").lower() not in ("0", "false", "no")

llm = LLM(GROQ_API_KEY, GROQ_MODEL)
if not llm.available:
    logger.warning("GROQ_API_KEY is not set: charts and alerts work, chat and reports are disabled.")

news_pipeline: Optional[NewsPipeline] = None
if QDRANT_URL and llm.available:
    try:
        news_pipeline = NewsPipeline(
            news_api_key=NEWS_API_KEY,
            qdrant_api_key=QDRANT_API_KEY,
            qdrant_url=QDRANT_URL,
            collection_name=QDRANT_COLLECTION,
            llm=llm,
        )
    except Exception as e:
        logger.error("Failed to initialize NewsPipeline: %s", e)
else:
    logger.info("News archive disabled (needs QDRANT_URL, QDRANT_API_KEY and GROQ_API_KEY); "
                "reports will use live headlines instead.")


def run_news_pipeline():
    if not news_pipeline:
        return
    try:
        logger.info("Running news pipeline...")
        news_pipeline.run()
    except Exception as e:
        logger.error("News pipeline execution failed: %s", e)


scheduler = BackgroundScheduler(timezone="Asia/Kolkata")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if news_pipeline and ENABLE_SCHEDULER:
        try:
            scheduler.add_job(run_news_pipeline, "cron", hour=NEWS_CRON_HOURS, minute=5)
            scheduler.start()
        except Exception as e:
            logger.error("Failed to start scheduler: %s", e)
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Stock Sense API", version="2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------- helpers ----

def md_to_html(text: str) -> str:
    """Escape LLM output and convert the little markdown we ask for into safe HTML."""
    text = html.escape((text or "").strip(), quote=False)
    text = re.sub(r"^#{1,6}\s*(.+)$", r"<b>\1</b>", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"^\s*[\*\-]\s+", "• ", text, flags=re.MULTILINE)
    return text.replace("\n", "<br>")


def sources_of(articles, limit: int = 6):
    return [
        {"title": a["title"], "link": a["link"], "source": a.get("source", "")}
        for a in articles[:limit]
        if a.get("link")
    ]


def images_of(articles, limit: int = 4):
    """Stored images worth showing for this result: matched the question and saved in the bucket."""
    found = []
    for article in articles:
        for image in article.get("images", []):
            if not image.get("show") or not image.get("s3_thumb_key") or not image.get("s3_key"):
                continue
            found.append({
                "kind": image["kind"],
                "title": image["title"],
                "description": image["description"],
                # Paths on this API; each redirects to a one-hour signed link.
                "thumb": "/image/" + image["s3_thumb_key"][len("news/"):],
                "full": "/image/" + image["s3_key"][len("news/"):],
                "article_title": article["title"],
                "link": article["link"],
                "source": article.get("source", ""),
                "score": image["score"],
            })
    found.sort(key=lambda i: i["score"] or 0, reverse=True)
    return found[:limit]


def index_snapshot() -> str:
    lines = []
    for q in market.get_quotes(market.INDICES + [("INR=X", "USD / INR"), ("BZ=F", "Brent Crude (USD)")]):
        lines.append(f"- {q['name']}: {q['price']:,.2f} ({q['change']:+,.2f}, {q['change_pct']:+.2f}%) as of {q['as_of']}")
    return "\n".join(lines)


def price_response(quote: dict, title: str, unit: Optional[str] = None) -> dict:
    return {
        "type": "price",
        "title": title,
        "symbol": quote["symbol"],
        "unit": unit or market.get_currency(quote["symbol"]) or "",
        "price": quote["price"],
        "change": quote["change"],
        "change_pct": quote["change_pct"],
        "as_of": quote["as_of"],
        "series": quote["series"],
        "recent": quote["series"][-5:][::-1],
    }


def text_response(text: str) -> dict:
    return {"type": "text", "text": text}


# ---------------------------------------------------------------- chat ----

ROUTER_PROMPT = """You route questions for a finance assistant focused on Indian markets.
Respond with ONLY a JSON object, no prose:
{{"category": "...", "symbol": "...", "name": "...", "country": "..."}}

category must be one of:
- "stock_price": price / chart / performance of a specific stock or index
- "stock_news": news about a specific company or stock
- "market_news": general market news, "how is the market today", market summary
- "commodity": price of a commodity
- "crypto": price or exchange rate of a cryptocurrency
- "gdp": GDP of a country
- "general": any other finance, investing or economics question (concepts, explanations, comparisons)
- "none": not related to finance at all

symbol rules:
- stock_price / stock_news: the Yahoo Finance ticker. Indian companies use the NSE suffix
  (RELIANCE.NS, TCS.NS, HDFCBANK.NS). US companies have no suffix (AAPL, TSLA).
  Indices: ^NSEI (Nifty 50), ^NSEBANK (Bank Nifty), ^BSESN (Sensex), ^GSPC (S&P 500), ^IXIC (Nasdaq).
- commodity: exactly one of {commodities}
- crypto: Yahoo pair such as BTC-USD, ETH-USD, BTC-INR
- otherwise: ""
name: the human readable name of the company / index / commodity / coin, else "".
country: for gdp, the ISO 3166-1 alpha-2 code (IN, US, CN ...). Default "IN". Otherwise "".

Question: {question}"""


class UserQuery(BaseModel):
    query: str


def handle_price(symbol: str, name: str, kind: str) -> dict:
    if not symbol:
        return text_response("I couldn't work out which stock you mean. Try the company name or ticker, e.g. 'Reliance share price'.")
    candidates = [symbol]
    if kind == "stock_price" and "." not in symbol and not symbol.startswith("^"):
        candidates.append(symbol + ".NS")  # bare Indian tickers
    for candidate in candidates:
        quote = market.get_quote(candidate.upper(), name or candidate)
        if quote:
            return price_response(quote, name or candidate)
    return text_response(f"No price data found for {name or symbol} ({symbol}).")


def handle_commodity(symbol: str) -> dict:
    key = (symbol or "").upper().replace(" ", "_")
    if key not in market.COMMODITIES:
        return text_response("I can show prices for: " + ", ".join(v[1] for v in market.COMMODITIES.values()) + ".")
    ticker, name, unit = market.COMMODITIES[key]
    quote = market.get_quote(ticker, name)
    if not quote:
        return text_response(f"Could not fetch {name} prices right now. Please try again shortly.")
    return price_response(quote, name, unit)


def handle_stock_news(question: str, symbol: str, name: str) -> dict:
    if not symbol:
        return handle_market_news(question)
    label = name or symbol
    articles = market.eodhd_news(symbol, EODHD_API_KEY) if EODHD_API_KEY else []
    if not articles:
        articles = market.yahoo_news(symbol)
    if not articles and NEWS_API_KEY:
        articles = market.serper_news(f"{label} stock news", NEWS_API_KEY, 8)
    if not articles:
        return text_response(f"No recent news found for {label}.")
    news_text = "\n".join(f"- {a['title']}: {a['summary']}" for a in articles)
    summary = llm.chat(
        f"The user asked: '{question}'.\nSummarise the news below about {label} in 4-6 bullet points, "
        f"focusing on what answers the question. Use only these facts. No preamble.\n\n{news_text}",
        system="You are a stock market analyst.",
    )
    return {"type": "summary", "title": f"Latest news: {label}", "html": md_to_html(summary), "sources": sources_of(articles)}


def handle_market_news(question: str) -> dict:
    articles = []
    if news_pipeline:
        try:
            articles = news_pipeline.search(question, date=today_ist(), limit=8)
        except Exception as e:
            logger.error("Qdrant search failed: %s", e)
    if not articles:
        articles = market.market_headlines(NEWS_API_KEY)
    if not articles:
        return text_response("I couldn't fetch market news right now. Please try again shortly.")
    summary = llm.chat(answer_prompt(question, articles, index_snapshot()), system=ANSWER_SYSTEM)
    return {"type": "summary", "title": "Market news", "html": md_to_html(summary), "sources": sources_of(articles),
            "images": images_of(articles)}


def handle_gdp(country: str) -> dict:
    data = market.world_bank_gdp((country or "IN").upper())
    if not data:
        return text_response("Could not fetch GDP data right now. Please try again shortly.")
    return {"type": "gdp", **data}


def handle_general(question: str) -> dict:
    answer = llm.chat(
        question,
        system="You are StockSense, a helpful finance assistant focused on Indian markets. Answer clearly "
               "and concisely (under 200 words). Explain concepts simply. Do not invent live prices or "
               "news, and do not give personalised buy/sell advice. Plain text with short bullet points "
               "only: no LaTeX, no tables, write formulas inline like P/E = Price / EPS.",
    )
    return {"type": "summary", "title": "", "html": md_to_html(answer), "sources": []}


@app.post("/query")
def process_query(user_query: UserQuery) -> dict:
    """Classifies the question and answers it with live data. Returns {"type": ..., ...}."""
    question = user_query.query.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Query is empty")
    try:
        route = llm.chat_json(ROUTER_PROMPT.format(
            commodities=", ".join(market.COMMODITIES), question=question
        )) or {}
        category = str(route.get("category") or "general").lower()
        symbol = str(route.get("symbol") or "").strip()
        name = str(route.get("name") or "").strip()

        if category in ("stock_price", "crypto"):
            return handle_price(symbol, name, category)
        if category == "commodity":
            return handle_commodity(symbol)
        if category == "stock_news":
            return handle_stock_news(question, symbol, name)
        if category == "market_news":
            return handle_market_news(question)
        if category == "gdp":
            return handle_gdp(str(route.get("country") or "IN"))
        if category == "none":
            return text_response("I can only help with markets and finance. Try asking about a stock, "
                                 "commodity, crypto, GDP or today's market news.")
        return handle_general(question)
    except LLMUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        logger.exception("Query failed")
        raise HTTPException(status_code=500, detail=f"Failed to process query: {e}")


# -------------------------------------------------------- daily report ----

REPORT_QUERY = ("Indian stock market news today: Sensex, Nifty, top gainers, top losers, results, earnings, "
                "stock movements, FII DII, macroeconomic updates, sector performance")
_report_cache: dict = {}


@app.get("/daily-report")
def generate_daily_report(refresh: bool = False) -> dict:
    date = today_ist()
    cached_report = _report_cache.get(date)
    if cached_report and not refresh and time.time() - cached_report[0] < 1800:
        return cached_report[1]

    articles, origin = [], "live headlines"
    if news_pipeline:
        try:
            articles = news_pipeline.search(REPORT_QUERY, date=date, limit=10)
            if articles:
                origin = "news archive"
        except Exception as e:
            logger.error("Qdrant search failed: %s", e)
    if not articles:
        articles = market.market_headlines(NEWS_API_KEY)

    snapshot = index_snapshot()
    if not articles and not snapshot:
        raise HTTPException(status_code=503, detail="No market data or news available right now. Try again shortly.")

    try:
        report = NewsSummarizer(llm).generate_summary(articles, snapshot, date)
    except LLMUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        logger.exception("Daily report failed")
        raise HTTPException(status_code=500, detail=f"Failed to generate daily report: {e}")

    images = []
    if news_pipeline and origin == "news archive":
        try:
            images = images_of(news_pipeline.day_images(date), 6)
        except Exception as e:
            logger.warning("Could not load the day's images: %s", e)
    payload = {"date": date, "report": md_to_html(report), "sources": sources_of(articles, 10), "based_on": origin,
               "images": images}
    _report_cache.clear()
    _report_cache[date] = (time.time(), payload)
    return payload


@app.api_route("/storing_articles", methods=["GET", "POST"])
def fetch_and_process_news(background_tasks: BackgroundTasks):
    """Collect today's news into Qdrant in the background."""
    if not news_pipeline:
        raise HTTPException(
            status_code=503,
            detail="News archive is not configured. Set QDRANT_URL, QDRANT_API_KEY and GROQ_API_KEY.",
        )
    background_tasks.add_task(run_news_pipeline)
    return {"message": "News processing started in the background. It takes a few minutes."}


# ------------------------------------------------- dashboard and alerts ----

@app.get("/market-data")
def get_market_data() -> dict:
    """30 days of NIFTY / BANKNIFTY closes plus an index snapshot."""
    quotes = {q["symbol"]: q for q in market.get_quotes(market.INDICES)}
    nifty, banknifty = quotes.get("^NSEI"), quotes.get("^NSEBANK")
    if not nifty and not banknifty:
        raise HTTPException(status_code=503, detail="Could not fetch index data from Yahoo Finance. Try again shortly.")
    return {
        "nifty": nifty["series"] if nifty else [],
        "banknifty": banknifty["series"] if banknifty else [],
        "indices": [
            {k: q[k] for k in ("symbol", "name", "price", "change", "change_pct", "as_of")}
            for q in quotes.values()
        ],
    }


@app.get("/alerts")
def get_alerts() -> dict:
    """Notable moves across a watchlist of indices, large caps, gold, crude and USD/INR."""
    alerts = []
    for q in market.get_quotes(market.WATCHLIST):
        pct = q["change_pct"]
        magnitude = abs(pct)
        severity = "high" if magnitude >= 2 else "medium" if magnitude >= 1 else "info"
        verb = "is up" if pct > 0 else "is down" if pct < 0 else "is flat"
        alerts.append({
            "symbol": q["symbol"],
            "name": q["name"],
            "price": q["price"],
            "change": q["change"],
            "change_pct": pct,
            "severity": severity,
            "as_of": q["as_of"],
            "message": f"{q['name']} {verb} {magnitude:.2f}% at {q['price']:,.2f} (last close {q['as_of']}).",
        })
    if not alerts:
        raise HTTPException(status_code=503, detail="Could not fetch market data from Yahoo Finance. Try again shortly.")
    alerts.sort(key=lambda a: abs(a["change_pct"]), reverse=True)
    return {"alerts": alerts, "headlines": sources_of(market.market_headlines(NEWS_API_KEY), 5)}


@app.get("/image/{date}/{name}")
def get_image(date: str, name: str):
    """Redirects to a one-hour signed link for a stored article image (bucket stays private)."""
    url = storage.signed_url(f"news/{date}/{name}")
    if not url:
        raise HTTPException(status_code=404, detail="Image not found")
    return RedirectResponse(url, status_code=307)


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "chat_and_reports": llm.available,
        "model": llm.models[0],
        "news_archive": news_pipeline is not None,
        "image_reading": bool(news_pipeline) and vision.available(),
        "image_storage": storage.available(),
        "in_process_scheduler": bool(news_pipeline and ENABLE_SCHEDULER),
        "keys": {
            "GROQ_API_KEY": bool(GROQ_API_KEY),
            "QDRANT_URL": bool(QDRANT_URL),
            "QDRANT_API_KEY": bool(QDRANT_API_KEY),
            "NEWS_API_KEY": bool(NEWS_API_KEY),
            "EODHD_API_KEY": bool(EODHD_API_KEY),
            "OPENAI_API_KEY": vision.available(),
            "S3_BUCKET": storage.available(),
        },
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
