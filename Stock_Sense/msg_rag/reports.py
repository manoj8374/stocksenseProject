"""Company fundamentals RAG (standalone script, not used by the API).

Scrapes a screener.in company page, extracts structured data with the LLM,
stores it in Qdrant and answers questions about it:   python reports.py
"""
import json
import os
import uuid
from pathlib import Path

from dotenv import load_dotenv
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct, VectorParams, Distance

from llm import LLM
from news_processor import EmbeddingModel, scrape_article

class StockDataScraper:
    def __init__(self, url):
        self.url = url
        self.scraped_text = ""
    
    def scrape(self):
        self.scraped_text = scrape_article(self.url)
        return self.scraped_text

class DataExtractor:
    def __init__(self, llm):
        self.llm_client = llm
        self.company_format = { 
            "Company": "[Company Name]",
            "Stock Info": {
                "BSE Code": "[BSE Code]",
                "NSE Code": "[NSE Code]",
                "Current Price": "[Current Price]",
                "Market Cap (Cr)": "[Market Cap in Crores]",
                "High/Low": ["[High Price]", "[Low Price]"],
                "Stock P/E": "[Stock P/E ratio]",
                "Book Value (₹)": "[Book Value]",
                "Dividend Yield (%)": "[Dividend Yield]",
                "ROCE (%)": "[Return on Capital Employed]",
                "ROE (%)": "[Return on Equity]",
                "Face Value (₹)": "[Face Value]"
            },
            "Financials": {},
            "Ratios": {},
            "Shareholding Pattern": {},
            "Announcements": []
        }
    
    def extract(self, scraped_text):
        prompt = f"""Convert the following text into a JSON object using this template.
Respond with ONLY the JSON object.

Template:
{json.dumps(self.company_format, ensure_ascii=False)}

Text:
{scraped_text}"""
        data = self.llm_client.chat_json(prompt, system="Extract company data accurately.")
        if data is None:
            print("The model did not return valid JSON.")
        return data

class QdrantDatabase:
    def __init__(self, api_key, url, collection_name, vector_size=384):
        self.client = QdrantClient(url=url, api_key=api_key, timeout=60)
        self.collection_name = collection_name
        self.vector_size = vector_size
        self.ensure_collection()

    def ensure_collection(self):
        try:
            existing_collections = self.client.get_collections()
            collection_names = [collection.name for collection in existing_collections.collections]
            if self.collection_name not in collection_names:
                self.client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config=VectorParams(size=self.vector_size, distance=Distance.COSINE)
                )
                print(f"Collection '{self.collection_name}' created successfully.")
            else:
                print(f"Collection '{self.collection_name}' already exists.")
        except Exception as e:
            print(f"Error occurred while checking/creating collection: {e}")
    
    def insert_data(self, company_data, model):
        points = []
        section_names = ["Stock Info", "Financials", "Ratios", "Shareholding Pattern", "Announcements"]

        for section in section_names:
            if section in company_data:
                text_data = f"{section}: {company_data[section]}"
                vector = [float(x) for x in model.get_embedding(text_data)]
                points.append(PointStruct(
                    id=str(uuid.uuid4()),
                    vector=vector,
                    payload={"Company": company_data["Company"], "Section": section, "Data": company_data[section]}
                ))
        self.client.upsert(collection_name=self.collection_name, points=points)

    def query(self, query_text, model):
        result = self.client.query_points(
            collection_name=self.collection_name,
            query=[float(x) for x in model.get_embedding(query_text)],
            limit=2,
            with_payload=True,
        )
        return [point.payload for point in result.points] or "No relevant data found."

class StockInfoChatbot:
    def __init__(self, llm_client, db):
        self.llm_client = llm_client
        self.db = db
    
    def get_response(self, query_text, model):
        context = self.db.query(query_text, model)
        prompt = f"Based on this company data:\n{context}\n\nAnswer the question: {query_text}"
        return self.llm_client.chat(prompt, system="You are an equity research assistant. Use only the data provided.")


if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parent / ".env")
    SCRAPER_URL = "https://www.screener.in/company/INFY/consolidated/"
    COLLECTION_NAME = "company_info"

    llm = LLM(os.getenv("GROQ_API_KEY"), os.getenv("GROQ_MODEL") or None)
    model = EmbeddingModel()

    scraped_data = StockDataScraper(SCRAPER_URL).scrape()
    company_data = DataExtractor(llm).extract(scraped_data)
    if not company_data:
        raise SystemExit("Could not extract company data.")

    db = QdrantDatabase(os.getenv("QDRANT_API_KEY"), os.getenv("QDRANT_URL"), COLLECTION_NAME)
    db.insert_data(company_data, model)

    chatbot = StockInfoChatbot(llm, db)
    print(chatbot.get_response("Infosys latest results?", model))
