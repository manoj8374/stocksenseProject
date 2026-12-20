import { useQuery } from "@tanstack/react-query";
import { TrendingDown, TrendingUp, Loader } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Layout } from "@/components/layout/Layout";
import LineChartComponent from "./LineChartComponent";
import { api, formatNumber, formatPct, type IndexQuote, type PricePoint } from "@/lib/api";

interface MarketData {
  nifty: PricePoint[];
  banknifty: PricePoint[];
  indices: IndexQuote[];
}

const Index = () => {
  const { data, isLoading, error } = useQuery({
    queryKey: ["market-data"],
    queryFn: () => api<MarketData>("/market-data"),
    refetchInterval: 5 * 60 * 1000,
  });

  return (
    <Layout>
      <div className="space-y-6 animate-fade-in">
        <h2 className="text-3xl font-bold">Market Overview</h2>

        {isLoading && (
          <div className="flex justify-center py-16">
            <Loader className="h-6 w-6 animate-spin" />
          </div>
        )}

        {error && (
          <Card className="p-6 border-destructive">
            <p className="font-medium">Could not load market data</p>
            <p className="text-sm text-muted-foreground">{(error as Error).message}</p>
          </Card>
        )}

        {data && (
          <>
            <section className="grid gap-4 md:grid-cols-3">
              {data.indices.map((index) => {
                const up = index.change >= 0;
                return (
                  <Card key={index.symbol} className="p-6 glass card-gradient">
                    <p className="text-sm text-muted-foreground">{index.name}</p>
                    <p className="text-2xl font-bold">{formatNumber(index.price)}</p>
                    <p className={`flex items-center gap-1 text-sm font-medium ${up ? "text-green-600" : "text-red-600"}`}>
                      {up ? <TrendingUp className="h-4 w-4" /> : <TrendingDown className="h-4 w-4" />}
                      {up ? "+" : ""}
                      {formatNumber(index.change)} ({formatPct(index.change_pct)})
                    </p>
                    <p className="text-xs text-muted-foreground mt-1">Close of {index.as_of}</p>
                  </Card>
                );
              })}
            </section>

            <section className="grid gap-6">
              <Card className="p-6 glass card-gradient">
                <h3 className="text-lg font-semibold mb-2">NIFTY 50 - last 30 days</h3>
                <LineChartComponent data={data.nifty} height={250} />
              </Card>
              <Card className="p-6 glass card-gradient">
                <h3 className="text-lg font-semibold mb-2">BANK NIFTY - last 30 days</h3>
                <LineChartComponent data={data.banknifty} height={250} />
              </Card>
            </section>
          </>
        )}
      </div>
    </Layout>
  );
};

export default Index;
