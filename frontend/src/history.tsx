import { useState } from "react";
import { Download, FileDown } from "lucide-react";
import type {
  Controls,
  HistoryInput,
  Job,
  LibraryEntry,
  State,
  Ticker,
} from "@/api";
import { Card } from "@/ui/card";
import { Button } from "@/ui/button";
import { Input } from "@/ui/input";
import { Progress } from "@/ui/progress";
import { Records } from "@/records";
import { TickerSearch } from "@/ticker-search";
import { Message, timestamp } from "@/shared";
import { cn } from "@/utils";

function dateShift(day: string, offset: number) {
  return new Date(Date.parse(day) + offset * 86400000)
    .toISOString()
    .slice(0, 10);
}
function yearsBefore(day: string, years: number) {
  const date = new Date(day);
  date.setUTCFullYear(date.getUTCFullYear() - years);
  return dateShift(date.toISOString(), 1);
}
// Massive's first published US equity session.
const EARLIEST = "2003-09-10";
function formatBytes(bytes: number) {
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let unit = 0;
  while (bytes >= 1000 && unit < units.length - 1) {
    bytes /= 1000;
    unit++;
  }
  const value = bytes.toLocaleString("en-US", { maximumFractionDigits: 2 });
  return `${value} ${units[unit]}`;
}

function Store({ store }: { store: State["store"] }) {
  return (
    <Card className="gap-4 p-5 shadow-none">
      <h2>Shared storage</h2>
      <p
        className={cn(
          "text-muted-foreground",
          (!store.ready || (store.used_bytes ?? 0) >= 350e9) && "text-warning",
        )}
      >
        {store.warning ?? store.message}
      </p>
      {store.used_bytes != null && (
        <>
          <Progress
            aria-label="Shared capacity used"
            value={Math.min(100, (100 * store.used_bytes) / store.limit_bytes)}
          />
          <dl className="divide-y">
            {(
              [
                ["Used", store.used_bytes],
                ["Total limit", store.limit_bytes],
                ["Routine limit", store.routine_limit_bytes],
                ["Drive free", store.free_bytes],
              ] as const
            ).map(([title, n]) =>
              n == null ? null : (
                <div key={title} className="flex justify-between py-2">
                  <dt className="text-muted-foreground">{title}</dt>
                  <dd className="font-mono">{formatBytes(n)}</dd>
                </div>
              ),
            )}
          </dl>
        </>
      )}
    </Card>
  );
}

function day(iso: string) {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC",
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(new Date(iso));
}
function period(start: string, end: string) {
  return start === end ? day(start) : `${day(start)} – ${day(end)}`;
}
function bars(timespan: HistoryInput["timespan"]) {
  return timespan === "day" ? "Daily" : "1 minute";
}
function MissingDates({ dates, count }: { dates: string[]; count: number }) {
  if (!count) return null;
  return (
    <Message>
      {count.toLocaleString()} trading {count === 1 ? "day has" : "days have"}{" "}
      no bars · {dates.map(day).join(", ")}
      {count > dates.length && " and more"}
    </Message>
  );
}
function Replay({ href }: { href: string }) {
  return (
    <>
      <a
        className="text-info underline underline-offset-4"
        href={href}
        download
      >
        Opening range replay CSV
      </a>
      <p className="text-muted-foreground">
        Compares historical signals with recorded decisions. No quotes, fills or
        trading results.
      </p>
    </>
  );
}

function Library({ entries }: { entries: LibraryEntry[] }) {
  return (
    <Records
      title="Market Data Library"
      rows={entries}
      identify={(entry) =>
        [entry.symbol, entry.timespan, entry.adjusted].join()
      }
      empty="Nothing downloaded yet. Search for a ticker above to start your library."
      fields={[
        {
          key: "symbol",
          label: "Ticker",
          render: (e) => <strong className="font-semibold">{e.symbol}</strong>,
        },
        {
          key: "name",
          label: "Name",
          render: (e) => (
            <span
              className="inline-block max-w-64 truncate align-bottom"
              title={e.name ?? undefined}
            >
              {e.name ?? "—"}
            </span>
          ),
        },
        {
          key: "start",
          label: "Period",
          render: (e) => (
            <>
              {period(e.start, e.end)}
              {e.gaps.length > 0 && (
                <span className="ml-2 text-warning">
                  {e.gaps.length} {e.gaps.length === 1 ? "gap" : "gaps"}
                </span>
              )}
            </>
          ),
        },
        { key: "timespan", label: "Bars", render: (e) => bars(e.timespan) },
        {
          key: "adjusted",
          label: "Prices",
          render: (e) => (e.adjusted ? "Split-adjusted" : "Unadjusted"),
        },
        {
          key: "sessions",
          label: "Trading days",
          numeric: true,
          render: (e) => e.sessions.toLocaleString(),
        },
        {
          key: "rows",
          label: "Rows",
          numeric: true,
          render: (e) => e.rows.toLocaleString(),
        },
      ]}
      action={(e) => (
        <Button size="sm" variant="outline" asChild>
          <a
            href={
              "/api/library/export.csv?" +
              new URLSearchParams({
                symbol: e.symbol,
                timespan: e.timespan,
                adjusted: String(e.adjusted),
              })
            }
            download
          >
            <FileDown />
            CSV
          </a>
        </Button>
      )}
      detail={(e) => (
        <>
          {e.gaps.length > 0 && (
            <Message>
              Not downloaded ·{" "}
              {e.gaps.map(([start, end]) => period(start, end)).join(", ")}
            </Message>
          )}
          <MissingDates dates={e.missing} count={e.missing_count} />
          {e.timespan === "minute" && !e.adjusted && (
            <Replay
              href={
                "/api/library/replay.csv?" +
                new URLSearchParams({ symbol: e.symbol })
              }
            />
          )}
          <p>Updated {timestamp(e.updated)}</p>
          <p>Manifest</p>
          <code className="text-xs">{e.manifest}</code>
        </>
      )}
    />
  );
}

function missingCount(job: Job) {
  return job.result
    ? (job.result.missing_count ?? job.result.missing.length)
    : 0;
}
function Downloading({ jobs }: { jobs: Job[] }) {
  const active = jobs
    .filter((job) => job.status === "running" || job.status === "queued")
    .reverse();
  if (!active.length) return null;
  return (
    <Card className="gap-4 p-5 shadow-none">
      <h2>Downloading</h2>
      <ul className="grid gap-4">
        {active.map((job) => (
          <li key={job.id} className="grid gap-2">
            <div className="flex flex-wrap justify-between gap-x-4">
              <span>
                <strong className="font-semibold">{job.symbol}</strong> ·{" "}
                {bars(job.timespan)} · {period(job.start, job.end)}
              </span>
              <span className="text-muted-foreground">
                {job.status === "queued" || !job.progress
                  ? "Waiting"
                  : `${job.progress.done.toLocaleString()} of ${job.progress.total.toLocaleString()} trading days`}
              </span>
            </div>
            <Progress
              aria-label={`${job.symbol} download progress`}
              value={
                job.progress
                  ? (100 * job.progress.done) / job.progress.total
                  : 0
              }
            />
          </li>
        ))}
      </ul>
    </Card>
  );
}
function Downloads({ jobs }: { jobs: Job[] }) {
  return (
    <>
      {jobs
        .slice(0, 1)
        .filter((job) => job.error)
        .map((job) => (
          <Message key={job.id}>
            {job.symbol} · {period(job.start, job.end)} · {job.error}
          </Message>
        ))}
      <Records
        title="Downloads"
        rows={jobs}
        identify={(job) => job.id}
        empty="No downloads requested."
        fields={[
          {
            key: "created_at",
            label: "Requested",
            render: (j) => timestamp(j.created_at),
          },
          { key: "symbol", label: "Ticker" },
          {
            key: "start",
            label: "Period",
            render: (j) => period(j.start, j.end),
          },
          { key: "timespan", label: "Bars", render: (j) => bars(j.timespan) },
          {
            key: "adjusted",
            label: "Prices",
            render: (j) => (j.adjusted ? "Split-adjusted" : "Unadjusted"),
          },
          {
            key: "status",
            label: "Status",
            render: (j) => (
              <span
                className={cn(
                  "capitalize",
                  {
                    queued: "text-info",
                    running: "text-info",
                    failed: "text-destructive",
                    completed: missingCount(j)
                      ? "text-warning"
                      : "text-success",
                  }[j.status],
                )}
              >
                {missingCount(j) ? "Incomplete" : j.status}
              </span>
            ),
          },
        ]}
        action={(job) =>
          job.status === "completed" && (
            <Button size="sm" variant="outline" asChild>
              <a
                href={"/api/history/" + encodeURIComponent(job.id) + "/export"}
                download
              >
                <FileDown />
                CSV
              </a>
            </Button>
          )
        }
        detail={(job) => (
          <>
            {job.error && <Message>{job.error}</Message>}
            {job.result && (
              <>
                <p>
                  {job.result.rows.toLocaleString()} rows ·{" "}
                  {job.result.downloaded.toLocaleString()} trading days
                  downloaded · {job.result.reused.toLocaleString()} reused
                </p>
                {job.result.available_from && (
                  <p>
                    Starts {day(job.result.available_from)}. Massive returned
                    nothing earlier, because of the listing date or your plan.
                  </p>
                )}
                <MissingDates
                  dates={job.result.missing}
                  count={missingCount(job)}
                />
                {job.timespan === "minute" && !job.adjusted && (
                  <Replay href={`/api/history/${job.id}/replay.csv`} />
                )}
                <p>Manifest</p>
                <code className="text-xs">{job.result.manifest}</code>
              </>
            )}
          </>
        )}
      />
    </>
  );
}

export function History({
  qualification,
  state,
  controls,
}: {
  state: State;
  qualification: boolean;
  controls: Controls;
}) {
  const today = new Intl.DateTimeFormat("sv-SE", {
    timeZone: "America/New_York",
  }).format(new Date());
  const latest = dateShift(today, -1);
  const dates = qualification
    ? state.feed.qualification.dates?.filter((day) => day < today)
    : undefined;
  const [start, setStart] = useState(
    () => dates?.[0] ?? yearsBefore(latest, 1),
  );
  const [end, setEnd] = useState(() => dates?.at(-1) ?? latest);
  const [ticker, setTicker] = useState<Ticker>();
  const ready =
    state.worker_online && state.massive_configured && state.store.ready;
  return (
    <>
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card className="gap-4 p-5 shadow-none sm:p-6">
          <h2>Massive historical bars</h2>
          <p className="max-w-prose text-muted-foreground">
            Search for a US stock or fund and choose any period up to yesterday
            in New York. Days already in your library are reused.
          </p>
          <p className="border-l-2 border-info pl-3 text-[13px] text-muted-foreground">
            For{" "}
            <a href="#scanner" className="text-info hover:underline">
              feed qualification
            </a>
            , choose <strong className="text-foreground">1 minute</strong> and
            clear <strong className="text-foreground">Adjust for splits</strong>
            . Include each watchlist symbol and all completed sessions in the
            frozen review period.
          </p>
          {!state.massive_configured && (
            <Message>
              Add the Massive API key in 1Password and restart the stack.
            </Message>
          )}
          <form
            className="grid grid-cols-1 gap-4 sm:grid-cols-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (!ticker) return;
              const fields = new FormData(event.currentTarget);
              // Require a new rights acknowledgement for every submission.
              event.currentTarget.querySelector<HTMLInputElement>(
                '[name="rights"]',
              )!.checked = false;
              void controls.run("history", {
                rights_confirmed: true,
                symbol: ticker.symbol,
                start,
                end,
                timespan:
                  fields.get("timespan") === "minute" ? "minute" : "day",
                adjusted: fields.has("adjusted"),
              });
            }}
          >
            <TickerSearch value={ticker} onChange={setTicker} />
            <label className="grid gap-2 font-medium">
              Interval
              <select
                className="h-10 rounded-md border border-input bg-background px-3 dark:bg-input/30"
                name="timespan"
                defaultValue={qualification ? "minute" : "day"}
              >
                <option value="day">1 day</option>
                <option value="minute">1 minute</option>
              </select>
            </label>
            <label className="grid min-w-0 gap-2 font-medium">
              Start date
              <Input
                required
                type="date"
                className="h-10"
                min={EARLIEST}
                max={end || latest}
                value={start}
                onChange={(event) => setStart(event.target.value)}
              />
            </label>
            <label className="grid min-w-0 gap-2 font-medium">
              End date
              <Input
                required
                type="date"
                className="h-10"
                min={start || EARLIEST}
                max={latest}
                value={end}
                onChange={(event) => setEnd(event.target.value)}
              />
            </label>
            {!qualification && (
              <div
                className="flex flex-wrap gap-2 sm:col-span-2"
                role="group"
                aria-label="Set period to the last"
              >
                {[1, 3, 5, 10].map((years) => (
                  <Button
                    key={years}
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setStart(yearsBefore(latest, years));
                      setEnd(latest);
                    }}
                  >
                    {years} {years === 1 ? "year" : "years"}
                  </Button>
                ))}
              </div>
            )}
            <label className="flex items-center gap-2 sm:col-span-2">
              <input
                name="rights"
                type="checkbox"
                className="size-4 shrink-0 accent-info"
                required
              />
              My subscription permits local storage of these bars.
            </label>
            <div className="flex flex-wrap items-center justify-between gap-3 sm:col-span-2">
              <label className="flex min-h-10 items-center gap-2">
                <input
                  name="adjusted"
                  type="checkbox"
                  className="size-4 accent-info"
                  defaultChecked={!qualification}
                />
                Adjust for splits
              </label>
              <Button
                disabled={!ready || controls.disabled || !ticker}
                className="h-10"
              >
                <Download />
                Download bars
              </Button>
            </div>
          </form>
        </Card>
        <Store store={state.store} />
      </div>
      <Downloading jobs={state.jobs} />
      <Library entries={state.library} />
      <Downloads jobs={state.jobs} />
    </>
  );
}
