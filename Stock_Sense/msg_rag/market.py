"""Market data helpers: prices (Yahoo Finance), headlines, and GDP (World Bank).

None of the price / GDP sources need an API key.
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional

import requests
import yfinance as yf

logger = logging.getLogger(__name__)

_cache: Dict[tuple, tuple] = {}
_cache_lock = threading.Lock()


def cached(key: tuple, ttl: int, loader: Callable):
    """Small in-memory TTL cache. Empty results are not cached so failures retry."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = loader()
    if value:
        with _cache_lock:
            _cache[key] = (now, value)
    return value


# ---------------------------------------------------------------- prices ----

INDICES = [
    ("^NSEI", "NIFTY 50"),
    ("^NSEBANK", "BANK NIFTY"),
    ("^BSESN", "SENSEX"),
]

WATCHLIST = INDICES + [
    ("RELIANCE.NS", "Reliance Industries"),
    ("TCS.NS", "TCS"),
    ("HDFCBANK.NS", "HDFC Bank"),
    ("INFY.NS", "Infosys"),
    ("ICICIBANK.NS", "ICICI Bank"),
    ("SBIN.NS", "State Bank of India"),
    ("BHARTIARTL.NS", "Bharti Airtel"),
    ("ITC.NS", "ITC"),
    ("LT.NS", "Larsen & Toubro"),
    ("MARUTI.NS", "Maruti Suzuki"),
    ("GC=F", "Gold"),
    ("BZ=F", "Brent Crude"),
    ("INR=X", "USD / INR"),
]

COMMODITIES = {
    "GOLD": ("GC=F", "Gold", "USD / troy oz"),
    "SILVER": ("SI=F", "Silver", "USD / troy oz"),
    "COPPER": ("HG=F", "Copper", "USD / lb"),
    "ALUMINUM": ("ALI=F", "Aluminum", "USD / tonne"),
    "PLATINUM": ("PL=F", "Platinum", "USD / troy oz"),
    "WTI": ("CL=F", "WTI Crude Oil", "USD / barrel"),
    "BRENT": ("BZ=F", "Brent Crude Oil", "USD / barrel"),
    "NATURAL_GAS": ("NG=F", "Natural Gas", "USD / MMBtu"),
    "WHEAT": ("ZW=F", "Wheat", "US cents / bushel"),
    "CORN": ("ZC=F", "Corn", "US cents / bushel"),
    "COTTON": ("CT=F", "Cotton", "US cents / lb"),
    "SUGAR": ("SB=F", "Sugar", "US cents / lb"),
    "COFFEE": ("KC=F", "Coffee", "US cents / lb"),
}


def get_series(symbol: str, period: str = "1mo") -> List[dict]:
    """Daily closing prices as [{name: 'Feb 04', date: '2025-02-04', value: 123.45}]."""

    def load():
        try:
            df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
        except Exception as e:
            logger.error("Yahoo Finance error for %s: %s", symbol, e)
            return []
        if df is None or df.empty or "Close" not in df:
            return []
        closes = df["Close"].dropna()
        return [
            {"name": idx.strftime("%b %d"), "date": idx.strftime("%Y-%m-%d"), "value": round(float(v), 2)}
            for idx, v in closes.items()
        ]

    return cached(("series", symbol, period), 300, load) or []


def get_currency(symbol: str) -> Optional[str]:
    def load():
        try:
            return yf.Ticker(symbol).fast_info["currency"]
        except Exception:
            return None

    return cached(("currency", symbol), 86400, load)


def get_quote(symbol: str, name: Optional[str] = None, period: str = "1mo") -> Optional[dict]:
    """Latest close, change vs the previous close, and the price series."""
    series = get_series(symbol, period)
    if not series:
        return None
    last = series[-1]["value"]
    prev = series[-2]["value"] if len(series) > 1 else last
    change = last - prev
    return {
        "symbol": symbol,
        "name": name or symbol,
        "price": last,
        "change": round(change, 2),
        "change_pct": round(change / prev * 100, 2) if prev else 0.0,
        "as_of": series[-1]["date"],
        "series": series,
    }


def get_quotes(pairs: List[tuple]) -> List[dict]:
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = pool.map(lambda p: get_quote(p[0], p[1]), pairs)
    return [q for q in results if q]


# ------------------------------------------------------------------ news ----

def yahoo_news(symbol: str, limit: int = 8) -> List[dict]:
    """Headlines from Yahoo Finance for a ticker (no API key required)."""

    def load():
        try:
            items = yf.Ticker(symbol).news or []
        except Exception as e:
            logger.error("Yahoo news error for %s: %s", symbol, e)
            return []
        out = []
        for item in items[:limit]:
            c = item.get("content") or item
            title = c.get("title")
            if not title:
                continue
            link = (
                (c.get("canonicalUrl") or {}).get("url")
                or (c.get("clickThroughUrl") or {}).get("url")
                or c.get("link")
                or ""
            )
            out.append({
                "title": title,
                "summary": c.get("summary") or c.get("description") or "",
                "link": link,
                "source": (c.get("provider") or {}).get("displayName") or c.get("publisher") or "Yahoo Finance",
                "date": str(c.get("pubDate") or c.get("displayTime") or ""),
            })
        return out

    return cached(("ynews", symbol, limit), 600, load) or []


def serper_news(query: str, api_key: str, limit: int = 10, gl: str = "in") -> List[dict]:
    """Google News results via serper.dev (last 24h)."""
    items = []
    for attempt in range(2):  # Serper occasionally answers 200 with no results; one retry fixes it
        try:
            r = requests.post(
                "https://google.serper.dev/news",
                headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                json={"q": query, "gl": gl, "num": limit, "tbs": "qdr:d"},
                timeout=20,
            )
            r.raise_for_status()
            items = r.json().get("news", [])
        except Exception as e:
            logger.error("Serper news error: %s", e)
            return []
        if items:
            break
        time.sleep(1.5)
    if not items:
        logger.warning("Serper returned no news for %r", query)
    return [
        {
            "title": i.get("title", ""),
            "summary": i.get("snippet", ""),
            "link": i.get("link", ""),
            "source": i.get("source", ""),
            "date": i.get("date", ""),
        }
        for i in items
        if i.get("title") and i.get("link")
    ]


def eodhd_news(yahoo_symbol: str, api_key: str, limit: int = 8) -> List[dict]:
    """Company news from EODHD. Converts a Yahoo ticker to EODHD's SYMBOL.EXCHANGE."""
    if yahoo_symbol.endswith(".NS"):
        symbol = yahoo_symbol[:-3] + ".NSE"
    elif yahoo_symbol.endswith(".BO"):
        symbol = yahoo_symbol[:-3] + ".BSE"
    elif "." not in yahoo_symbol:
        symbol = yahoo_symbol + ".US"
    else:
        symbol = yahoo_symbol
    try:
        r = requests.get(
            "https://eodhd.com/api/news",
            params={"s": symbol, "offset": 0, "limit": limit, "api_token": api_key, "fmt": "json"},
            timeout=20,
        )
        r.raise_for_status()
        items = r.json()
    except Exception as e:
        logger.error("EODHD news error: %s", e)
        return []
    if not isinstance(items, list):
        return []
    return [
        {
            "title": i.get("title", ""),
            "summary": (i.get("content") or "")[:700],
            "link": i.get("link", ""),
            "source": "EODHD",
            "date": i.get("date", ""),
        }
        for i in items
        if i.get("title")
    ]


def market_headlines(serper_key: Optional[str], limit: int = 12) -> List[dict]:
    """Today's Indian market headlines, from Serper if configured, else Yahoo."""
    if serper_key:
        items = cached(
            ("serper-market",), 900,
            lambda: serper_news("Indian stock market today Sensex Nifty", serper_key, limit),
        )
        if items:
            return items
    seen, out = set(), []
    for symbol in ("^NSEI", "^BSESN", "RELIANCE.NS", "HDFCBANK.NS"):
        for item in yahoo_news(symbol, 6):
            if item["title"] not in seen:
                seen.add(item["title"])
                out.append(item)
    return out[:limit]


# ------------------------------------------------------------------- GDP ----

def world_bank_gdp(country: str = "IN", years: int = 10) -> Optional[dict]:
    """GDP (current US$) and real GDP growth from the World Bank open API."""

    def fetch(indicator: str) -> List[dict]:
        r = requests.get(
            f"https://api.worldbank.org/v2/country/{country}/indicator/{indicator}",
            params={"format": "json", "per_page": 30},
            timeout=20,
        )
        r.raise_for_status()
        body = r.json()
        return body[1] if isinstance(body, list) and len(body) > 1 and body[1] else []

    def load():
        try:
            gdp = fetch("NY.GDP.MKTP.CD")
            growth = {row["date"]: row["value"] for row in fetch("NY.GDP.MKTP.KD.ZG")}
        except Exception as e:
            logger.error("World Bank API error: %s", e)
            return None
        rows = [
            {
                "year": row["date"],
                "gdp_usd_billions": round(row["value"] / 1e9, 1),
                "growth_pct": round(growth[row["date"]], 2) if growth.get(row["date"]) is not None else None,
            }
            for row in gdp
            if row.get("value") is not None
        ][:years]
        if not rows:
            return None
        return {"country": gdp[0]["country"]["value"], "rows": rows}

    return cached(("gdp", country.upper(), years), 86400, load)
