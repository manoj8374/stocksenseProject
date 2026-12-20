import { useQuery } from "@tanstack/react-query";
import { Loader, Minus, TrendingDown, TrendingUp } from "lucide-react";
import { Layout } from "@/components/layout/Layout";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { api, formatPct, type Source } from "@/lib/api";

interface Alert {
  symbol: string;
  name: string;
  price: number;
  change: number;
  change_pct: number;
  severity: "high" | "medium" | "info";
  as_of: string;
  message: string;
}

interface AlertsResponse {
  alerts: Alert[];
  headlines: Source[];
}

const Alerts = () => {
  const { data, isLoading, error } = useQuery({
    queryKey: ["alerts"],
    queryFn: () => api<AlertsResponse>("/alerts"),
    refetchInterval: 5 * 60 * 1000,
  });

  const notable = data?.alerts.filter((a) => a.severity !== "info") ?? [];
  const quiet = data?.alerts.filter((a) => a.severity === "info") ?? [];

  const row = (alert: Alert) => {
    const up = alert.change_pct > 0;
    const flat = alert.change_pct === 0;
    const Icon = flat ? Minus : up ? TrendingUp : TrendingDown;
    const tone = flat
      ? "bg-muted text-muted-foreground"
      : up
        ? "bg-green-100 text-green-600 dark:bg-green-900 dark:text-green-300"
        : "bg-red-100 text-red-600 dark:bg-red-900 dark:text-red-300";
    return (
      <Card key={alert.symbol} className="p-4">
        <div className="flex items-center gap-4">
          <div className={`p-3 rounded-full ${tone}`}>
            <Icon className="h-5 w-5" />
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h3 className="font-semibold">{alert.name}</h3>
              <Badge
                variant={flat ? "secondary" : up ? "default" : "destructive"}
                className={up ? "bg-green-500 hover:bg-green-500" : ""}
              >
                {formatPct(alert.change_pct)}
              </Badge>
              {alert.severity === "high" && <Badge variant="outline">Big move</Badge>}
            </div>
            <p className="text-sm text-muted-foreground">{alert.message}</p>
          </div>
        </div>
      </Card>
    );
  };

  return (
    <Layout>
      <div className="space-y-6">
        <h2 className="text-3xl font-bold">Alerts</h2>

        {isLoading && (
          <div className="flex justify-center py-16">
            <Loader className="h-6 w-6 animate-spin" />
          </div>
        )}

        {error && (
          <Card className="p-6 border-destructive">
            <p className="font-medium">Could not load alerts</p>
            <p className="text-sm text-muted-foreground">{(error as Error).message}</p>
          </Card>
        )}

        {data && (
          <>
            <section className="space-y-3">
              <h3 className="text-lg font-semibold">Notable moves (1% or more)</h3>
              {notable.length ? (
                <div className="grid gap-3">{notable.map(row)}</div>
              ) : (
                <p className="text-sm text-muted-foreground">No moves of 1% or more on the watchlist in the last session.</p>
              )}
            </section>

            {data.headlines.length > 0 && (
              <section className="space-y-3">
                <h3 className="text-lg font-semibold">Top headlines</h3>
                <Card className="p-4">
                  <ul className="space-y-2 text-sm">
                    {data.headlines.map((h, i) => (
                      <li key={i}>
                        <a href={h.link} target="_blank" rel="noopener noreferrer" className="underline">
                          {h.title}
                        </a>
                        {h.source && <span className="text-muted-foreground"> - {h.source}</span>}
                      </li>
                    ))}
                  </ul>
                </Card>
              </section>
            )}

            {quiet.length > 0 && (
              <section className="space-y-3">
                <h3 className="text-lg font-semibold">Rest of the watchlist</h3>
                <div className="grid gap-3">{quiet.map(row)}</div>
              </section>
            )}
          </>
        )}
      </div>
    </Layout>
  );
};

export default Alerts;
