import { useEffect, useRef, useState } from "react";
import { Send } from "lucide-react";
import { Layout } from "@/components/layout/Layout";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import LineChartComponent from "./LineChartComponent";
import { api, formatNumber, formatPct, type NewsImage, type PricePoint, type Source } from "@/lib/api";
import NewsImages from "@/components/NewsImages";

type ChatResponse =
  | {
      type: "price";
      title: string;
      symbol: string;
      unit: string;
      price: number;
      change: number;
      change_pct: number;
      as_of: string;
      series: PricePoint[];
      recent: PricePoint[];
    }
  | { type: "summary"; title: string; html: string; sources: Source[]; images?: NewsImage[] }
  | {
      type: "gdp";
      country: string;
      rows: { year: string; gdp_usd_billions: number; growth_pct: number | null }[];
    }
  | { type: "text"; text: string };

interface Message {
  sender: "user" | "bot";
  content: JSX.Element;
  wide?: boolean;
}

const faqQuestions = [
  "How is the market today?",
  "Reliance share price",
  "Live gold prices?",
  "Latest news on Infosys",
  "GDP of India",
  "Bitcoin price",
];

const Sources = ({ sources }: { sources: Source[] }) =>
  sources.length ? (
    <div className="mt-3 pt-2 border-t text-xs text-muted-foreground space-y-1">
      <p className="font-medium">Sources</p>
      {sources.map((s, i) => (
        <a key={i} href={s.link} target="_blank" rel="noopener noreferrer" className="block underline truncate">
          {s.source ? `${s.source}: ` : ""}
          {s.title}
        </a>
      ))}
    </div>
  ) : null;

const renderResponse = (data: ChatResponse): Message => {
  switch (data.type) {
    case "price": {
      const up = data.change >= 0;
      return {
        sender: "bot",
        wide: true,
        content: (
          <div>
            <h3 className="text-lg font-bold">
              {data.title} <span className="text-sm font-normal text-muted-foreground">({data.symbol})</span>
            </h3>
            <p className="text-2xl font-bold">
              {formatNumber(data.price)} <span className="text-sm font-normal">{data.unit}</span>
            </p>
            <p className={`text-sm font-medium ${up ? "text-green-600" : "text-red-600"}`}>
              {up ? "+" : ""}
              {formatNumber(data.change)} ({formatPct(data.change_pct)}) - close of {data.as_of}
            </p>
            <div className="w-full mt-3">
              <LineChartComponent data={data.series} height={240} />
            </div>
            <ul className="mt-2 text-sm space-y-1">
              {data.recent.map((entry) => (
                <li key={entry.date} className="flex justify-between">
                  <span className="text-muted-foreground">{entry.date}</span>
                  <strong>{formatNumber(entry.value)}</strong>
                </li>
              ))}
            </ul>
          </div>
        ),
      };
    }
    case "summary":
      return {
        sender: "bot",
        content: (
          <div>
            {data.title && <h3 className="font-bold mb-2">{data.title}</h3>}
            {/* HTML is escaped and built by the backend (md_to_html). */}
            <div className="text-sm leading-relaxed" dangerouslySetInnerHTML={{ __html: data.html }} />
            <NewsImages images={data.images} heading="From the articles" />
            <Sources sources={data.sources} />
          </div>
        ),
      };
    case "gdp":
      return {
        sender: "bot",
        content: (
          <div>
            <h3 className="font-bold mb-2">GDP - {data.country}</h3>
            <table className="w-full text-sm border-collapse">
              <thead>
                <tr className="border-b">
                  <th className="text-left py-1 pr-6">Year</th>
                  <th className="text-right py-1 pr-6">GDP (US$ billion)</th>
                  <th className="text-right py-1">Real growth</th>
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row) => (
                  <tr key={row.year} className="border-b last:border-0">
                    <td className="py-1 pr-6">{row.year}</td>
                    <td className="py-1 pr-6 text-right">{row.gdp_usd_billions.toLocaleString("en-IN")}</td>
                    <td className="py-1 text-right">{row.growth_pct === null ? "-" : `${row.growth_pct}%`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="text-xs text-muted-foreground mt-2">Source: World Bank</p>
          </div>
        ),
      };
    default:
      return { sender: "bot", content: <p>{data.text || "No response available."}</p> };
  }
};

const Chat = () => {
  const [messages, setMessages] = useState<Message[]>([
    { sender: "bot", content: <p>Hello! Ask me about stocks, commodities, crypto, GDP or today's market news.</p> },
  ]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  const sendMessage = async (text: string = input) => {
    const query = text.trim();
    if (!query || loading) return;

    setMessages((prev) => [...prev, { sender: "user", content: <p>{query}</p> }]);
    setInput("");
    setLoading(true);

    try {
      const data = await api<ChatResponse>("/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }),
      });
      setMessages((prev) => [...prev, renderResponse(data)]);
    } catch (error) {
      setMessages((prev) => [
        ...prev,
        { sender: "bot", content: <p>Sorry, that didn't work: {(error as Error).message}</p> },
      ]);
    }
    setLoading(false);
  };

  return (
    <Layout>
      <div className="max-w-4xl mx-auto">
        <Card className="p-6">
          <div className="space-y-4">
            <div className="h-[60vh] overflow-y-auto border rounded-lg p-4">
              <div className="space-y-4">
                {messages.map((msg, index) => (
                  <div key={index} className={`flex gap-3 ${msg.sender === "user" ? "justify-end" : ""}`}>
                    {msg.sender === "bot" && (
                      <Avatar>
                        <AvatarImage src="/bot.png" />
                        <AvatarFallback>AI</AvatarFallback>
                      </Avatar>
                    )}
                    <div
                      className={`p-3 rounded-lg max-w-[85%] ${
                        msg.sender === "user" ? "bg-primary text-primary-foreground" : "bg-muted"
                      }`}
                      style={msg.wide ? { width: "85%" } : {}}
                    >
                      {msg.content}
                    </div>
                    {msg.sender === "user" && (
                      <Avatar>
                        <AvatarImage src="/boy.png" />
                        <AvatarFallback>ME</AvatarFallback>
                      </Avatar>
                    )}
                  </div>
                ))}
                {loading && (
                  <div className="flex gap-3">
                    <Avatar>
                      <AvatarImage src="/bot.png" />
                      <AvatarFallback>AI</AvatarFallback>
                    </Avatar>
                    <div className="bg-muted p-3 rounded-lg">
                      <p>Thinking...</p>
                    </div>
                  </div>
                )}
                <div ref={bottomRef} />
              </div>
            </div>

            <div className="flex flex-wrap gap-2">
              {faqQuestions.map((question) => (
                <Button key={question} variant="outline" size="sm" disabled={loading} onClick={() => sendMessage(question)}>
                  {question}
                </Button>
              ))}
            </div>

            <div className="flex gap-2">
              <Input
                placeholder="Type your message..."
                className="flex-1"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && sendMessage()}
              />
              <Button onClick={() => sendMessage()} disabled={loading}>
                <Send className="h-4 w-4 mr-2" />
                {loading ? "Loading..." : "Send"}
              </Button>
            </div>
          </div>
        </Card>
      </div>
    </Layout>
  );
};

export default Chat;
