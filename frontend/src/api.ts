import type { PaperRun, Feed, Usage, Decision, Candidate } from "@/trading";
import { useCallback, useEffect, useRef, useState } from "react";

export type Profile = "paper" | "live";
type Amount = string | null;
export interface Broker {
  synced_at: string;
  account: string;
  profile: Profile;
  currency: string | null;
  net_liquidation: Amount;
  buying_power: Amount;
  available_funds: Amount;
  realized_pnl: Amount;
  unrealized_pnl: Amount;
  cash: { currency: string; balance: Amount; fx_rate: Amount }[];
  positions: {
    symbol: string;
    quantity: Amount;
    avg_price: Amount;
    market_price: Amount;
    market_value: Amount;
    currency: string;
    unrealized_pnl: Amount;
  }[];
  orders: {
    order_id: string;
    symbol: string;
    side: string;
    type: string;
    status: string;
    quantity: Amount;
    filled: Amount;
    remaining: Amount;
    price: Amount;
    currency: string;
  }[];
  fills: {
    execution_id: string;
    symbol: string;
    side: string;
    quantity: Amount;
    price: Amount;
    commission: Amount;
    currency: string;
    time: string | null;
  }[];
}
export interface HistoryInput {
  symbol: string;
  start: string;
  end: string;
  timespan: "day" | "minute";
  adjusted: boolean;
}
export interface Job extends HistoryInput {
  id: string;
  created_at: string;
  status: "queued" | "running" | "completed" | "failed";
  error: string | null;
  progress: null | { done: number; total: number };
  result: null | {
    manifest: string;
    rows: number;
    downloaded: number;
    reused: number;
    missing: string[];
    // Absent from requests completed before long ranges were supported.
    missing_count?: number;
    available_from?: string | null;
  };
}
export interface LibraryEntry extends HistoryInput {
  name: string | null;
  updated: string;
  sessions: number;
  rows: number;
  bytes: number;
  missing: string[];
  missing_count: number;
  gaps: [string, string][];
  manifest: string;
}
export interface Ticker {
  symbol: string;
  name: string;
  type: string;
}
export interface State {
  watchlist: {
    symbol: string;
    name: string | null;
    conid: string | null;
    archived: boolean;
    error: string | null;
    exchange: string | null;
    sector: string | null;
    industry: string | null;
    reference_data: {
      session: string;
      market_cap?: number | null;
      low_52w?: string;
      high_52w?: string;
      previous?: {
        open: string;
        high: string;
        low: string;
        close: string;
        volume: string;
      };
      retrying: boolean;
    } | null;
  }[];
  run: PaperRun;
  feed: Feed;
  usage: Usage;
  eligibility?: {
    level: "unavailable" | "degraded" | "ready";
    message: string;
  } | null;
  scanner: Candidate[];
  decisions: Decision[];
  profile: Profile;
  account: string | null;
  csrf: string;
  version: number;
  broker_status:
    "connected" | "disconnected" | "connecting" | "reconnecting" | "error";
  broker_error: string | null;
  fx: Amount;
  broker: Broker | null;
  store: {
    ready: boolean;
    message: string;
    used_bytes: number | null;
    limit_bytes: number;
    routine_limit_bytes: number;
    warning?: string;
  };
  massive_configured: boolean;
  worker_online: boolean;
  jobs: Job[];
  library: LibraryEntry[];
  events: { at: string; action: string; detail: string }[];
}

type Payload =
  | { symbol: string; archive: boolean }
  | (HistoryInput & { rights_confirmed: true })
  | { mapping: string }
  | { confirmation: string };
export type Command =
  | "watchlist"
  | "start"
  | "flatten"
  | "connect"
  | "disconnect"
  | "reconcile"
  | "history"
  | "stop"
  | "logout";
interface Owner {
  password: string;
  otp?: string;
}
export type Controls = {
  disabled: boolean;
  run: (command: Command, body?: Payload) => Promise<void>;
};
const confirmation: Record<Command, string> = {
  watchlist: "Watchlist updated.",
  start: "Paper start acknowledged. Check run status and entry restrictions.",
  flatten: "Flatten requested. Check IBKR for remaining positions and orders.",
  stop: "Stop acknowledged. Verify working orders and remaining exposure in IBKR.",
  connect: "Connection requested. Waiting for a verified snapshot.",
  disconnect: "Observation disconnected.",
  history: "Download requested. Track progress in Downloads.",
  reconcile: "Reconciliation requested.",
  logout: "",
};

export function useSession() {
  const [profile, setProfile] = useState<Profile>();
  const [state, setState] = useState<State>();
  const [offline, setOffline] = useState(false);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState<{ error: boolean; text: string }>();
  const requestId = useRef(0);
  const writing = useRef(false);

  // A late polling response must never overwrite a command acknowledgement.
  const request = useCallback(
    async (
      action: "state" | "login" | Command,
      body?: Owner | Payload,
      current?: State,
    ) => {
      const polling = action === "state";
      if (polling && writing.current) return;
      const id = ++requestId.current;
      let responded = false;
      if (!polling) {
        writing.current = true;
        setPending(true);
        setNotice(undefined);
      }
      try {
        const headers: Record<string, string> = {
          "Content-Type": "application/json",
        };
        if (current) {
          headers["X-CSRF-Token"] = current.csrf;
          headers["Idempotency-Key"] = crypto.randomUUID();
        }
        const res = await fetch("/api/" + action, {
          cache: "no-store",
          credentials: "same-origin",
          signal: AbortSignal.timeout(8000),
          ...(!polling && {
            method: "POST",
            headers,
            body: JSON.stringify({
              ...body,
              version: current?.version,
              profile: current?.profile,
            }),
          }),
        });
        const data = res.status === 204 ? null : await res.json();
        if (id !== requestId.current) return;
        responded = true;
        if (res.ok && action === "logout") {
          setState(undefined);
          setOffline(false);
          return;
        }
        if (res.status === 401) {
          setState(undefined);
          if (data.profile) setProfile(data.profile);
        }
        if (!res.ok) {
          if (polling && res.status === 401 && data.profile) {
            setOffline(false);
            return;
          }
          if (res.status === 409 && data.state) setState(data.state);
          throw new Error(
            typeof data?.detail === "string"
              ? data.detail
              : "Request failed. Refresh the page.",
          );
        }
        setProfile(data.profile);
        setState(data);
        setOffline(false);
        if (action !== "login" && action !== "state")
          setNotice({ error: false, text: confirmation[action] });
      } catch (error) {
        if (id !== requestId.current) return;
        setOffline(polling || !responded);
        if (!polling)
          setNotice({
            error: true,
            text:
              action === "stop" ||
              (["start", "flatten"].includes(action) && !responded)
                ? "Unconfirmed. Inspect your positions and orders in IBKR directly."
                : error instanceof Error && error.name === "Error"
                  ? error.message
                  : "No response from the console. Check your connection and try again.",
          });
      } finally {
        if (id === requestId.current) {
          writing.current = false;
          setPending(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    if (pending) return;
    const sync = () => void request("state");
    // Schedule after completion so slow networks can't starve the initial read.
    let cancelled = false;
    let timer: number;
    async function poll() {
      await request("state");
      if (!cancelled) timer = window.setTimeout(poll, 2000);
    }
    void poll();
    window.addEventListener("focus", sync);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      window.removeEventListener("focus", sync);
    };
  }, [pending, request]);
  useEffect(() => {
    if (!notice || notice.error) return;
    const timer = setTimeout(() => setNotice(undefined), 7000);
    return () => clearTimeout(timer);
  }, [notice]);

  return {
    profile,
    state,
    notice,
    offline,
    pending,
    login: (body: Owner) => request("login", body),
    dismiss: () => setNotice(undefined),
    controls: {
      run: (command: Command, body?: Payload) => request(command, body, state),
      disabled: offline || pending,
    },
  };
}
