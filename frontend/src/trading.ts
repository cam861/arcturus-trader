import { useEffect, useState } from "react";

export type Value = string | null;
export interface PaperRun {
  forward: boolean;
  enabled: boolean;
  running: boolean;
  blockers: string[];
  reason: string;
  run_id: Value;
  mapping: Value;
  flattening: boolean;
  confirmation: Value;
  reserved_aud: Value;
  equity_aud: Value;
  day_loss_aud: Value;
  week_loss_aud: Value;
  open_risk_aud: Value;
  intents: {
    id: string;
    symbol: string;
    quantity: number;
    held: number;
    protected: number;
    status: string;
    risk_aud: Value;
    problem: Value;
    entry: Value;
    stop: Value;
    sector: string;
  }[];
}
export interface Candidate {
  symbol: string;
  at: string;
  status: string;
  reason: string;
  score: Value;
  relative_volume: Value;
  vwap: Value;
  spread_bps: Value;
  entry: Value;
  stop: Value;
  target: Value;
  quantity: number | null;
  sector: Value;
  samples: number | null;
}
export interface Intraday {
  symbol: string;
  session: string;
  bars: {
    at: string;
    open: Value;
    high: Value;
    low: Value;
    close: Value;
    volume: Value;
    vwap: Value;
    complete: boolean;
  }[];
}
export interface Decision {
  id: string;
  at: string;
  symbol: string;
  portfolio: string;
  verdict: string;
  reason: string;
  latency_ms: number | null;
  cost_usd: Value;
}
export type Evidence = Record<string, unknown>;
export interface DecisionStep {
  id: string;
  parent: string | null;
  label: string;
  status: string;
  reason: string;
  evidence: Evidence;
}
export interface Detail extends Decision {
  session: string;
  strategy: string;
  trace_id: Value;
  model: Value;
  nodes: DecisionStep[];
  evidence: Evidence;
}
export interface Usage {
  today: Value;
  month: Value;
  daily_limit: Value;
  monthly_limit: Value;
  attempts: number;
  pending: number;
  model: Value;
  configured: boolean;
  enabled: boolean;
  currency: string;
}

// Discard responses to an old selection. A chart must never retain another symbol's bars.
export function useRead<T>(path: string | null, interval?: number) {
  const [result, setResult] = useState<{
    path: string;
    data?: T;
    error?: string;
  }>();
  const [reload, setReload] = useState(0);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: number;
    async function read(url: string) {
      try {
        const response = await fetch(url, {
          credentials: "same-origin",
          cache: "no-store",
          signal: AbortSignal.any([
            controller.signal,
            AbortSignal.timeout(15000),
          ]),
        });
        const data = await response.json();
        if (!controller.signal.aborted)
          setResult(
            response.ok
              ? { path: url, data }
              : {
                  path: url,
                  error:
                    typeof data?.detail === "string"
                      ? data.detail
                      : "Request unavailable.",
                },
          );
      } catch {
        if (!controller.signal.aborted)
          setResult({
            path: url,
            error:
              "Unable to retrieve the latest records. Check the console connection.",
          });
      }
      if (!controller.signal.aborted && interval)
        timer = window.setTimeout(() => void read(url), interval);
    }
    void read(path);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, interval, reload]);
  return {
    ...(result?.path === path ? result : undefined),
    retry: () => {
      setResult(undefined);
      setReload((n) => n + 1);
    },
  };
}

export function number(value: Value | number | undefined) {
  if (value == null || value === "" || !Number.isFinite(Number(value)))
    return null;
  return Number(value);
}
export function formatted(value: Value | number | undefined, digits = 2) {
  return (
    number(value)?.toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }) ?? "—"
  );
}
export const nyDate = (date: Date) =>
  new Intl.DateTimeFormat("sv-SE", { timeZone: "America/New_York" }).format(
    date,
  );
export const nyTime = (at: string) =>
  new Date(at).toLocaleTimeString("en-GB", {
    timeZone: "America/New_York",
    hour: "2-digit",
    minute: "2-digit",
  });

type DayCheck = {
  expected: number;
  observed: number;
  signals: number;
  matched: number;
  close_bps: number | null;
  vwap_bps: number | null;
  volume_pct: number | null;
};
export type Feed = {
  status: "disabled" | "waiting" | "connecting" | "streaming" | "error";
  message: string;
  mapping: string;
  symbols: {
    symbol: string;
    conid: string;
    bid: Value;
    ask: Value;
    last: Value;
    at: Value;
    realtime: boolean;
    fresh: boolean;
    age_seconds: number | null;
    coverage: number | null;
    vwap: Value;
  }[];
  qualification: DayCheck & {
    dates?: string[];
    reviewed_at?: Value;
    total_symbol_days?: number;
    status: "Pass" | "Fail" | "Inconclusive";
    reason: string;
    sessions: number;
    required: number;
    signal_pct: number | null;
    missing_pct: number | null;
    days: (DayCheck & { date: string; symbol: string })[];
  };
};
export type Report = {
  shadow: import("./shadow-stats").ShadowTrade[];
  start: string;
  end: string;
  as_of: string;
  account: Value;
  profile: string;
  version: string;
  reviews: {
    id: string;
    at: string;
    symbol: string;
    opinion: string;
    reason: string;
    b_status: string;
    b_net_aud: Value;
    c_status: string;
    c_net_aud: Value;
    c_what_if_aud: Value;
    c_quantity: number | null;
    c_floor_override: boolean | null;
    c_risk_aud: Value;
    invalidation: Value;
    decision_reason: string;
    cost_usd: Value;
    latency_ms: number;
  }[];
  executions: {
    execution_id: string;
    symbol: string;
    run_id: string;
    intent: string;
    at: string;
    leg: string;
    quantity: string;
    usd: string;
    commission: Value;
    fx: Value;
    approved_ask: Value;
    slippage_usd: Value;
  }[];
  books: {
    portfolio: string;
    sessions: number;
    trades: number;
    net_aud: Value;
    return_pct: Value;
    hit_pct: Value;
    profit_factor: Value;
    mean_aud: Value;
    turnover_aud: Value;
    max_drawdown_pct: Value;
    cost_usd: Value;
    cost_aud: Value;
    eligible: boolean;
  }[];
  daily: {
    cohort: string;
    mapping: string;
    strategy: string;
    session: string;
    portfolio: string;
    net_aud: Value;
    equity_aud: Value;
    trades: number;
    cost_aud: Value;
  }[];
  comparison: {
    pair: string;
    sessions: number;
    net_aud: Value;
    low_aud: Value;
    high_aud: Value;
  }[];
  reconciliation: {
    from: string;
    to: string;
    session: string;
    currency: string;
    opening: Value;
    closing: Value;
    realized: Value;
    unrealized_change: Value;
    difference: Value;
    status: string;
  }[];
  outcomes: {
    symbol: string;
    at: string;
    portfolio: string;
    verdict: string;
    net_aud: Value;
  }[];
  usage: {
    at: string;
    model: string;
    purpose: string;
    status: string;
    cost_usd: Value;
    tokens: number | null;
  }[];
};
