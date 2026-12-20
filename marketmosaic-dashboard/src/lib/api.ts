// Backend base URL. Set VITE_API_URL at build time for deployments;
// in local development it defaults to port 8000 on the same host.
const configured = (import.meta.env.VITE_API_URL as string | undefined)?.trim();

export const API_BASE = (
  configured
    ? /^https?:\/\//.test(configured)
      ? configured
      : `https://${configured}`
    : `http://${window.location.hostname}:8000`
).replace(/\/+$/, "");

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, init);
  } catch {
    throw new Error(`Cannot reach the StockSense server at ${API_BASE}. Is the backend running?`);
  }
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* keep the generic message */
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export interface PricePoint {
  name: string;
  date: string;
  value: number;
}

export interface Source {
  title: string;
  link: string;
  source: string;
}

// A chart or table found in a news article. thumb and full are paths on the backend.
export interface NewsImage {
  kind: string;
  title: string;
  description: string;
  thumb: string;
  full: string;
  article_title: string;
  link: string;
  source: string;
  score: number | null;
}

export interface IndexQuote {
  symbol: string;
  name: string;
  price: number;
  change: number;
  change_pct: number;
  as_of: string;
}

export const formatNumber = (value: number) =>
  value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const formatPct = (value: number) => `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
