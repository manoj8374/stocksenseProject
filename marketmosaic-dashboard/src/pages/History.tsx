import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Layout } from "@/components/layout/Layout";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, type NewsImage, type Source } from "@/lib/api";
import NewsImages from "@/components/NewsImages";

interface DailyReport {
  date: string;
  report: string;
  sources: Source[];
  images?: NewsImage[];
  based_on: string;
}

const History = () => {
  const queryClient = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);

  const { data, isLoading, error } = useQuery({
    queryKey: ["daily-report"],
    queryFn: () => api<DailyReport>("/daily-report"),
    staleTime: 30 * 60 * 1000,
    retry: false,
  });

  const regenerate = async () => {
    setRefreshing(true);
    try {
      const fresh = await api<DailyReport>("/daily-report?refresh=true");
      queryClient.setQueryData(["daily-report"], fresh);
    } catch {
      await queryClient.invalidateQueries({ queryKey: ["daily-report"] });
    }
    setRefreshing(false);
  };

  const busy = isLoading || refreshing;

  return (
    <Layout>
      <div className="space-y-6">
        <div className="flex items-center justify-between">
          <h2 className="text-3xl font-bold">Daily Market Report</h2>
          <Button variant="outline" onClick={regenerate} disabled={busy}>
            <RefreshCw className={`h-4 w-4 mr-2 ${busy ? "animate-spin" : ""}`} />
            Regenerate
          </Button>
        </div>

        {busy && !data && (
          <Card className="p-10 flex flex-col items-center gap-3">
            <Loader className="h-6 w-6 animate-spin" />
            <p className="text-sm text-muted-foreground">Reading today's news and writing the report...</p>
          </Card>
        )}

        {error && !data && (
          <Card className="p-6 border-destructive">
            <p className="font-medium">Could not generate the report</p>
            <p className="text-sm text-muted-foreground">{(error as Error).message}</p>
          </Card>
        )}

        {data && (
          <Card className="p-6 space-y-4">
            <div className="flex justify-between items-start">
              <div>
                <h3 className="text-xl font-semibold">Today's Market Summary</h3>
                <p className="text-sm text-muted-foreground">
                  {new Date(`${data.date}T00:00:00`).toLocaleDateString("en-IN", {
                    day: "numeric",
                    month: "long",
                    year: "numeric",
                  })}{" "}
                  - based on {data.based_on}
                </p>
              </div>
              <Badge>AI Generated</Badge>
            </div>

            {/* HTML is escaped and built by the backend (md_to_html). */}
            <div className="text-sm leading-relaxed" dangerouslySetInnerHTML={{ __html: data.report }} />
            <NewsImages images={data.images} heading="Charts and tables from today's news" />

            {data.sources.length > 0 && (
              <div className="pt-3 border-t">
                <h4 className="text-sm font-medium text-muted-foreground mb-2">Sources</h4>
                <ul className="text-sm space-y-1">
                  {data.sources.map((s, i) => (
                    <li key={i} className="truncate">
                      <a href={s.link} target="_blank" rel="noopener noreferrer" className="underline">
                        {s.source ? `${s.source}: ` : ""}
                        {s.title}
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </Card>
        )}
      </div>
    </Layout>
  );
};

export default History;
