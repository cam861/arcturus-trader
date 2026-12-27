import { useState } from "react";
import { FileDown, Printer, RefreshCw } from "lucide-react";
import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";
import type { State } from "@/api";
import { Card } from "@/ui/card";
import { Input } from "@/ui/input";
import { Button } from "@/ui/button";
import { Progress } from "@/ui/progress";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
} from "@/ui/dropdown-menu";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  ChartLegend,
  ChartLegendContent,
  type ChartConfig,
} from "@/ui/chart";
import { Records } from "@/records";
import { Loading, Message, Stats, Status, timestamp } from "@/shared";
import {
  type Report,
  type Usage,
  type Value,
  formatted,
  number,
  nyDate,
  useRead,
} from "@/trading";
import { cn } from "@/utils";

const exports = {
  books: "Portfolio summary",
  daily: "Daily results",
  trades: "Trades",
  decisions: "Decisions",
  usage: "AI usage",
  reconciliation: "Broker reconciliation",
  outcomes: "Hypothetical outcomes",
};

function downloadQuery(dates: Pick<Report, "start" | "end">) {
  return new URLSearchParams({ start: dates.start, end: dates.end }).toString();
}

function Export({ report }: { report: Report }) {
  return (
    <div className="flex gap-2">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="outline">
            <FileDown />
            Export CSV
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {Object.entries(exports).map(([kind, label]) => (
            <DropdownMenuItem key={kind} asChild>
              <a
                href={"/api/reports/" + kind + ".csv?" + downloadQuery(report)}
                download
              >
                {label}
              </a>
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      <Button variant="outline" onClick={() => window.print()}>
        <Printer />
        Print
      </Button>
    </div>
  );
}

function Trends({
  title,
  data,
  config,
}: {
  title: string;
  data: Record<string, number | string | null>[];
  config: ChartConfig;
}) {
  if (!data.some((row) => Object.keys(config).some((key) => row[key] != null)))
    return null;
  return (
    <Card className="min-w-0 gap-4 p-5 shadow-none">
      <h2>{title}</h2>
      <ChartContainer className="aspect-auto h-64 w-full" config={config}>
        <LineChart data={data} accessibilityLayer>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="session"
            tickLine={false}
            axisLine={false}
            tickFormatter={(v) => v.slice(5)}
            tickMargin={9}
            minTickGap={30}
          />
          <YAxis
            domain={["auto", "auto"]}
            tickLine={false}
            axisLine={false}
            width={72}
            tickFormatter={(v) => formatted(v)}
          />
          <ChartTooltip content={<ChartTooltipContent />} />
          <ChartLegend content={<ChartLegendContent />} />
          {Object.keys(config).map((key, i) => (
            <Line
              key={key}
              dataKey={key}
              dot={data.length < 10}
              strokeWidth={2}
              strokeDasharray={[undefined, "5 3", undefined, "2 4"][i]}
              stroke={"var(--color-" + key + ")"}
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ChartContainer>
    </Card>
  );
}

function Performance({ report }: { report: Report }) {
  const [metric, setMetric] = useState<"equity_aud" | "net_aud">("equity_aud");
  const byDate = new Map<string, Record<string, number | string | null>>();
  for (const day of report.daily) {
    const point: Record<string, number | string | null> = byDate.get(
      day.session,
    ) ?? { session: day.session };
    point[day.portfolio] = number(day[metric]);
    byDate.set(day.session, point);
  }
  const points = Array.from(byDate.keys())
    .sort()
    .map((k) => byDate.get(k)!);
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-prose text-muted-foreground">
          The four simulated portfolios are independent. Each uses the same
          session dates and starting allocation.
        </p>
        <div
          role="group"
          aria-label="Performance series"
          className="flex gap-1"
        >
          {(["equity_aud", "net_aud"] as const).map((key) => (
            <Button
              key={key}
              size="sm"
              variant={metric === key ? "secondary" : "ghost"}
              aria-pressed={key === metric}
              onClick={() => setMetric(key)}
            >
              {key === "equity_aud" ? "Equity" : "Net P&L"}
            </Button>
          ))}
        </div>
      </div>
      <Trends
        title={
          metric === "equity_aud"
            ? "Simulated closing equity · AUD"
            : "Daily simulated net P&L · AUD"
        }
        data={points}
        config={{
          A: { label: "A", color: "var(--subtle)" },
          B: { label: "B", color: "var(--info)" },
          C: { label: "C", color: "var(--success)" },
          D: { label: "D", color: "var(--warning)" },
        }}
      />
      <Records
        title="Simulated performance"
        rows={report.books}
        empty="No performance records for this period."
        fields={[
          { key: "portfolio", label: "Portfolio" },
          { key: "sessions", label: "Sessions", numeric: true },
          { key: "trades", label: "Trades", numeric: true },
          {
            key: "net_aud",
            label: "Net AUD",
            numeric: true,
            render: (r) => formatted(r.net_aud),
          },
          {
            key: "return_pct",
            label: "Return %",
            numeric: true,
            render: (r) => formatted(r.return_pct),
          },
          {
            key: "max_drawdown_pct",
            label: "Drawdown %",
            numeric: true,
            render: (r) => formatted(r.max_drawdown_pct),
          },
          {
            key: "hit_pct",
            label: "Win %",
            numeric: true,
            render: (r) => formatted(r.hit_pct),
          },
          {
            key: "profit_factor",
            label: "Profit factor",
            numeric: true,
            render: (r) => formatted(r.profit_factor),
          },
          {
            key: "mean_aud",
            label: "Mean AUD",
            numeric: true,
            render: (r) => formatted(r.mean_aud),
          },
          {
            key: "turnover_aud",
            label: "Turnover AUD",
            numeric: true,
            render: (r) => formatted(r.turnover_aud),
          },
          {
            key: "cost_usd",
            label: "AI USD",
            numeric: true,
            render: (r) => formatted(r.cost_usd, 6),
          },
          {
            key: "cost_aud",
            label: "AI AUD",
            numeric: true,
            render: (r) => formatted(r.cost_aud, 6),
          },
          {
            key: "eligible",
            label: "Review",
            render: (r) => (r.eligible ? "Eligible" : "Insufficient evidence"),
          },
        ]}
      />
      {report.books.some((b) => !b.eligible) && (
        <Message>
          Review requires at least 60 sessions and 200 completed trades per
          strategy.
        </Message>
      )}
      <Records
        title="Paired AI contribution"
        rows={report.comparison}
        empty="No paired sessions available."
        fields={[
          { key: "pair", label: "Comparison" },
          { key: "sessions", label: "Sessions", numeric: true },
          {
            key: "net_aud",
            label: "Net AUD",
            numeric: true,
            render: (r) => formatted(r.net_aud),
          },
          {
            key: "low_aud",
            label: "Low AUD",
            numeric: true,
            render: (r) => formatted(r.low_aud),
          },
          {
            key: "high_aud",
            label: "High AUD",
            numeric: true,
            render: (r) => formatted(r.high_aud),
          },
        ]}
      />
      <Records
        title="Daily results by portfolio"
        rows={report.daily}
        empty="No simulated results."
        fields={[
          { key: "session", label: "Session" },
          { key: "portfolio", label: "Portfolio" },
          {
            key: "equity_aud",
            label: "Equity AUD",
            numeric: true,
            render: (r) => formatted(r.equity_aud),
          },
          {
            key: "net_aud",
            label: "Net AUD",
            numeric: true,
            render: (r) => formatted(r.net_aud),
          },
          { key: "trades", label: "Trades", numeric: true },
          {
            key: "cost_aud",
            label: "AI AUD",
            numeric: true,
            render: (r) => formatted(r.cost_aud, 6),
          },
        ]}
      />
    </>
  );
}

function Reconciliation({ report }: { report: Report }) {
  const currencies = Array.from(
    new Set(report.reconciliation.map((r) => r.currency)),
  );
  return (
    <>
      <p className="text-muted-foreground">
        Broker snapshots only. Review unexplained differences against the
        account statement before relying on balances.
      </p>
      {currencies.map((currency) => {
        const points = report.reconciliation
          .filter((r) => r.currency === currency)
          .map((r) => ({
            session: r.session,
            opening: number(r.opening),
            closing: number(r.closing),
          }))
          .sort((a, b) => a.session.localeCompare(b.session));
        return (
          <Trends
            key={currency}
            data={points}
            title={"Broker equity · " + (currency ?? "currency unknown")}
            config={{
              opening: { label: "Opening", color: "var(--subtle)" },
              closing: { label: "Closing", color: "var(--info)" },
            }}
          />
        );
      })}
      <Records
        title="Daily reconciliation"
        rows={report.reconciliation}
        empty="No broker observations for these sessions."
        fields={[
          { key: "session", label: "Session" },
          { key: "currency", label: "Currency" },
          {
            key: "status",
            label: "Status",
            render: (r) => <Status status={r.status} />,
          },
          {
            key: "difference",
            label: "Difference",
            numeric: true,
            render: (r) => formatted(r.difference),
          },
          {
            key: "opening",
            label: "Opening",
            numeric: true,
            render: (r) => formatted(r.opening),
          },
          {
            key: "closing",
            label: "Closing",
            numeric: true,
            render: (r) => formatted(r.closing),
          },
          {
            key: "realized",
            label: "Realised",
            numeric: true,
            render: (r) => formatted(r.realized),
          },
          {
            key: "unrealized_change",
            label: "Unrealised change",
            numeric: true,
            render: (r) => formatted(r.unrealized_change),
          },
        ]}
      />
    </>
  );
}

function Budget({
  period,
  spent,
  limit,
}: {
  period: string;
  spent: Value;
  limit: Value;
}) {
  const cap = number(limit),
    total = number(spent);
  const percent =
    cap != null && cap > 0 && total != null ? (100 * total) / cap : null;
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap justify-between gap-2">
        <span className="font-medium">{period}</span>
        <span className="font-mono text-xs">
          {formatted(spent, 6)} / {formatted(limit)} USD
        </span>
      </div>
      {percent == null ? (
        <span className="text-muted-foreground">No active cap</span>
      ) : (
        <>
          <Progress
            className={cn(
              percent >= 80 ? "[&>div]:bg-warning" : "[&>div]:bg-info",
            )}
            aria-label={period + " budget"}
            value={Math.min(100, Math.max(0, percent))}
          />
          <span
            className={cn(
              "text-xs",
              percent >= 80 ? "text-warning" : "text-muted-foreground",
            )}
          >
            {formatted(percent, 1)}% used
            {percent >= 100
              ? " · Limit reached"
              : percent >= 80
                ? " · Near limit"
                : ""}
          </span>
        </>
      )}
    </div>
  );
}

function UsagePanel({ usage }: { usage: Usage }) {
  return (
    <Card className="gap-5 p-5 shadow-none">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2>Current AI budget</h2>
        <Status
          status={
            usage.configured
              ? "Configured"
              : usage.enabled
                ? "Blocked"
                : "Disabled"
          }
        />
      </div>
      <p className="text-muted-foreground">
        Daily and monthly windows reset at midnight UTC. Unsettled attempts
        reserve their maximum cost.
      </p>
      <div className="grid gap-6 xl:grid-cols-2">
        <Budget period="Today" spent={usage.today} limit={usage.daily_limit} />
        <Budget
          period="This month"
          spent={usage.month}
          limit={usage.monthly_limit}
        />
      </div>
      <Stats
        values={[
          ["Model", usage.model],
          ["Monthly attempts", usage.attempts],
          ["Pending settlement", usage.pending],
        ]}
      />
    </Card>
  );
}

function Outcomes({ report }: { report: Report }) {
  return (
    <>
      <p className="text-muted-foreground">
        These hypothetical results for declined candidates are excluded from
        booked performance.
      </p>
      <Records
        title="Hypothetical outcomes"
        rows={report.outcomes}
        empty="No hypothetical outcomes for this period."
        fields={[
          { key: "at", label: "Time", render: (r) => timestamp(r.at) },
          { key: "symbol", label: "Symbol" },
          { key: "portfolio", label: "Portfolio" },
          {
            key: "verdict",
            label: "Verdict",
            render: (r) => <Status status={r.verdict} />,
          },
          {
            key: "net_aud",
            label: "Net AUD",
            numeric: true,
            render: (r) => formatted(r.net_aud),
          },
        ]}
      />
    </>
  );
}

function UsageHistory({ report }: { report: Report }) {
  return (
    <Records
      title="Provider attempts"
      rows={report.usage}
      empty="No billed or pending attempts for this period."
      fields={[
        { key: "at", label: "Time", render: (r) => timestamp(r.at) },
        { key: "model", label: "Model" },
        { key: "purpose", label: "Purpose" },
        {
          key: "status",
          label: "Status",
          render: (r) => <Status status={r.status} />,
        },
        { key: "tokens", label: "Tokens", numeric: true },
        {
          key: "cost_usd",
          label: "Cost USD",
          numeric: true,
          render: (r) =>
            r.cost_usd == null ? "Pending" : formatted(r.cost_usd, 6),
        },
      ]}
    />
  );
}
const views = {
  Performance: Performance,
  Reconciliation: Reconciliation,
  Hypothetical: Outcomes,
};
function period(days: number) {
  const end = nyDate(new Date());
  const start = new Date(Date.parse(end) - (days - 1) * 86400000)
    .toISOString()
    .slice(0, 10);
  return { start, end };
}
export default function Reports({
  state,
  usage,
}: {
  state: State;
  usage: boolean;
}) {
  const [dates, setDates] = useState(() => period(90));
  const [draft, setDraft] = useState(dates);
  const [view, setView] = useState<keyof typeof views>("Performance");
  const resource = useRead<Report>("/api/reports?" + downloadQuery(dates));
  const report = resource.data;
  const Surface = usage ? UsageHistory : views[view];
  return (
    <>
      {usage && <UsagePanel usage={state.usage} />}
      <div className="flex flex-wrap items-center justify-between gap-3 print:hidden">
        <div className="flex flex-wrap gap-1">
          {!usage &&
            Object.keys(views).map((v) => (
              <Button
                key={v}
                size="sm"
                variant={v === view ? "secondary" : "ghost"}
                aria-pressed={v === view}
                onClick={() => setView(v as keyof typeof views)}
              >
                {v}
              </Button>
            ))}
        </div>
        {report && <Export report={report} />}
      </div>
      <form
        className="flex flex-wrap items-end gap-3 print:hidden"
        onSubmit={(e) => {
          e.preventDefault();
          setDates(draft);
          resource.retry();
        }}
      >
        <label className="grid gap-1.5 text-xs font-medium">
          From
          <Input
            type="date"
            required
            max={draft.end}
            value={draft.start}
            onChange={(e) => setDraft({ ...draft, start: e.target.value })}
          />
        </label>
        <label className="grid gap-1.5 text-xs font-medium">
          Through
          <Input
            type="date"
            required
            min={draft.start}
            value={draft.end}
            onChange={(e) => setDraft({ ...draft, end: e.target.value })}
          />
        </label>
        <Button>
          <RefreshCw />
          Apply
        </Button>
        <div className="flex flex-wrap gap-1">
          {[1, 7, 30, 90].map((days) => (
            <Button
              type="button"
              variant="ghost"
              key={days}
              onClick={() => {
                const range = period(days);
                setDraft(range);
                setDates(range);
              }}
            >
              {days === 1 ? "Today" : days + " days"}
            </Button>
          ))}
        </div>
      </form>
      {!report ? (
        <Loading {...resource} />
      ) : (
        <>
          <p className="text-xs text-muted-foreground">
            {state.profile.toUpperCase()} · {state.account ?? "Unlinked"} ·{" "}
            {report.start} – {report.end} · Generated {timestamp(report.as_of)}
          </p>
          <Surface report={report} />
        </>
      )}
    </>
  );
}
