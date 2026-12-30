import { useState } from "react";
import {
  Archive,
  ArchiveRestore,
  FileDown,
  Plus,
  Radio,
  Search,
  X,
} from "lucide-react";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  XAxis,
  YAxis,
} from "recharts";
import type { Controls, State, Ticker } from "@/api";
import { capBands, emptyFilters, filterWatchlist } from "@/watchlist";
import { TickerSearch } from "@/ticker-search";
import { Input } from "@/ui/input";
import { cn } from "@/utils";
import { ChartContainer, ChartTooltip } from "@/ui/chart";
import { Card } from "@/ui/card";
import { Progress } from "@/ui/progress";
import { Button } from "@/ui/button";
import { Loading, Stats, Status, timestamp } from "@/shared";
import { Records } from "@/records";
import {
  type Feed,
  type Intraday,
  formatted,
  number,
  nyDate,
  nyTime,
  useRead,
} from "@/trading";

type Quote = Feed["symbols"][number];
function QuoteStatus({ quote }: { quote: Quote }) {
  if (!quote.at) return <Status status="Waiting" />;
  if (!quote.realtime) return <Status status="Unqualified" />;
  return <Status status={quote.fresh ? "Real-time" : "Stale"} />;
}

type Entry = State["watchlist"][number];
const usd = new Intl.NumberFormat("en-US", {
  notation: "compact",
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});

function StockDetails({
  item,
  configured,
}: {
  item: Entry;
  configured: boolean;
}) {
  const data = item.reference_data;
  const previous = data?.previous;
  return (
    <div className="grid gap-4 border-t pt-4">
      <Stats
        values={[
          ["Exchange", item.exchange],
          ["Sector", item.sector],
          ["Industry", item.industry],
          [
            "Market cap",
            data?.market_cap == null ? "—" : usd.format(data.market_cap),
          ],
        ]}
      />
      {data ? (
        <>
          <div className="flex flex-wrap items-baseline justify-between gap-1">
            <h3 className="text-sm font-medium">
              {item.archived ? "Saved session" : "Previous session"} ·{" "}
              {data.session}
            </h3>
            <span className="text-xs text-muted-foreground">
              Massive · Split-adjusted · USD
            </span>
          </div>
          <Stats
            values={[
              ["Open", formatted(previous?.open)],
              ["High", formatted(previous?.high)],
              ["Low", formatted(previous?.low)],
              ["Close", formatted(previous?.close)],
              ["Volume", formatted(previous?.volume, 0)],
              ["52W low", formatted(data.low_52w)],
              ["52W high", formatted(data.high_52w)],
            ]}
          />
          {data.retrying && !item.archived && configured && (
            <p className="text-xs text-muted-foreground">
              Some data is unavailable. The worker will retry automatically.
            </p>
          )}
        </>
      ) : (
        <p className="text-xs text-muted-foreground">
          {item.archived
            ? "No saved daily data."
            : configured
              ? "Waiting for Massive stock data…"
              : "Configure Massive for market cap and daily prices."}
        </p>
      )}
    </div>
  );
}

function PriceChart({
  item,
  configured,
  quote,
  disabled,
  edit,
}: {
  item: Entry;
  configured: boolean;
  quote?: Quote;
  disabled: boolean;
  edit: (symbol: string, archive: boolean) => void;
}) {
  const [range, setRange] = useState(0);
  const [session, setSession] = useState("");
  const today = nyDate(new Date());
  const resource = useRead<Intraday>(
    "/api/chart/" +
      encodeURIComponent(item.symbol) +
      (session ? "?session=" + session : ""),
    session && session !== today ? undefined : 5000,
  );
  const { data } = resource;
  const bars = data?.bars.slice(-range) ?? [];
  // Break the line across missing minutes without putting invented bars in the table.
  const points = bars.flatMap((b, i) => {
    const point = {
      ...b,
      time: nyTime(b.at),
      volume: number(b.volume),
      close: number(b.close),
      vwap: number(b.vwap),
    };
    if (!i || Date.parse(b.at) - Date.parse(bars[i - 1].at) <= 60_000)
      return [point];
    return [
      { ...point, time: "Gap", volume: null, close: null, vwap: null },
      point,
    ];
  });
  return (
    <Card className="min-w-0 gap-5 p-5 shadow-none">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <h2 className="font-mono text-xl">{item.symbol}</h2>
          {item.archived ? (
            <Status status="Archived" />
          ) : (
            quote && <QuoteStatus quote={quote} />
          )}
        </div>
        <Button
          variant="outline"
          size="sm"
          disabled={disabled}
          title={
            item.archived
              ? "Resume streaming"
              : "Stop streaming and retain history"
          }
          onClick={() => edit(item.symbol, !item.archived)}
        >
          {item.archived ? <ArchiveRestore /> : <Archive />}
          {item.archived ? "Restore" : "Archive"} {item.symbol}
        </Button>
      </div>
      {item.name && (
        <p className="-mt-4 text-sm text-muted-foreground">{item.name}</p>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Input
          type="date"
          aria-label="Chart session (New York)"
          className="h-8 w-auto"
          value={session || today}
          max={today}
          onChange={(e) =>
            setSession(e.target.value === today ? "" : e.target.value)
          }
        />
        <div className="flex gap-1" role="group" aria-label="Displayed bars">
          {[30, 60, 0].map((n) => (
            <Button
              size="sm"
              variant={n === range ? "secondary" : "ghost"}
              aria-pressed={n === range}
              key={n}
              onClick={() => setRange(n)}
            >
              {n ? n + " bars" : "Session"}
            </Button>
          ))}
        </div>
      </div>
      {item.archived && (
        <p className="text-sm text-muted-foreground">
          Streaming stopped. Select a date to view saved bars.
        </p>
      )}
      {quote && !session && (
        <div className="grid grid-cols-2 gap-4 text-xs sm:grid-cols-4">
          {(
            [
              ["Bid", quote.bid],
              ["Ask", quote.ask],
              ["VWAP", quote.vwap],
              ["Age (s)", quote.age_seconds],
            ] as const
          ).map(([label, value]) => (
            <div className="grid gap-1" key={label}>
              <span className="text-muted-foreground">{label}</span>
              <span className="font-mono text-sm">{formatted(value)}</span>
            </div>
          ))}
        </div>
      )}
      {!data ? (
        <Loading {...resource} />
      ) : !bars.length ? (
        <p className="border-t pt-4 text-muted-foreground">
          No IBKR bars recorded for {item.symbol} in this session.
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs font-medium">
            <span className="text-info">Close</span>
            <span className="text-warning">VWAP</span>
            <span className="text-muted-foreground">Volume</span>
            <span className="ml-auto text-muted-foreground">
              {data.session} · New York
            </span>
          </div>
          <ChartContainer
            className="aspect-auto h-64 w-full"
            config={{
              close: { label: "Close", color: "var(--info)" },
              vwap: { label: "VWAP", color: "var(--warning)" },
              volume: { label: "Volume", color: "var(--subtle)" },
            }}
          >
            <ComposedChart
              data={points}
              accessibilityLayer
              margin={{ left: 4, right: 4, top: 5, bottom: 0 }}
            >
              <CartesianGrid vertical={false} stroke="var(--border)" />
              <XAxis
                dataKey="time"
                tickLine={false}
                axisLine={false}
                tickMargin={9}
                minTickGap={30}
              />
              <YAxis
                yAxisId="price"
                orientation="right"
                tickLine={false}
                axisLine={false}
                width={66}
                tickFormatter={(v) => formatted(v)}
                domain={["auto", "auto"]}
              />
              <YAxis
                yAxisId="volume"
                domain={[0, (max: number) => max * 5]}
                hide
              />
              <ChartTooltip
                content={({ active, payload }) => {
                  const point = payload?.[0]?.payload as
                    (typeof points)[number] | undefined;
                  return active && point && point.close != null ? (
                    <div className="grid gap-1 rounded-md border bg-popover p-3 font-mono text-xs shadow-lg">
                      <strong>
                        {point.time} ET ·{" "}
                        {point.complete ? "Complete" : "Partial"}
                      </strong>
                      <span>
                        O {point.open ?? "—"} · H {point.high ?? "—"}
                      </span>
                      <span>
                        L {point.low ?? "—"} · C {point.close ?? "—"}
                      </span>
                      <span>
                        VWAP {formatted(point.vwap)} · Vol{" "}
                        {formatted(point.volume, 0)}
                      </span>
                    </div>
                  ) : null;
                }}
              />
              <Bar
                yAxisId="volume"
                dataKey="volume"
                fill="var(--color-volume)"
                opacity={0.45}
                isAnimationActive={false}
              />
              <Line
                yAxisId="price"
                dataKey="close"
                stroke="var(--color-close)"
                strokeWidth={2}
                dot={bars.length < 3}
                isAnimationActive={false}
              />
              <Line
                yAxisId="price"
                dataKey="vwap"
                stroke="var(--color-vwap)"
                strokeDasharray="4 4"
                dot={false}
                isAnimationActive={false}
              />
            </ComposedChart>
          </ChartContainer>
          <details>
            <summary className="cursor-pointer text-xs font-medium text-muted-foreground">
              View underlying OHLCV bars
            </summary>
            <Records
              title="Displayed bars"
              rows={bars.slice().reverse()}
              fields={[
                { key: "at", label: "New York", render: (r) => nyTime(r.at) },
                { key: "open", label: "Open", numeric: true },
                { key: "high", label: "High", numeric: true },
                { key: "low", label: "Low", numeric: true },
                { key: "close", label: "Close", numeric: true },
                { key: "volume", label: "Volume", numeric: true },
                { key: "vwap", label: "VWAP", numeric: true },
                { key: "complete", label: "Complete" },
              ]}
              empty="No bars available."
            />
          </details>
        </>
      )}
      <p className="text-xs text-muted-foreground">
        IBKR · Contract {item.conid}
        {quote && " · Last quote " + timestamp(quote.at)}
      </p>
      <StockDetails item={item} configured={configured} />
    </Card>
  );
}

function Qualification({ feed }: { feed: Feed }) {
  const q = feed.qualification;
  return (
    <>
      <Card className="gap-4 p-5 shadow-none">
        <div className="flex flex-wrap justify-between gap-3">
          <h2>IBKR and Massive feed qualification</h2>
          <span
            className={cn(
              "text-sm font-semibold",
              q.status === "Pass"
                ? "text-success"
                : q.status === "Fail"
                  ? "text-destructive"
                  : "text-warning",
            )}
          >
            {q.status}
          </span>
        </div>
        <p className="text-muted-foreground">{q.reason}</p>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="max-w-prose text-[13px] text-muted-foreground">
            Compare each recorded session with{" "}
            <a
              className="text-info hover:underline"
              href="#history/qualification"
            >
              unadjusted 1-minute Massive bars
            </a>
            . Approval requires separate owner review of the mapping and
            differences.
          </p>
          <Button variant="outline" asChild>
            <a href="/api/feed/report" download="arcturus-feed-report.json">
              <FileDown />
              Download JSON
            </a>
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-sm font-medium">
            {q.sessions} / {q.required} sessions
          </span>
          <Progress
            className="h-1.5 min-w-24 flex-1"
            value={Math.min(100, (100 * q.sessions) / q.required)}
            aria-label="Qualification sessions"
          />
        </div>
        <Stats
          values={[
            ["Close p95 (bps)", formatted(q.close_bps)],
            ["VWAP p95 (bps)", formatted(q.vwap_bps)],
            ["Volume p95 (%)", formatted(q.volume_pct)],
            ["Signal match (%)", formatted(q.signal_pct)],
            ["Missing bars (%)", formatted(q.missing_pct, 3)],
            ["Matched signals", q.matched + " / " + q.signals],
            ["Observed bars", q.observed + " / " + q.expected],
          ]}
        />
        <div className="space-y-1 border-t pt-3 text-xs text-muted-foreground">
          {!!q.dates?.length && (
            <p>
              Frozen sessions · {q.dates[0]} – {q.dates.at(-1)}
            </p>
          )}
          {q.reviewed_at && <p>Last review · {timestamp(q.reviewed_at)}</p>}
          <span>Mapping digest</span>
          <p className="select-all font-mono wrap-anywhere text-foreground">
            {feed.mapping || "Unavailable"}
          </p>
        </div>
      </Card>
      {q.total_symbol_days != null && q.days.length < q.total_symbol_days && (
        <p className="text-xs text-muted-foreground">
          Showing the latest {q.days.length} of {q.total_symbol_days}{" "}
          symbol-days. Download the JSON report for all comparisons.
        </p>
      )}
      {!!q.days.length && (
        <Records
          title="Session comparisons"
          rows={q.days}
          empty="No comparable sessions."
          fields={[
            { key: "date", label: "Session" },
            { key: "symbol", label: "Ticker" },
            { key: "expected", label: "Expected bars", numeric: true },
            { key: "observed", label: "Observed bars", numeric: true },
            { key: "signals", label: "Signals", numeric: true },
            { key: "matched", label: "Matched", numeric: true },
            {
              key: "close_bps",
              label: "Close bps",
              numeric: true,
              render: (r) => formatted(r.close_bps),
            },
            {
              key: "vwap_bps",
              label: "VWAP bps",
              numeric: true,
              render: (r) => formatted(r.vwap_bps),
            },
            {
              key: "volume_pct",
              label: "Volume %",
              numeric: true,
              render: (r) => formatted(r.volume_pct),
            },
          ]}
        />
      )}
    </>
  );
}

function AddSymbol({
  state,
  disabled,
  edit,
}: {
  state: State;
  disabled: boolean;
  edit: (symbol: string, archive: boolean) => void;
}) {
  const [ticker, setTicker] = useState<Ticker>();
  const existing = state.watchlist.find((row) => row.symbol === ticker?.symbol);
  const duplicate = existing && !existing.archived && !existing.error;
  return (
    <form
      className="grid gap-3 border-b p-4 text-sm"
      onSubmit={(event) => {
        event.preventDefault();
        if (ticker && !disabled && !duplicate) edit(ticker.symbol, false);
      }}
    >
      <TickerSearch value={ticker} onChange={setTicker} />
      <Button size="sm" disabled={disabled || !ticker || duplicate}>
        {duplicate
          ? "Already on watchlist"
          : existing?.archived
            ? "Restore symbol"
            : existing?.error
              ? "Retry lookup"
              : "Add to watchlist"}
      </Button>
      <p className="text-xs text-muted-foreground">
        US stocks and ETFs. IBKR verifies each ticker before streaming.
      </p>
    </form>
  );
}

export default function Scanner({
  state,
  stale,
  controls,
}: {
  state: State;
  stale: boolean;
  controls: Controls;
}) {
  const { feed, scanner, watchlist } = state;
  const [symbol, setSymbol] = useState("");
  const [archived, setArchived] = useState(false);
  const [adding, setAdding] = useState(false);
  const [filters, setFilters] = useState(emptyFilters);
  const filtering = Boolean(
    filters.search.trim() || filters.cap || filters.industry,
  );
  const locked = state.run.running || state.run.intents.length > 0;
  const disabled = controls.disabled || locked;
  const industries = new Set(["Unknown"]);
  if (filters.industry) industries.add(filters.industry);
  for (const row of watchlist) {
    if (row.industry) industries.add(row.industry);
  }
  const items = filterWatchlist(watchlist, archived, filters);
  const activeCount = watchlist.filter((row) => !row.archived).length;
  const selected = items.find((row) => row.symbol === symbol) ?? items[0];
  function edit(ticker: string, archive: boolean) {
    void controls.run("watchlist", { symbol: ticker, archive });
    if (!archive) {
      setFilters(emptyFilters);
      setSymbol(ticker);
      setArchived(false);
      setAdding(false);
    }
  }
  const quotes = feed.symbols.map((q) => {
    const age = q.at ? (Date.now() - Date.parse(q.at)) / 1000 : null;
    return {
      ...q,
      age_seconds: age,
      fresh: q.fresh && !stale && age != null && age >= 0 && age <= 2,
    };
  });
  const current = !archived
    ? quotes.find((q) => q.symbol === selected?.symbol)
    : undefined;
  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-2 text-sm">
          <Radio className="size-4" />
          IBKR{" "}
          <Status
            status={
              stale && feed.status === "streaming" ? "stale" : feed.status
            }
          />
        </div>
        <span className="text-sm text-muted-foreground">{feed.message}</span>
      </div>
      <div className="grid min-w-0 items-start gap-5 xl:grid-cols-[20rem_minmax(0,1fr)]">
        <Card className="min-w-0 gap-0 py-0 shadow-none">
          <div className="flex items-center justify-between px-4 py-3">
            <h2>Watchlist</h2>
            <Button
              variant={adding ? "ghost" : "outline"}
              size="sm"
              disabled={locked}
              aria-expanded={adding}
              onClick={() => setAdding(!adding)}
            >
              {adding ? (
                <>
                  <X /> Close
                </>
              ) : (
                <>
                  <Plus /> Add symbol
                </>
              )}
            </Button>
          </div>
          {locked && (
            <p className="px-4 pb-3 text-xs text-muted-foreground">
              Edits are locked during a paper run or while strategy exposure
              remains.
            </p>
          )}
          {adding && (
            <AddSymbol state={state} disabled={disabled} edit={edit} />
          )}
          <div
            className="flex gap-1 border-b px-3 pb-2 pt-1"
            role="group"
            aria-label="Watchlist view"
          >
            {[false, true].map((isArchive) => (
              <Button
                key={String(isArchive)}
                variant={isArchive === archived ? "secondary" : "ghost"}
                size="sm"
                aria-pressed={archived === isArchive}
                onClick={() => setArchived(isArchive)}
              >
                {isArchive ? "Archived" : "Active"}{" "}
                <span className="text-xs text-muted-foreground">
                  {isArchive ? watchlist.length - activeCount : activeCount}
                </span>
              </Button>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-2 border-b p-3 text-xs">
            <div className="relative col-span-2">
              <Search className="absolute left-3 top-2.5 size-4 text-muted-foreground" />
              <Input
                type="search"
                className="pl-9"
                placeholder="Search watchlist"
                aria-label="Search watchlist"
                value={filters.search}
                onChange={(event) =>
                  setFilters({ ...filters, search: event.target.value })
                }
              />
            </div>
            <select
              aria-label="Market cap"
              className="h-9 min-w-0 rounded-md border border-input bg-background px-2 dark:bg-input/30"
              value={filters.cap}
              onChange={(event) =>
                setFilters({ ...filters, cap: event.target.value })
              }
            >
              <option value="">Market cap</option>
              {capBands.map(({ label }) => (
                <option key={label}>{label}</option>
              ))}
              <option>Unknown</option>
            </select>
            <select
              aria-label="Industry"
              className="h-9 min-w-0 truncate rounded-md border border-input bg-background px-2 dark:bg-input/30"
              value={filters.industry}
              onChange={(event) =>
                setFilters({ ...filters, industry: event.target.value })
              }
            >
              <option value="">All industries</option>
              {[...industries].sort().map((industry) => (
                <option key={industry}>{industry}</option>
              ))}
            </select>
            {filtering && (
              <div className="col-span-2 flex items-center justify-between pl-1">
                <span role="status" className="text-muted-foreground">
                  {items.length} of{" "}
                  {archived ? watchlist.length - activeCount : activeCount}{" "}
                  symbols
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setFilters(emptyFilters)}
                >
                  <X /> Clear filters
                </Button>
              </div>
            )}
          </div>
          <div className="max-h-64 divide-y overflow-y-auto rounded-b-xl xl:max-h-[28rem]">
            {items.length === 0 && (
              <p className="p-4 text-sm text-muted-foreground">
                {filtering
                  ? "No symbols match these filters."
                  : archived
                    ? "No archived symbols."
                    : "Add a symbol to start watching."}
              </p>
            )}
            {items.map((item) => {
              const q = quotes.find((row) => row.symbol === item.symbol);
              return (
                <button
                  key={item.symbol}
                  aria-pressed={item.symbol === selected.symbol}
                  onClick={() => setSymbol(item.symbol)}
                  className="grid w-full grid-cols-2 gap-y-1 px-4 py-3 text-left hover:bg-muted focus-visible:-outline-offset-2 aria-pressed:bg-info/10"
                >
                  <span className="font-mono font-semibold">{item.symbol}</span>
                  {archived ? (
                    <span className="col-span-2 truncate text-xs text-muted-foreground">
                      {item.name ?? "Saved history"}
                    </span>
                  ) : q ? (
                    <>
                      <span className="text-right font-mono">
                        {formatted(q.last)}
                      </span>
                      <QuoteStatus quote={q} />
                      <span className="text-right text-xs text-muted-foreground">
                        {q.coverage == null
                          ? "—"
                          : formatted(q.coverage * 100, 1) + "% coverage"}
                      </span>
                    </>
                  ) : (
                    <span className="justify-self-end">
                      <Status status={item.error ? "Error" : "Pending"} />
                    </span>
                  )}
                  {item.conid && (
                    <span className="col-span-2 flex justify-between gap-2 text-xs text-muted-foreground">
                      <span className="truncate">
                        {item.industry || item.exchange || "—"}
                      </span>
                      <span className="font-mono">
                        {item.reference_data?.market_cap == null
                          ? "—"
                          : usd.format(item.reference_data.market_cap)}
                      </span>
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </Card>
        {selected?.conid ? (
          <PriceChart
            key={selected.symbol}
            item={selected}
            configured={state.massive_configured}
            quote={current}
            disabled={disabled}
            edit={edit}
          />
        ) : selected ? (
          <Card className="gap-3 p-5 shadow-none">
            <h2>{selected.symbol}</h2>
            <p className="text-sm text-muted-foreground" role="status">
              {selected.error ??
                (state.worker_online && state.broker_status === "connected"
                  ? "Verifying the US contract with IBKR…"
                  : "Waiting for a verified IBKR connection. Connect from Accounts to start streaming.")}
            </p>
            <div className="flex gap-2">
              {selected.error && (
                <Button
                  size="sm"
                  disabled={disabled}
                  onClick={() => edit(selected.symbol, false)}
                >
                  Retry lookup
                </Button>
              )}
              <Button
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => edit(selected.symbol, true)}
              >
                {selected.error ? "Remove" : "Cancel lookup"}
              </Button>
            </div>
          </Card>
        ) : null}
      </div>
      <Records
        title="Opening range scanner"
        identify={(candidate) => candidate.symbol}
        rows={scanner}
        empty="No candidates recorded. Check the feed and opening range coverage."
        fields={[
          { key: "symbol", label: "Ticker" },
          {
            key: "status",
            label: "Status",
            render: (r) => <Status status={r.status} />,
          },
          {
            key: "reason",
            label: "Reason",
            render: (r) => (
              <span className="block min-w-48 whitespace-normal">
                {r.reason}
              </span>
            ),
          },
          { key: "at", label: "Observed", render: (r) => timestamp(r.at) },
          { key: "score", label: "Score", numeric: true },
          { key: "relative_volume", label: "Rel. volume", numeric: true },
          { key: "spread_bps", label: "Spread bps", numeric: true },
          { key: "vwap", label: "VWAP", numeric: true },
          { key: "entry", label: "Entry", numeric: true },
          { key: "stop", label: "Stop", numeric: true },
          { key: "target", label: "Target", numeric: true },
          { key: "quantity", label: "Shares", numeric: true },
          { key: "sector", label: "Sector" },
          { key: "samples", label: "Samples", numeric: true },
        ]}
      />
      <Qualification feed={feed} />
    </>
  );
}
