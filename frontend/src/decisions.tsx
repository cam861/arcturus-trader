import { lazy, Suspense, useState } from "react";
import { ArrowLeft, ArrowUpRight, ListOrdered, Network } from "lucide-react";
import { Button } from "@/ui/button";
import { Input } from "@/ui/input";
import { Card } from "@/ui/card";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetDescription,
} from "@/ui/sheet";
import { Records } from "@/records";
import { Loading, Stats, Status, timestamp } from "@/shared";
import {
  type Evidence,
  type Decision,
  type Detail,
  type DecisionStep,
  formatted,
  nyDate,
  useRead,
} from "@/trading";

const Graph = lazy(() => import("@/graph"));
const decisionUrl = (id: string) => "#decisions/" + encodeURIComponent(id);

function EvidenceList({ record }: { record: Evidence }) {
  const items = Object.entries(record ?? {}).filter(
    ([key]) =>
      !/(chain.?of.?thought|reasoning|prompt_text|hidden|raw_response)/i.test(
        key,
      ),
  );
  if (!items.length)
    return (
      <p className="text-muted-foreground">
        No evidence recorded for this step.
      </p>
    );
  return (
    <dl className="divide-y">
      {items.map(([key, value]) => (
        <div key={key} className="grid min-w-0 gap-1 py-3">
          <dt className="text-xs text-muted-foreground capitalize">
            {key.replaceAll("_", " ")}
          </dt>
          <dd className="min-w-0 font-mono text-xs leading-5 whitespace-pre-wrap wrap-anywhere">
            {value == null
              ? "—"
              : typeof value === "object"
                ? JSON.stringify(value, null, 2)
                : String(value)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Timeline({
  steps,
  onSelect,
}: {
  steps: DecisionStep[];
  onSelect: (step: DecisionStep) => void;
}) {
  return (
    <ol className="relative ml-1 border-l">
      {steps.map((step) => (
        <li key={step.id} className="relative pl-5">
          <span className="absolute top-5 -left-[5px] size-2.5 rounded-full border-2 border-card bg-muted-foreground" />
          <button
            className="grid w-full gap-1.5 rounded-lg p-3 text-left hover:bg-muted"
            onClick={() => onSelect(step)}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium">{step.label}</span>
              <Status status={step.status} />
            </div>
            <p className="text-sm wrap-anywhere text-muted-foreground">
              {step.reason}
            </p>
          </button>
        </li>
      ))}
    </ol>
  );
}

function Explorer({ id }: { id: string }) {
  const resource = useRead<Detail>("/api/decisions/" + id);
  const { data } = resource;
  const [view, setView] = useState<"timeline" | "graph">(() =>
    window.matchMedia("(max-width: 767px)").matches ? "timeline" : "graph",
  );
  const [selected, inspect] = useState<DecisionStep>();
  return (
    <>
      <a
        className="inline-flex w-fit items-center gap-1 text-info hover:underline"
        href="#decisions"
      >
        <ArrowLeft className="size-4" />
        Decision list
      </a>
      {!data ? (
        <Loading {...resource} />
      ) : (
        <>
          <Card className="min-w-0 gap-4 p-5 shadow-none">
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="font-mono text-lg">{data.symbol}</h2>
              <Status status={data.verdict} />
              <time className="text-xs text-muted-foreground sm:ml-auto">
                {timestamp(data.at)}
              </time>
            </div>
            <p className="wrap-anywhere">{data.reason}</p>
            <p className="text-muted-foreground">
              Portfolio selections are simulated. Verify paper execution in{" "}
              <a href="#portfolio" className="text-info hover:underline">
                Orders &amp; positions
              </a>
              .
            </p>
            <Stats
              values={[
                ["Portfolio", data.portfolio],
                ["Strategy", data.strategy],
                ["Model", data.model],
                ["Latency (ms)", data.latency_ms],
                ["Cost (USD)", formatted(data.cost_usd, 6)],
              ]}
            />
            <dl className="grid gap-1 border-t pt-3 text-xs sm:grid-cols-2">
              <div>
                <dt className="text-muted-foreground">Decision ID</dt>
                <dd className="select-all font-mono wrap-anywhere">
                  {data.id}
                </dd>
              </div>
              <div>
                <dt className="text-muted-foreground">Trace ID</dt>
                <dd className="select-all font-mono wrap-anywhere">
                  {data.trace_id ?? "Unavailable"}
                </dd>
              </div>
            </dl>
          </Card>
          <Card className="min-w-0 gap-4 p-5 shadow-none">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2>Decision path</h2>
              <div
                className="flex gap-1"
                role="group"
                aria-label="Decision path view"
              >
                <Button
                  size="sm"
                  variant={view === "timeline" ? "secondary" : "ghost"}
                  aria-pressed={view === "timeline"}
                  onClick={() => setView("timeline")}
                >
                  <ListOrdered />
                  Timeline
                </Button>
                <Button
                  size="sm"
                  variant={view === "graph" ? "secondary" : "ghost"}
                  aria-pressed={view === "graph"}
                  onClick={() => setView("graph")}
                >
                  <Network />
                  Graph
                </Button>
              </div>
            </div>
            {!data.nodes.length ? (
              <p>No decision steps recorded.</p>
            ) : (
              <>
                <p className="text-sm text-muted-foreground">
                  Select a step to inspect its recorded inputs.
                </p>
                {view === "timeline" ? (
                  <Timeline steps={data.nodes} onSelect={inspect} />
                ) : (
                  <Suspense fallback={<p>Loading graph…</p>}>
                    <Graph steps={data.nodes} onSelect={inspect} />
                  </Suspense>
                )}
              </>
            )}
          </Card>
          <details className="rounded-xl border bg-card p-5">
            <summary className="cursor-pointer text-base font-semibold">
              Original evidence
            </summary>
            <EvidenceList record={data.evidence} />
          </details>
          <Sheet
            open={!!selected}
            onOpenChange={(open) => {
              if (!open) inspect(undefined);
            }}
          >
            <SheetContent className="overflow-y-auto p-6">
              <SheetHeader className="p-0 pr-4">
                <SheetTitle>{selected?.label}</SheetTitle>
                <SheetDescription>
                  {timestamp(data.at)} · {data.symbol}
                </SheetDescription>
              </SheetHeader>
              {selected && (
                <>
                  <Status status={selected.status} />
                  <p className="wrap-anywhere">{selected.reason}</p>
                  <EvidenceList record={selected.evidence} />
                </>
              )}
            </SheetContent>
          </Sheet>
        </>
      )}
    </>
  );
}

export function DecisionRows({ rows }: { rows: Decision[] }) {
  return (
    <Records
      title="Recent decisions"
      rows={rows}
      empty="No decisions recorded yet."
      identify={(d) => d.id}
      action={(d) => (
        <Button asChild size="sm" variant="outline">
          <a href={decisionUrl(d.id)}>
            Inspect
            <ArrowUpRight />
          </a>
        </Button>
      )}
      fields={[
        {
          key: "symbol",
          label: "Ticker",
          render: (d) => (
            <a
              className="font-mono font-medium text-info hover:underline"
              href={decisionUrl(d.id)}
            >
              {d.symbol}
            </a>
          ),
        },
        {
          key: "verdict",
          label: "Verdict",
          render: (d) => <Status status={d.verdict} />,
        },
        { key: "portfolio", label: "Portfolio" },
        { key: "at", label: "Time", render: (d) => timestamp(d.at) },
        {
          key: "reason",
          label: "Reason",
          render: (d) => (
            <span className="block min-w-56 whitespace-normal wrap-anywhere">
              {d.reason}
            </span>
          ),
        },
        { key: "latency_ms", label: "Latency (ms)", numeric: true },
        {
          key: "cost_usd",
          label: "Cost (USD)",
          numeric: true,
          render: (d) => formatted(d.cost_usd, 6),
        },
      ]}
    />
  );
}
export function Decisions({ rows, id }: { rows: Decision[]; id?: string }) {
  const [date, setDate] = useState("");
  const [portfolio, setPortfolio] = useState("");
  const [verdict, setVerdict] = useState("");
  if (id) return <Explorer id={id} key={id} />;
  const filtered = rows.filter(
    (d) =>
      (!date || nyDate(new Date(d.at)) === date) &&
      (!portfolio || d.portfolio === portfolio) &&
      (!verdict || d.verdict === verdict),
  );
  return (
    <>
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1.5 text-xs font-medium">
          Session in New York
          <Input
            type="date"
            value={date}
            onChange={(e) => setDate(e.target.value)}
          />
        </label>
        <label className="grid gap-1.5 text-xs font-medium">
          Portfolio
          <select
            className="h-9 rounded-md border border-input bg-card px-2 text-sm"
            value={portfolio}
            onChange={(e) => setPortfolio(e.target.value)}
          >
            <option value="">All portfolios</option>
            {Array.from(new Set(rows.map((d) => d.portfolio)))
              .sort()
              .map((value) => (
                <option key={value}>{value}</option>
              ))}
          </select>
        </label>
        <label className="grid gap-1.5 text-xs font-medium">
          Verdict
          <select
            className="h-9 rounded-md border border-input bg-card px-2 text-sm"
            value={verdict}
            onChange={(e) => setVerdict(e.target.value)}
          >
            <option value="">All verdicts</option>
            {Array.from(new Set(rows.map((d) => d.verdict)))
              .sort()
              .map((value) => (
                <option key={value}>{value}</option>
              ))}
          </select>
        </label>
        <Button
          variant="outline"
          onClick={() => {
            setDate("");
            setPortfolio("");
            setVerdict("");
          }}
        >
          Reset
        </Button>
      </div>
      {rows.length && !filtered.length ? (
        <p>No recent decisions match these filters.</p>
      ) : (
        <DecisionRows rows={filtered} />
      )}
    </>
  );
}
