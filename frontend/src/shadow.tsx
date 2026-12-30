import { useState } from "react";
import { Records } from "@/records";
import { Stats, Status, timestamp } from "@/shared";
import { Button } from "@/ui/button";
import { Card } from "@/ui/card";
import { cn } from "@/utils";
import { formatted, type Report, type Value } from "@/trading";
import {
  summarizeShadow,
  type ShadowCheck,
  type ShadowTrade,
} from "@/shadow-stats";

function Money({ value }: { value: Value | number }) {
  const n = value == null ? null : Number(value);
  return (
    <span
      className={cn(
        "font-mono tabular-nums",
        n != null && n > 0 && "text-success",
        n != null && n < 0 && "text-destructive",
      )}
    >
      {n != null && n > 0 ? "+" : ""}
      {formatted(value)}
    </span>
  );
}

function measure(check: ShadowCheck, limit = false) {
  const v = limit ? check.limit : check.value;
  if (v == null) return "Missing";
  const suffix = check.unit === "bps" ? " bps" : check.unit;
  return (
    (limit ? check.required + " " : "") +
    formatted(v, limit || !suffix ? 0 : 4) +
    suffix
  );
}

function Detail({ row: r }: { row: ShadowTrade }) {
  return (
    <div className="grid gap-5 text-sm">
      <div>
        <h3 className="font-medium">
          {r.symbol} · {r.sector}
        </h3>
        <p className="text-muted-foreground">
          Signal {timestamp(r.bar_end)}
          <br />
          Decision {timestamp(r.at)}
        </p>
      </div>
      <div>
        <h3 className="mb-2 font-medium">Failed Book B checks</h3>
        <table className="w-full text-left text-xs">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-2">Filter</th>
              <th className="text-right">Observed</th>
              <th className="text-right">Required</th>
            </tr>
          </thead>
          <tbody>
            {r.checks.map((c) => (
              <tr className="border-t" key={c.key}>
                <td className="py-2">{c.label}</td>
                <td className="text-right font-mono">{measure(c)}</td>
                <td className="text-right font-mono">{measure(c, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div>
        <Status status={r.status} />
        {r.reason && <p className="mt-1 wrap-anywhere">{r.reason}</p>}
      </div>
      <Stats
        values={[
          ["Shadow equity AUD", formatted(r.equity_aud)],
          ["Signal ask USD", formatted(r.signal_ask)],
          ["Planned shares", r.planned_quantity],
          ["Planned risk AUD", formatted(r.planned_risk_aud)],
          ["Filled shares", r.quantity],
          ["Risk at fill AUD", formatted(r.risk_aud)],
          ["Stop USD", formatted(r.stop)],
          ["Target USD", formatted(r.target)],
        ]}
      />
      {r.floor_override && (
        <p>Minimum share exceeded the per-trade risk target.</p>
      )}
      {r.entry_at && (
        <div className="grid gap-2">
          <h3 className="font-medium">Simulated execution</h3>
          <p>
            Buy {r.quantity} at US${formatted(r.entry)}
            <br />
            {timestamp(r.entry_at)} · USD/AUD {formatted(r.entry_fx, 6)}
          </p>
          {r.exit_at ? (
            <p>
              Sell at US${formatted(r.exit)}
              <br />
              {timestamp(r.exit_at)} · USD/AUD {formatted(r.exit_fx, 6)}
            </p>
          ) : (
            <p>
              Last bid US${formatted(r.mark)}
              <br />
              {timestamp(r.marked_at)} · USD/AUD {formatted(r.mark_fx, 6)}
            </p>
          )}
          {r.exit_at ? (
            <Stats
              values={[
                ["Gross AUD", formatted(r.gross_aud)],
                ["Fees AUD", formatted(r.fees_aud)],
                ["Net AUD", <Money value={r.net_aud} />],
              ]}
            />
          ) : (
            <p>
              Last marked P&amp;L before fees · AUD <Money value={r.open_aud} />
            </p>
          )}
        </div>
      )}
      <Button asChild variant="outline">
        <a href={"#decisions/" + encodeURIComponent(r.id)}>
          Inspect Book B decision
        </a>
      </Button>
    </div>
  );
}

export function Shadow({ report }: { report: Report }) {
  const [filter, setFilter] = useState<string | null>(null);
  const all = report.shadow;
  const summary = summarizeShadow(all);
  const selected = summary.rules.find((r) => r.key === filter);
  const rows = selected
    ? all.filter((r) => r.checks.some((c) => c.key === selected.key))
    : all;
  return (
    <>
      <Card className="gap-4 p-5 shadow-none">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2>Shadow portfolio</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Book B filter rejections · Separate A$5,000 starting balance · No
              orders or AI calls
            </p>
          </div>
          <div className="text-right">
            <p className="text-xs text-muted-foreground">Realised net · AUD</p>
            <div className="text-2xl font-semibold">
              <Money value={summary.net} />
            </div>
          </div>
        </div>
        <Stats
          values={[
            ["Signals", all.length],
            ["Closed", summary.closed],
            ["Wins / losses", summary.wins + " / " + summary.losses],
            ["Open / waiting", summary.open + " / " + summary.waiting],
            ["Expired / blocked", summary.expired + " / " + summary.blocked],
            ["Fees AUD", formatted(summary.fees)],
          ]}
        />
        {summary.unresolved > 0 && (
          <p role="alert" className="text-sm text-warning">
            {summary.unresolved} missing trade or exit records. Verify the feed
            before interpreting results.
          </p>
        )}
        <p className="text-xs text-muted-foreground">
          The shadow book shares capital across rejected signals and uses Book
          B’s sizing, quote checks and exits. Only closed trades count towards
          realised results. AI declines appear in the AI journal.
        </p>
      </Card>
      {all.length > 0 && (
        <Card className="gap-2 overflow-hidden py-4 shadow-none">
          <div className="flex items-center justify-between gap-2 px-5">
            <h2>Results by failed filter</h2>
            <Button
              size="sm"
              variant="ghost"
              disabled={!selected}
              onClick={() => setFilter(null)}
            >
              Show all
            </Button>
          </div>
          <p className="px-5 text-xs text-muted-foreground">
            Select a filter to see its signals below. A signal can fail several
            checks, so filter totals overlap. “Only filter” counts signals with
            one failed check.
          </p>
          <div className="overflow-x-auto">
            <table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
              <thead className="text-xs text-muted-foreground">
                <tr>
                  {[
                    "Filter",
                    "Signals",
                    "Only filter",
                    "Closed",
                    "Wins",
                    "Net AUD",
                  ].map((h, i) => (
                    <th
                      key={h}
                      className={cn("px-5 py-2 font-medium", !i && "text-left")}
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {summary.rules.map((item) => (
                  <tr
                    key={item.key}
                    className={cn(
                      "border-t",
                      selected?.key === item.key && "bg-muted",
                    )}
                  >
                    <th scope="row" className="px-5 text-left font-medium">
                      <button
                        type="button"
                        aria-pressed={selected?.key === item.key}
                        className="cursor-pointer py-2 underline decoration-muted-foreground/50 underline-offset-4 hover:decoration-foreground"
                        onClick={() =>
                          setFilter(
                            selected?.key === item.key ? null : item.key,
                          )
                        }
                      >
                        {item.label}
                      </button>
                    </th>
                    {[item.count, item.sole, item.closed, item.wins].map(
                      (v, i) => (
                        <td key={i} className="px-5 py-2">
                          {v}
                        </td>
                      ),
                    )}
                    <td className="px-5 py-2">
                      <Money value={item.net} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      <Records
        key={selected?.key ?? "all"}
        title={
          selected ? "Rejected signals · " + selected.label : "Rejected signals"
        }
        rows={rows}
        identify={(r) => r.id}
        empty="No shadow signals in this period. Tracking starts with the first Book B filter rejection after deployment."
        fields={[
          {
            key: "bar_end",
            label: "New York",
            render: (r) => timestamp(r.bar_end),
          },
          { key: "symbol", label: "Symbol" },
          {
            key: "filters",
            label: "Failed filters",
            render: (r) => (
              <div className="flex max-w-80 min-w-44 flex-wrap gap-1">
                {r.checks.map((c) => (
                  <span
                    key={c.key}
                    className="rounded bg-muted px-2 py-1 text-xs"
                  >
                    {c.label} · {measure(c)}
                  </span>
                ))}
              </div>
            ),
          },
          {
            key: "status",
            label: "Outcome",
            render: (r) => (
              <div>
                <Status status={r.status} />
                {r.reason && (
                  <div className="max-w-52 whitespace-normal text-xs text-muted-foreground">
                    {r.reason}
                  </div>
                )}
              </div>
            ),
          },
          {
            key: "quantity",
            label: "Shares",
            numeric: true,
            render: (r) =>
              r.quantity ??
              (r.planned_quantity ? r.planned_quantity + " planned" : "—"),
          },
          {
            key: "entry",
            label: "Entry USD",
            numeric: true,
            render: (r) => formatted(r.entry),
          },
          {
            key: "exit",
            label: "Exit USD",
            numeric: true,
            render: (r) => formatted(r.exit),
          },
          {
            key: "net_aud",
            label: "Net AUD",
            numeric: true,
            render: (r) => <Money value={r.net_aud} />,
          },
        ]}
        detail={(r) => <Detail row={r} />}
      />
      <p className="text-xs text-muted-foreground">
        Open a row’s details for the thresholds, sizing, stop, target, fills and
        fees. A dash means no realised result. CSV includes the full date range.
      </p>
    </>
  );
}
