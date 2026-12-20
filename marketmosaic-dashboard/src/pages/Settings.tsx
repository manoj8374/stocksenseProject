import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Loader, XCircle } from "lucide-react";
import { useState } from "react";
import { Layout } from "@/components/layout/Layout";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { API_BASE, api } from "@/lib/api";

interface Health {
  status: string;
  chat_and_reports: boolean;
  model: string;
  news_archive: boolean;
  keys: Record<string, boolean>;
}

const StatusRow = ({ ok, label, hint }: { ok: boolean; label: string; hint: string }) => (
  <div className="flex items-start gap-3">
    {ok ? (
      <CheckCircle2 className="h-5 w-5 text-green-600 mt-0.5 shrink-0" />
    ) : (
      <XCircle className="h-5 w-5 text-red-600 mt-0.5 shrink-0" />
    )}
    <div>
      <p className="font-medium">{label}</p>
      <p className="text-sm text-muted-foreground">{hint}</p>
    </div>
  </div>
);

const Settings = () => {
  const { data, isLoading, error } = useQuery({
    queryKey: ["health"],
    queryFn: () => api<Health>("/health"),
    retry: false,
  });
  const [newsMessage, setNewsMessage] = useState("");
  const [starting, setStarting] = useState(false);

  const collectNews = async () => {
    setStarting(true);
    try {
      const result = await api<{ message: string }>("/storing_articles", { method: "POST" });
      setNewsMessage(result.message);
    } catch (e) {
      setNewsMessage((e as Error).message);
    }
    setStarting(false);
  };

  return (
    <Layout>
      <div className="space-y-6">
        <h2 className="text-3xl font-bold">Settings</h2>

        <Card className="p-6 space-y-6">
          <div>
            <h3 className="text-lg font-semibold mb-1">Server status</h3>
            <p className="text-sm text-muted-foreground mb-4 break-all">Backend: {API_BASE}</p>

            {isLoading && <Loader className="h-5 w-5 animate-spin" />}
            {error && <StatusRow ok={false} label="Backend unreachable" hint={(error as Error).message} />}

            {data && (
              <div className="space-y-4">
                <StatusRow ok label="Market data, charts and alerts" hint="Yahoo Finance - no key needed." />
                <StatusRow
                  ok={data.chat_and_reports}
                  label="AI chat and daily report"
                  hint={data.chat_and_reports ? `Using Groq model ${data.model}.` : "Add GROQ_API_KEY on the server to enable."}
                />
                <StatusRow
                  ok={data.news_archive}
                  label="Daily news archive"
                  hint={
                    data.news_archive
                      ? "News is collected into Qdrant automatically every day."
                      : "Optional. Add QDRANT_URL and QDRANT_API_KEY to enable. Reports use live headlines meanwhile."
                  }
                />
              </div>
            )}
          </div>

          {data && (
            <>
              <Separator />
              <div>
                <h3 className="text-lg font-semibold mb-3">API keys on the server</h3>
                <ul className="grid gap-2 sm:grid-cols-2 text-sm">
                  {Object.entries(data.keys).map(([name, set]) => (
                    <li key={name} className="flex items-center gap-2">
                      {set ? (
                        <CheckCircle2 className="h-4 w-4 text-green-600" />
                      ) : (
                        <XCircle className="h-4 w-4 text-muted-foreground" />
                      )}
                      <code>{name}</code>
                      <span className="text-muted-foreground">{set ? "set" : "not set"}</span>
                    </li>
                  ))}
                </ul>
              </div>

              <Separator />
              <div>
                <h3 className="text-lg font-semibold mb-1">Collect news now</h3>
                <p className="text-sm text-muted-foreground mb-3">
                  Fetches and stores today's market news immediately instead of waiting for the daily job.
                </p>
                <Button onClick={collectNews} disabled={starting || !data.news_archive}>
                  {starting ? "Starting..." : "Collect today's news"}
                </Button>
                {newsMessage && <p className="text-sm mt-3">{newsMessage}</p>}
              </div>
            </>
          )}
        </Card>
      </div>
    </Layout>
  );
};

export default Settings;
