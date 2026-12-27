import { useState } from "react";
import { Download, FileDown } from "lucide-react";
import type { Controls, Job, State } from "@/api";
import { Card } from "@/ui/card";
import { Button } from "@/ui/button";
import { Input } from "@/ui/input";
import { Progress } from "@/ui/progress";
import { Records } from "@/records";
import { Message, timestamp } from "@/shared";
import { cn } from "@/utils";

function dateShift(day: string, offset: number) {
  return new Date(Date.parse(day) + offset * 86400000)
    .toISOString()
    .slice(0, 10);
}
function gb(bytes: number | null) {
  return bytes == null
    ? "—"
    : (bytes / 1e9).toLocaleString("en-US", { maximumFractionDigits: 2 }) +
        " GB";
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
            ).map(([title, n]) => (
              <div key={title} className="flex justify-between py-2">
                <dt className="text-muted-foreground">{title}</dt>
                <dd className="font-mono">{gb(n)}</dd>
              </div>
            ))}
          </dl>
        </>
      )}
    </Card>
  );
}

function Requests({ jobs }: { jobs: Job[] }) {
  return (
    <>
      {jobs
        .slice(0, 1)
        .filter((job) => job.error || job.result?.missing.length)
        .map((job) => (
          <Message key={job.id}>
            {job.symbol} · {job.start} – {job.end} ·{" "}
            {job.error ?? "Missing sessions. View the request for dates."}
          </Message>
        ))}
      <Records
        title="Recent requests"
        rows={jobs}
        identify={(job) => job.id}
        empty="No historical downloads requested."
        fields={[
          { key: "symbol", label: "Ticker" },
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
                    completed: j.result?.missing.length
                      ? "text-warning"
                      : "text-success",
                  }[j.status],
                )}
              >
                {j.result?.missing.length ? "Incomplete" : j.status}
              </span>
            ),
          },
          {
            key: "timespan",
            label: "Bars",
            render: (j) => (j.timespan === "day" ? "Daily" : "Minute"),
          },
          { key: "start", label: "Start" },
          { key: "end", label: "End" },
          {
            key: "adjusted",
            label: "Adjusted",
            render: (j) => (j.adjusted ? "Yes" : "No"),
          },
          {
            key: "result",
            label: "Rows",
            render: (j) => j.result?.rows.toLocaleString() ?? "—",
          },
          {
            key: "created_at",
            label: "Requested",
            render: (j) => timestamp(j.created_at),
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
                <h2>Session coverage</h2>
                <p>
                  {job.result.downloaded} downloaded · {job.result.reused}{" "}
                  reused
                </p>
                {job.result.missing.length > 0 && (
                  <Message>
                    Missing dates · {job.result.missing.join(", ")}
                  </Message>
                )}
                {job.timespan === "minute" && !job.adjusted && (
                  <>
                    <a
                      className="text-info underline underline-offset-4"
                      href={`/api/history/${job.id}/replay.csv`}
                      download
                    >
                      Opening range replay CSV
                    </a>
                    <p className="text-muted-foreground">
                      Compares historical signals with recorded decisions. No
                      quotes, fills or trading results.
                    </p>
                  </>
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
  const [start, setStart] = useState(() => dates?.[0] ?? dateShift(today, -30));
  const ready =
    state.worker_online && state.massive_configured && state.store.ready;
  return (
    <>
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card className="gap-4 p-5 shadow-none sm:p-6">
          <h2>Massive historical bars</h2>
          <p className="max-w-prose text-muted-foreground">
            Choose up to 366 calendar days before today in New York. Existing
            sessions are reused.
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
              const fields = new FormData(event.currentTarget);
              // Require a new rights acknowledgement for every submission.
              event.currentTarget.querySelector<HTMLInputElement>(
                '[name="rights"]',
              )!.checked = false;
              void controls.run("history", {
                rights_confirmed: true,
                symbol: String(fields.get("symbol")).toUpperCase().trim(),
                start,
                end: String(fields.get("end")),
                timespan:
                  fields.get("timespan") === "minute" ? "minute" : "day",
                adjusted: fields.has("adjusted"),
              });
            }}
          >
            <label className="grid gap-2 font-medium">
              US equity ticker
              <Input
                name="symbol"
                required
                autoCapitalize="characters"
                autoComplete="off"
                maxLength={16}
                className="h-10 uppercase"
              />
            </label>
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
                max={latest}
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
                name="end"
                defaultValue={dates?.at(-1) ?? latest}
                min={start}
                max={
                  start && dateShift(start, 365) < latest
                    ? dateShift(start, 365)
                    : latest
                }
              />
            </label>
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
              <Button disabled={!ready || controls.disabled} className="h-10">
                <Download />
                Download bars
              </Button>
            </div>
          </form>
        </Card>
        <Store store={state.store} />
      </div>
      <Requests jobs={state.jobs} />
    </>
  );
}
