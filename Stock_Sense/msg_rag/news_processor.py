"""News RAG pipeline: fetch headlines -> scrape -> chunk -> embed -> store in Qdrant,
plus retrieval and summarisation for the daily report."""
import logging
import os
import re
import threading
import uuid
from datetime import datetime
from typing import List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import requests
from bs4 import BeautifulSoup
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

import storage
import vision
from images import extract_candidates, select_images
from llm import LLM
from market import market_headlines, serper_news

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
VECTOR_SIZE = 384  # all-MiniLM-L6-v2

# Similarity caps (cosine, all-MiniLM-L6-v2), set from scores measured on a real day's archive:
#   questions an image answers       -> that image's chunk scored 0.41 to 0.62
#   questions about something else   -> best image chunk scored 0.29 or less
#   questions unrelated to markets   -> best text chunk scored 0.22 to 0.34
# A chunk scoring below TEXT_SCORE_MIN is treated as unrelated and never reaches the answer model.
# An image is shown to the user only if its own chunk scores at least IMAGE_SCORE_MIN.
TEXT_SCORE_MIN = float(os.getenv("TEXT_SCORE_MIN") or 0.25)
IMAGE_SCORE_MIN = float(os.getenv("IMAGE_SCORE_MIN") or 0.40)
MAX_IMAGES_SHOWN = 4

NEWS_QUERIES = [
    "Indian stock market news today Sensex Nifty",
    "top gainers losers NSE BSE today",
    "FII DII activity quarterly results India today",
]


def today_ist() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


class EmbeddingModel:
    """all-MiniLM-L6-v2 embeddings via fastembed (ONNX, no PyTorch needed).

    The model (~90 MB) is downloaded on first use and shared across instances.
    """

    _model = None
    _lock = threading.Lock()

    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2"):
        self.model_name = model_name

    def _get(self):
        with EmbeddingModel._lock:
            if EmbeddingModel._model is None:
                from fastembed import TextEmbedding

                EmbeddingModel._model = TextEmbedding(self.model_name, cache_dir=os.getenv("FASTEMBED_CACHE_PATH") or None)
        return EmbeddingModel._model

    def get_embeddings(self, texts: List[str]) -> List[np.ndarray]:
        return list(self._get().embed(texts))

    def get_embedding(self, text: str) -> np.ndarray:
        return self.get_embeddings([text])[0]


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom else 0.0


def fetch_article(url: str, max_chars: int = 12000) -> dict:
    """Download a page once and return {"text": readable text, "images": image candidates}.

    Image candidates come from images.extract_candidates (markup only, nothing downloaded).
    Both are empty on failure.
    """
    try:
        r = requests.get(
            url,
            timeout=15,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                "Accept-Language": "en-IN,en;q=0.9",
            },
        )
        r.raise_for_status()
    except Exception as e:
        logger.warning("Could not scrape %s: %s", url, e)
        return {"text": "", "images": []}
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "aside", "form", "noscript"]):
        tag.decompose()
    # Images are read before <header> is dropped: article lead images often sit inside one.
    images = extract_candidates(soup, r.url)
    for tag in soup(["header"]):
        tag.decompose()
    paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
    text = "\n".join(p for p in paragraphs if len(p) > 40)
    if len(text) < 300:
        text = soup.get_text(" ", strip=True)
    return {"text": re.sub(r"[ \t]+", " ", text)[:max_chars], "images": images}


def scrape_article(url: str, max_chars: int = 12000) -> str:
    """Download a page and return its readable text ('' on failure)."""
    return fetch_article(url, max_chars)["text"]


def chunk_text(text: str, size: int = 1200, overlap: int = 150) -> List[str]:
    """Split text into ~size-character chunks on sentence boundaries."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks, current = [], ""
    for sentence in sentences:
        if current and len(current) + len(sentence) + 1 > size:
            chunks.append(current)
            current = current[-overlap:] if overlap else ""
        current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return [c for c in chunks if len(c) > 80]


class QdrantHandler:
    def __init__(self, api_key: Optional[str], url: str, collection_name: str, vector_size: int = VECTOR_SIZE,
                 client: Optional[QdrantClient] = None):
        # client: pass a ready one (for example an in-memory client in the evals) to skip the cloud.
        self.client = client or QdrantClient(url=url, api_key=api_key or None, timeout=60)
        self.collection_name = collection_name
        self.vector_size = vector_size
        self._ready = False

    def ensure_collection(self):
        if self._ready:
            return
        if not self.client.collection_exists(self.collection_name):
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(size=self.vector_size, distance=Distance.COSINE),
            )
            logger.info("Created Qdrant collection '%s'", self.collection_name)
        # Qdrant Cloud rejects filters on fields that have no payload index.
        for field in ("date", "type", "link"):
            try:
                self.client.create_payload_index(
                    collection_name=self.collection_name,
                    field_name=field,
                    field_schema=PayloadSchemaType.KEYWORD,
                )
            except Exception as e:
                logger.debug("Payload index on '%s' not created (probably exists): %s", field, e)
        self._ready = True

    def upsert_points(self, points: List[PointStruct], batch_size: int = 100):
        self.ensure_collection()
        for i in range(0, len(points), batch_size):
            self.client.upsert(collection_name=self.collection_name, points=points[i:i + batch_size])
        logger.info("Upserted %d chunks into Qdrant", len(points))

    def search(self, vector, date: Optional[str] = None, limit: int = 10,
               min_score: Optional[float] = None, kind: Optional[str] = None) -> List[dict]:
        """Nearest chunks as payload dicts, each with its similarity under "_score".

        kind="image" searches image chunks only.
        """
        self.ensure_collection()
        conditions = []
        if date:
            conditions.append(FieldCondition(key="date", match=MatchValue(value=date)))
        if kind:
            conditions.append(FieldCondition(key="type", match=MatchValue(value=kind)))
        query_filter = Filter(must=conditions) if conditions else None
        response = self.client.query_points(
            collection_name=self.collection_name,
            query=[float(x) for x in vector],
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
            score_threshold=min_score or None,
        )
        return [{**point.payload, "_score": float(point.score)} for point in response.points]

    def existing_ids(self, ids: List[str]) -> set:
        """Which of these point ids are already stored."""
        if not ids:
            return set()
        self.ensure_collection()
        found = self.client.retrieve(collection_name=self.collection_name, ids=ids, with_payload=False)
        return {str(point.id) for point in found}

    def image_chunks(self, links: Optional[List[str]] = None, date: Optional[str] = None) -> List[dict]:
        """Stored image chunks that belong to these articles, or to this date."""
        if not links and not date:
            return []
        self.ensure_collection()
        conditions = [FieldCondition(key="type", match=MatchValue(value="image"))]
        if links:
            conditions.append(FieldCondition(key="link", match=MatchAny(any=links)))
        if date:
            conditions.append(FieldCondition(key="date", match=MatchValue(value=date)))
        points, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=Filter(must=conditions),
            limit=100,
            with_payload=True,
        )
        return [point.payload for point in points]


def image_chunk_text(article_title: str, reading: dict) -> str:
    """The text that represents an image in the vector store (this is what gets embedded)."""
    data = "; ".join(f"{p['label']}: {p['value']}" for p in reading["data_points"])
    parts = [
        f"{article_title}.",
        f"{reading['kind'].capitalize()} from the article" + (f": {reading['title']}." if reading["title"] else "."),
        reading["description"],
        f"Data: {data}" if data else "",
    ]
    return " ".join(part for part in parts if part)


def image_fact(payload: dict) -> dict:
    """The fields of an image chunk that prompts and API responses use."""
    return {
        "kind": payload.get("image_kind", "image"),
        "title": payload.get("image_title", ""),
        "description": payload.get("image_description", ""),
        "data_points": payload.get("data_points", []),
        "image_url": payload.get("image_url", ""),
        "s3_key": payload.get("s3_key", ""),
        "s3_thumb_key": payload.get("s3_thumb_key", ""),
        "sha1": payload.get("image_sha1", ""),
    }


def data_fingerprint(data_points: List[dict]) -> str:
    """Same table saved as two different files gives the same fingerprint."""
    return "|".join(f"{p['label']}={p['value']}".lower().replace(" ", "") for p in data_points)


def format_article(article: dict) -> str:
    """One article as prompt text, with the data read from its images underneath."""
    lines = [f"- {article['title']}: {article.get('summary', '')} "
             f"(source: {article.get('source') or article.get('link', '')})"]
    for image in article.get("images", []):
        data = "; ".join(f"{p['label']}: {p['value']}" for p in image["data_points"])
        label = f"{image['kind']} image" + (f" \"{image['title']}\"" if image["title"] else "")
        lines.append(f"  * Read from a {label} in this article: {image['description']}"
                     + (f" Data: {data}" if data else ""))
    return "\n".join(lines)


ANSWER_SYSTEM = "You are a stock market analyst covering India."


def answer_prompt(question: str, articles: List[dict], index_data: str) -> str:
    """The prompt the chat uses to answer a news question from retrieved articles."""
    news_text = "\n".join(format_article(a) for a in articles)
    return (f"The user asked: '{question}'.\nAnswer using only the index data and news below, as a short "
            f"overview followed by 4-6 bullet points. No preamble. Lines starting with * hold data read from "
            f"a chart or table image in that article; values prefixed with ~ are estimates."
            f"\n\nIndex data:\n{index_data}\n\nNews:\n{news_text}")


class MetadataExtractor:
    def __init__(self, llm: LLM):
        self.llm = llm

    def extract_metadata(self, title: str, text: str) -> dict:
        prompt = f"""Extract structured metadata from this financial news article.
Respond with ONLY a JSON object, no prose and no code fences, in exactly this shape:
{{
  "industries": ["..."],
  "stocks": ["up to 5 stock tickers or company names"],
  "news_type": ["..."],
  "sentiment": "Positive" | "Negative" | "Neutral",
  "summary": "3-4 sentence factual summary including every important number"
}}

Preferred industries: Technology, Healthcare, Finance, Energy, Consumer Goods, Real Estate, Industrials, Emerging Sectors.
Preferred news types: Earnings, Stock Movements, Mergers & Acquisitions, Regulatory & Legal, Macroeconomic, Company Announcements, Market Trends, Geopolitical Impact.

Title: {title}

Article:
{text[:6000]}"""
        try:
            data = self.llm.chat_json(prompt, system="You extract metadata from financial news accurately.")
        except Exception as e:
            logger.warning("Metadata extraction failed for '%s': %s", title, e)
            data = None
        data = data or {}

        def as_list(value):
            return [str(v) for v in value][:8] if isinstance(value, list) else []

        return {
            "industries": as_list(data.get("industries")),
            "stocks": as_list(data.get("stocks"))[:5],
            "news_type": as_list(data.get("news_type")),
            "sentiment": data.get("sentiment") if data.get("sentiment") in ("Positive", "Negative", "Neutral") else "Neutral",
            "summary": str(data.get("summary") or "").strip(),
        }


class NewsPipeline:
    """Collects today's market news and stores it in Qdrant."""

    def __init__(self, news_api_key: Optional[str], qdrant_api_key: Optional[str], qdrant_url: str,
                 collection_name: str, llm: LLM, max_articles: int = 8):
        self.news_api_key = news_api_key
        self.embedder = EmbeddingModel()
        self.qdrant = QdrantHandler(qdrant_api_key, qdrant_url, collection_name)
        self.metadata_extractor = MetadataExtractor(llm)
        self.max_articles = max_articles
        # Upper bound on vision calls in one run, so a bad day cannot run up a bill.
        self.max_vision_calls = int(os.getenv("MAX_VISION_CALLS") or 24)
        self._run_lock = threading.Lock()

    def fetch_articles(self) -> List[dict]:
        seen, articles = set(), []
        if self.news_api_key:
            for query in NEWS_QUERIES:
                for item in serper_news(query, self.news_api_key, limit=10):
                    if item["link"] not in seen:
                        seen.add(item["link"])
                        articles.append(item)
        if not articles:
            # No Serper key, or Serper rejected it / ran out of credits: use Yahoo Finance headlines.
            logger.warning("No results from Serper; falling back to Yahoo Finance headlines")
            articles = [a for a in market_headlines(None, limit=12) if a.get("link")]
        logger.info("%d news articles found", len(articles))
        return articles

    def run(self) -> int:
        """Fetch, scrape, embed and store. Returns the number of chunks stored."""
        if not self._run_lock.acquire(blocking=False):
            logger.info("News pipeline already running; skipping")
            return 0
        try:
            date = today_ist()
            points, stored_articles = [], 0
            self._vision_calls, self._image_hashes = 0, set()
            for article in self.fetch_articles():
                if stored_articles >= self.max_articles:
                    break
                page = fetch_article(article["link"])
                text = page["text"]
                if len(text) < 300:
                    # Fall back to the search snippet so the headline is not lost.
                    text = f"{article['title']}. {article['summary']}"
                chunks = chunk_text(text) or [text]
                vectors = self.embedder.get_embeddings(chunks)
                title_vector = self.embedder.get_embedding(article["title"])
                metadata = self.metadata_extractor.extract_metadata(article["title"], text)
                summary = metadata["summary"] or article["summary"]

                kept = 0
                for index, (chunk, vector) in enumerate(zip(chunks, vectors)):
                    if len(chunks) > 1 and cosine(title_vector, vector) < 0.1:
                        continue  # boilerplate unrelated to the headline
                    points.append(PointStruct(
                        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{article['link']}#{index}")),
                        vector=[float(x) for x in vector],
                        payload={
                            "type": "text",
                            "chunk": chunk,
                            "title": article["title"],
                            "industries": metadata["industries"],
                            "stocks": metadata["stocks"],
                            "date": date,
                            "news_type": metadata["news_type"],
                            "sentiment": metadata["sentiment"],
                            "summary": summary,
                            "link": article["link"],
                            "source": article.get("source", ""),
                        },
                    ))
                    kept += 1
                if kept:
                    stored_articles += 1
                    points.extend(self._image_points(article, page["images"], metadata, summary, date))
            if points:
                self.qdrant.upsert_points(points)
            image_count = sum(1 for point in points if point.payload["type"] == "image")
            logger.info("News pipeline stored %d chunks from %d articles (%d image chunks, %d vision calls)",
                        len(points), stored_articles, image_count, self._vision_calls)
            return len(points)
        finally:
            self._run_lock.release()

    def _image_points(self, article: dict, candidates: List[dict], metadata: dict, summary: str,
                      date: str) -> List[PointStruct]:
        """Read the article's charts and tables and turn each into its own chunk.

        An image chunk is a separate point in the same collection as the text chunks. It is
        embedded from its own description, and it carries the article's link, so a search can
        hit it directly and an article found through its text can pull its images in.
        """
        if not candidates or not vision.available() or self._vision_calls >= self.max_vision_calls:
            return []
        kept, _ = select_images(candidates, referer=article["link"])
        fresh = [image for image in kept if image["sha1"] not in self._image_hashes]
        ids = {image["sha1"]: str(uuid.uuid5(uuid.NAMESPACE_URL, f"{article['link']}#image-{image['sha1']}"))
               for image in fresh}
        try:
            already_stored = self.qdrant.existing_ids(list(ids.values()))
        except Exception as e:
            logger.warning("Could not check stored images: %s", e)
            already_stored = set()

        points, seen_data = [], set()
        for image in fresh:
            self._image_hashes.add(image["sha1"])
            if ids[image["sha1"]] in already_stored or self._vision_calls >= self.max_vision_calls:
                continue  # read on an earlier run today, or over the limit
            self._vision_calls += 1
            reading = vision.read_image(image["data"], hint=image["caption"] or image["alt"])
            if not reading or not reading["useful"]:
                logger.info("Image skipped (%s): %s", reading["kind"] if reading else "unreadable", image["url"][:100])
                continue
            fingerprint = data_fingerprint(reading["data_points"])
            if fingerprint and fingerprint in seen_data:
                logger.info("Image skipped (same data as another image in this article): %s", image["url"][:100])
                continue
            seen_data.add(fingerprint)
            text = image_chunk_text(article["title"], reading)
            stored = storage.save_image(image["data"], image["sha1"], date) or {}
            points.append(PointStruct(
                id=ids[image["sha1"]],
                vector=[float(x) for x in self.embedder.get_embedding(text)],
                payload={
                    "type": "image",
                    "chunk": text,
                    "title": article["title"],
                    "industries": metadata["industries"],
                    "stocks": metadata["stocks"],
                    "date": date,
                    "news_type": metadata["news_type"],
                    "sentiment": metadata["sentiment"],
                    "summary": summary,
                    "link": article["link"],
                    "source": article.get("source", ""),
                    "image_url": image["url"],
                    "s3_key": stored.get("key", ""),
                    "s3_thumb_key": stored.get("thumb_key", ""),
                    "image_kind": reading["kind"],
                    "image_title": reading["title"],
                    "image_description": reading["description"],
                    "data_points": reading["data_points"],
                    "image_caption": image["caption"] or image["alt"],
                    "image_sha1": image["sha1"],
                    "vision_model": reading["model"],
                },
            ))
            logger.info("Image stored (%s, %d data points): %s", reading["kind"], len(reading["data_points"]), image["url"][:100])
        return points

    @staticmethod
    def _article_of(payload: dict, score: Optional[float] = None) -> dict:
        return {
            "title": payload.get("title", ""),
            "summary": payload.get("summary") or payload.get("chunk", "")[:500],
            "link": payload.get("link") or "",
            "source": payload.get("source", ""),
            "date": payload.get("date", ""),
            "score": round(score, 3) if score is not None else None,
            "images": [],
        }

    def search(self, query: str, date: Optional[str] = None, limit: int = 12) -> List[dict]:
        """Semantic search over stored news: one entry per article, with its image data attached.

        Two searches run on the same question vector:
          1. all chunks, to pick the articles the answer is written from;
          2. image chunks only, to decide which images are shown on screen.
        Every image of a chosen article informs the answer, but an image is shown only if its own
        chunk scored at least IMAGE_SCORE_MIN against the question.
        """
        vector = self.embedder.get_embedding(query)
        articles = {}
        for payload in self.qdrant.search(vector, date=date, limit=limit * 3, min_score=TEXT_SCORE_MIN):
            link = payload.get("link") or ""
            if link not in articles:
                articles[link] = self._article_of(payload, payload["_score"])
        results = dict(list(articles.items())[:limit])

        try:
            image_scores = {}
            for payload in self.qdrant.search(vector, date=date, limit=MAX_IMAGES_SHOWN * 2,
                                              min_score=IMAGE_SCORE_MIN, kind="image"):
                image_scores[payload.get("image_sha1", "")] = payload["_score"]
                # An image that matches the question brings its article in, even if no text chunk did.
                results.setdefault(payload.get("link") or "", self._article_of(payload, payload["_score"]))
            unique = {}
            for payload in self.qdrant.image_chunks([link for link in results if link]):
                fact = image_fact(payload)
                score = image_scores.get(fact["sha1"])
                key = (payload["link"], data_fingerprint(fact["data_points"]) or fact["sha1"])
                if key in unique:
                    # The same table stored twice: keep one copy, with the better of the two scores.
                    if score is not None and score > (unique[key]["score"] or 0):
                        unique[key]["score"] = round(score, 3)
                        unique[key]["show"] = True
                    continue
                fact["score"] = round(score, 3) if score is not None else None
                fact["show"] = score is not None
                unique[key] = fact
                results[payload["link"]]["images"].append(fact)
        except Exception as e:
            logger.warning("Could not load image chunks: %s", e)
        return list(results.values())

    def day_images(self, date: str) -> List[dict]:
        """Every chart and table stored for one day, grouped by article. Used by the daily report,
        which covers the whole day, so no question-match test applies."""
        articles, seen = {}, set()
        for payload in self.qdrant.image_chunks(date=date):
            fact = image_fact(payload)
            key = (payload.get("link"), data_fingerprint(fact["data_points"]) or fact["sha1"])
            if key in seen:
                continue
            seen.add(key)
            fact["score"], fact["show"] = None, True
            articles.setdefault(payload.get("link") or "", self._article_of(payload))["images"].append(fact)
        return list(articles.values())


class NewsSummarizer:
    def __init__(self, llm: LLM):
        self.llm = llm

    def generate_summary(self, news_articles: List[dict], index_snapshot: str = "", date: str = "") -> str:
        news_text = "\n".join(format_article(a) for a in news_articles) or "(no articles available)"
        prompt = f"""Write the Indian stock market daily report for {date or today_ist()}.

Use ONLY the facts below. If a section has no supporting data, leave that section out
entirely - never invent numbers, names or events.
Lines starting with * hold data read from a chart or table image in that article. Use it
(for example gainer and loser tables). Values prefixed with ~ were estimated from a chart:
keep the ~ or say "about".

Structure (bold the section headings only, no emojis, use short bullet points):
**Market Overview** - overall sentiment (bullish / bearish / volatile / mixed) and the key drivers.
**Top Headlines & Key Developments** - gainers and losers with reasons, earnings, FII/DII activity, policy and regulatory news, sector news.
**Indices & Sectoral Performance** - index levels with absolute and percentage changes, sector performance.
**Global & Macro Factors** - global markets, USD-INR, crude oil, bond yields, macro indicators.
**Final Takeaway & Market Outlook** - what may influence the next session.

Index data (verified, from the exchange feed):
{index_snapshot or "(not available)"}

News articles:
{news_text}"""
        return self.llm.chat(prompt, system="You are a precise equity market analyst covering India.")
