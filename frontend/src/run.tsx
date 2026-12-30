import { useState } from "react";
import { Play, ShieldAlert, ShieldCheck } from "lucide-react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/ui/alert-dialog";
import { Card } from "@/ui/card";
import { Button } from "@/ui/button";
import { Input } from "@/ui/input";
import type { Controls, State } from "@/api";
import { Records } from "@/records";
import { Stats, Status, Message } from "@/shared";
import { formatted } from "@/trading";
import { cn } from "@/utils";

type Props = { state: State; controls: Controls };
export function engine(state: State) {
  const run = state.run;
  if (state.profile === "live") return "Read only · Live";
  if (!run) return "State unavailable";
  if (run.flattening) return "Flatten requested";
  if (run.running)
    return run.blockers.length ? "Running · Blocked" : "Running · Paper";
  if (run.intents.length) return "Stopped · Managing";
  if (run.forward) return "Simulation · B + C";
  return run.enabled ? "Paper · Off" : "Read only · Off";
}

function Flatten({ state, controls }: Props) {
  const [typed, setTyped] = useState("");
  const { confirmation, flattening } = state.run;
  return (
    <AlertDialog onOpenChange={() => setTyped("")}>
      <AlertDialogTrigger asChild>
        <Button
          variant="outline"
          className="text-destructive"
          disabled={!confirmation || flattening || controls.disabled}
        >
          Flatten and stop
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent className="max-h-[90svh] overflow-y-auto">
        <AlertDialogHeader>
          <AlertDialogTitle>
            Flatten paper account {state.account}?
          </AlertDialogTitle>
          <AlertDialogDescription>
            Stop new entries and request exits for strategy holdings. Existing
            fills cannot be undone. Check IBKR until the result is confirmed.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="divide-y font-mono text-sm">
          {state.run.intents.map((i) => (
            <li className="flex justify-between gap-2 py-2" key={i.id}>
              <strong>{i.symbol}</strong>
              <span>
                {i.held} held · {i.quantity} requested
              </span>
            </li>
          ))}
        </ul>
        <label className="grid gap-2">
          Enter the exact confirmation below
          <code className="select-all wrap-anywhere rounded bg-muted p-3 text-xs">
            {confirmation}
          </code>
          <Input
            autoComplete="off"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        </label>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            disabled={
              controls.disabled ||
              !confirmation ||
              typed !== confirmation ||
              flattening
            }
            onClick={() =>
              void controls.run("flatten", { confirmation: typed })
            }
          >
            Confirm flatten
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
export function Exposure({ state }: { state: State }) {
  const intents = state.run.intents;
  if (!intents.length) return null;
  return (
    <>
      {intents.some((i) => i.held > i.protected) && (
        <Message>
          Protective coverage gap. Inspect strategy orders and positions in IBKR
          immediately.
        </Message>
      )}
      {intents
        .filter((i) => i.problem)
        .map((i) => (
          <Message key={i.id}>
            {i.symbol} · {i.problem}
          </Message>
        ))}
      <Records
        title="Unresolved strategy orders"
        rows={intents}
        empty="No unresolved orders."
        identify={(i) => i.id}
        fields={[
          { key: "symbol", label: "Ticker" },
          {
            key: "status",
            label: "Status",
            render: (i) => <Status status={i.status} />,
          },
          { key: "quantity", label: "Requested", numeric: true },
          {
            key: "held",
            label: "Held",
            numeric: true,
            render: (i) => (i.problem ? "Unverified" : i.held),
          },
          {
            key: "protected",
            label: "Protected",
            numeric: true,
            render: (i) => (
              <span
                className={cn(
                  (i.problem || i.protected < i.held) && "text-destructive",
                )}
              >
                {i.problem ? "Unverified" : i.protected}
              </span>
            ),
          },
          { key: "entry", label: "Entry", numeric: true },
          { key: "stop", label: "Stop", numeric: true },
          { key: "risk_aud", label: "Risk (AUD)", numeric: true },
          { key: "sector", label: "Sector" },
          { key: "id", label: "Intent" },
        ]}
      />
    </>
  );
}
export function Run({ state, controls }: Props) {
  const { run, feed, usage } = state;
  if (state.profile !== "paper")
    return (
      <Message>Live observation only. Order entry is unavailable.</Message>
    );
  if (run.forward && !run.intents.length && !run.running && !run.enabled) {
    const ai =
      usage.configured &&
      Number(usage.today) < Number(usage.daily_limit) &&
      Number(usage.month) < Number(usage.monthly_limit);
    return (
      <Card className="gap-4 p-5 shadow-none">
        <h2>Forward simulation · B + C</h2>
        <p className="text-sm">
          The scanner runs automatically during market hours. B follows the
          rules. C also needs AI approval. IBKR orders are disabled.
        </p>
        <Stats
          values={[
            ["Worker", state.worker_online ? "Online" : "Offline"],
            ["IBKR", state.broker_status],
            ["Feed", feed.status],
            ["Storage", state.store.ready ? "Ready" : "Check storage"],
            ["USD/AUD", formatted(state.fx, 4)],
            ["AI today USD", formatted(usage.today, 5)],
          ]}
        />
        {!ai && (
          <Message>
            Check AI configuration and budget. C skips entries without a valid
            response.
          </Message>
        )}
        <div className="flex gap-5 text-info text-sm">
          <a className="hover:underline" href="#scanner">
            Scanner
          </a>
          <a className="hover:underline" href="#reports">
            AI journal
          </a>
          <a className="hover:underline" href="#usage">
            AI usage
          </a>
        </div>
      </Card>
    );
  }
  const blocked = Boolean(
    run.blockers.length ||
    !run.enabled ||
    !state.worker_online ||
    state.broker_status !== "connected" ||
    !state.account ||
    controls.disabled ||
    !state.store.ready ||
    !state.broker ||
    Date.now() - Date.parse(state.broker.synced_at) > 35000 ||
    (!run.running && run.intents.length > 0) ||
    feed.qualification.status !== "Pass" ||
    !feed.mapping ||
    run.flattening,
  );
  return (
    <>
      <Card className="gap-4 p-5 shadow-none">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <h2>Paper execution</h2>
            <span
              className={cn(
                "flex items-center gap-1.5 text-xs font-medium",
                blocked ? "text-warning" : "text-success",
              )}
            >
              {blocked ? (
                <ShieldAlert className="size-4" />
              ) : (
                <ShieldCheck className="size-4" />
              )}
              {blocked
                ? "Entries blocked"
                : run.running
                  ? "Running"
                  : "Ready to start"}
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={controls.disabled || blocked || run.running}
              onClick={() =>
                void controls.run("start", { mapping: feed.mapping })
              }
            >
              <Play />
              Start paper
            </Button>
            <Flatten
              key={state.account + "-" + run.confirmation}
              state={state}
              controls={controls}
            />
          </div>
        </div>
        <Stats
          values={[
            ["Equity AUD", formatted(run.equity_aud)],
            ["Day loss AUD", formatted(run.day_loss_aud)],
            ["Week loss AUD", formatted(run.week_loss_aud)],
            ["Open risk AUD", formatted(run.open_risk_aud)],
            ["Reserved AUD", formatted(run.reserved_aud)],
            ["Open intents", run.intents.length],
            [
              "Feed sessions",
              feed.qualification.sessions + " / " + feed.qualification.required,
            ],
            ["AI today USD", formatted(usage.today, 5)],
            ["Daily cap USD", formatted(usage.daily_limit)],
          ]}
        />
        {run.reason && <p className="text-muted-foreground">{run.reason}</p>}
        {run.run_id && (
          <p className="font-mono text-xs text-muted-foreground wrap-anywhere">
            Run {run.run_id}
          </p>
        )}
        {run.blockers.length > 0 && (
          <details className="border-t pt-3" open>
            <summary className="cursor-pointer text-[13px] font-medium">
              Readiness checks · {run.blockers.length} unresolved
            </summary>
            <ul className="mt-3 grid list-disc gap-x-6 gap-y-1 pl-4 text-[13px] text-muted-foreground marker:text-warning lg:grid-cols-2">
              {run.blockers.map((text, i) => (
                <li key={i} className="wrap-anywhere">
                  {text}
                </li>
              ))}
            </ul>
          </details>
        )}
        <a className="w-fit text-sm text-info hover:underline" href="#scanner">
          Review scanner and feed qualification →
        </a>
      </Card>
      <Exposure state={state} />
    </>
  );
}
