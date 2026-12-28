import { DecisionRows } from "@/decisions";
import { engine, Run, Exposure } from "@/run";
import { ArrowRight, Cable, RefreshCw, Unplug } from "lucide-react";
import type { Broker, Controls, State } from "@/api";
import { Button } from "@/ui/button";
import { Card } from "@/ui/card";
import { Environment, timestamp } from "@/shared";
import { Records, Journal } from "@/records";
import { cn } from "@/utils";

type Props = { state: State; controls: Controls };
function Amount({
  amount,
  pnl = false,
}: {
  amount: string | null;
  pnl?: boolean;
}) {
  if (amount == null) return "—";
  const value = Number(amount);
  return (
    <span
      title={amount}
      className={cn(
        "font-mono",
        pnl && value > 0 && "text-success",
        pnl && value < 0 && "text-destructive",
      )}
    >
      {value.toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
        signDisplay: pnl ? "exceptZero" : "auto",
      })}
    </span>
  );
}
function Balances({ broker }: { broker: Broker }) {
  return (
    <Card className="gap-4 px-5 py-5 shadow-none">
      <div className="flex items-center justify-between">
        <h2>Account balances</h2>
        <span className="font-mono text-xs text-muted-foreground">
          {broker.currency ?? "Currency unknown"}
        </span>
      </div>
      <dl className="grid gap-5 border-t pt-4 sm:grid-cols-2 xl:grid-cols-3">
        {(
          [
            ["Net liquidation", broker.net_liquidation],
            ["Buying power", broker.buying_power],
            ["Available funds", broker.available_funds],
            ["Realised P&L", broker.realized_pnl],
            ["Unrealised P&L", broker.unrealized_pnl],
          ] as const
        ).map(([label, value]) => (
          <div key={label}>
            <dt className="mb-1 text-muted-foreground">{label}</dt>
            <dd className="text-xl font-medium">
              <Amount amount={value} pnl={label.includes("P&L")} />
            </dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}
function BrokerPanel({ state, controls }: Props) {
  const connected = state.broker_status === "connected";
  const retrying = state.broker_status === "reconnecting";
  const connecting = retrying || state.broker_status === "connecting";
  const ready = state.account && state.worker_online && !controls.disabled;
  const hint = !state.account
    ? "Set the allowed IBKR account in 1Password, then restart the stack."
    : retrying
      ? "Broker data is stale. Entries are off while the worker retries."
      : connecting
        ? "Checking the gateway session and matching the allowed account…"
        : connected
          ? "Last verified " + timestamp(state.broker?.synced_at)
          : "Sign in to IB Gateway for this profile, then connect to verify your account and load balances.";
  return (
    <Card className="gap-4 p-5 shadow-none sm:p-6">
      <div className="flex flex-wrap items-center gap-3">
        <h2>Interactive Brokers</h2>
        <span
          className={cn(
            "flex items-center gap-1.5 text-xs font-medium capitalize",
            connected && "text-success",
            connecting && "text-info",
            state.broker_status === "error" && "text-warning",
          )}
        >
          <span className="size-1.5 rounded-full bg-current" />
          {connected ? "Observing" : state.broker_status}
        </span>
      </div>
      <p className="max-w-prose text-muted-foreground">{hint}</p>
      {connected && (
        <p className="text-sm text-muted-foreground">
          {state.fx ? `1 USD = ${Number(state.fx).toFixed(5)} AUD` : "USD/AUD unavailable"}
          {" · "}
          {state.feed.status === "disabled"
            ? "Quotes disabled"
            : `${state.feed.symbols.filter((s) => s.fresh).length} of ${state.feed.symbols.length} quotes fresh`}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {connected ? (
          <Button
            disabled={!ready}
            onClick={() => void controls.run("reconcile")}
          >
            <RefreshCw />
            Reconcile
          </Button>
        ) : (
          <Button
            disabled={!ready || connecting}
            onClick={() => void controls.run("connect")}
          >
            <Cable />
            {retrying ? "Reconnecting…" : connecting ? "Connecting…" : "Connect IBKR"}
          </Button>
        )}
        {state.broker_status !== "disconnected" && (
          <Button
            variant="outline"
            disabled={
              controls.disabled ||
              state.run.running ||
              state.run.flattening ||
              state.run.intents.length > 0
            }
            onClick={() => void controls.run("disconnect")}
          >
            <Unplug />
            Disconnect
          </Button>
        )}
      </div>
    </Card>
  );
}
function Positions({ broker }: { broker: Broker }) {
  return (
    <Records
      title="Open positions"
      rows={broker.positions}
      empty="IBKR reported no open positions."
      fields={[
        { key: "symbol", label: "Symbol" },
        { key: "quantity", label: "Quantity", numeric: true },
        { key: "avg_price", label: "Avg price", numeric: true },
        { key: "market_price", label: "Market price", numeric: true },
        { key: "market_value", label: "Market value", numeric: true },
        {
          key: "unrealized_pnl",
          label: "Unrealised P&L",
          numeric: true,
          render: (r) => <Amount amount={r.unrealized_pnl} pnl />,
        },
        { key: "currency", label: "Currency" },
      ]}
    />
  );
}
function Orders({ broker }: { broker: Broker }) {
  return (
    <Records
      title="Broker orders"
      rows={broker.orders}
      empty="No orders in the latest IBKR snapshot."
      fields={[
        { key: "symbol", label: "Symbol" },
        { key: "side", label: "Side" },
        { key: "type", label: "Type" },
        { key: "status", label: "Status" },
        { key: "quantity", label: "Quantity", numeric: true },
        { key: "filled", label: "Filled", numeric: true },
        { key: "remaining", label: "Remaining", numeric: true },
        { key: "price", label: "Price", numeric: true },
        { key: "currency", label: "Currency" },
        { key: "order_id", label: "Broker ID" },
      ]}
    />
  );
}
export function Portfolio({ state }: { state: State }) {
  const broker = state.broker;
  if (!broker)
    return (
      <p>
        Connect IBKR in{" "}
        <a className="text-info underline" href="#accounts">
          Accounts
        </a>{" "}
        to inspect positions, orders and fills.
      </p>
    );
  return (
    <>
      <Exposure state={state} />
      <Positions broker={broker} />
      <Orders broker={broker} />
      <Records
        title="Recent fills"
        rows={broker.fills}
        empty="No fills in the latest IBKR snapshot."
        fields={[
          { key: "time", label: "Time", render: (r) => timestamp(r.time) },
          { key: "symbol", label: "Symbol" },
          { key: "side", label: "Side" },
          { key: "quantity", label: "Quantity", numeric: true },
          { key: "price", label: "Price", numeric: true },
          { key: "commission", label: "Commission", numeric: true },
          { key: "currency", label: "Currency" },
          { key: "execution_id", label: "Execution ID" },
        ]}
      />
    </>
  );
}
export function Accounts({ state, controls }: Props) {
  return (
    <>
      <Card className="gap-0 divide-y py-0 shadow-none">
        {(["paper", "live"] as const).map((profile) => (
          <div key={profile} className="flex items-center gap-4 p-5">
            <Environment profile={profile} />
            {profile === state.profile ? (
              <>
                <span className="font-mono">{state.broker?.account ?? (state.account ? "Unverified" : "Unlinked")}</span>
                <span className="ml-auto text-muted-foreground">
                  {engine(state)}
                </span>
              </>
            ) : (
              <span className="text-muted-foreground">
                Unavailable on this deployment
              </span>
            )}
          </div>
        ))}
      </Card>
      <BrokerPanel state={state} controls={controls} />
      {state.broker && (
        <>
          <Balances broker={state.broker} />
          <Records
            title="Cash ledger"
            rows={state.broker.cash}
            empty="No currency balances reported."
            fields={[
              { key: "currency", label: "Currency" },
              { key: "balance", label: "Balance", numeric: true },
              { key: "fx_rate", label: "FX rate", numeric: true },
            ]}
          />
        </>
      )}
    </>
  );
}
export function Overview({ state, controls }: Props) {
  return (
    <>
      <Run state={state} controls={controls} />
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <BrokerPanel state={state} controls={controls} />
        <Card className="gap-3 p-5 shadow-none sm:p-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2>Historical data</h2>
            <a
              className="flex items-center gap-1 text-sm text-info hover:underline"
              href="#history"
            >
              Market data
              <ArrowRight className="size-4" />
            </a>
          </div>
          <dl className="divide-y text-sm">
            {(
              [
                [
                  "Massive API key",
                  state.massive_configured ? "Configured" : "Missing",
                ],
                ["Shared storage", state.store.ready ? "Ready" : "Unavailable"],
                ["Worker", state.worker_online ? "Online" : "Offline"],
              ] as const
            ).map(([label, value]) => (
              <div
                className="flex items-center justify-between gap-2 py-2"
                key={label}
              >
                <dt className="text-muted-foreground">{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </div>
      {state.broker && (
        <>
          <Balances broker={state.broker} />
          <Positions broker={state.broker} />
          <Orders broker={state.broker} />
        </>
      )}
      <DecisionRows rows={state.decisions.slice(0, 5)} />
      <Journal events={state.events.slice(0, 5)} />
    </>
  );
}
