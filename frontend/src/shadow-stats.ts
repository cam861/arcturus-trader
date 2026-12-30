import type { Value } from "./trading";

export type ShadowCheck = {
  key: string;
  label: string;
  value: Value;
  limit: number;
  unit: string;
  required: string;
  reason: string;
};
export type ShadowTrade = {
  id: string;
  session: string;
  at: string;
  bar_end: string;
  symbol: string;
  sector: string;
  filters: string;
  checks: ShadowCheck[];
  status: string;
  reason: Value;
  equity_aud: Value;
  signal_ask: Value;
  planned_quantity: number | null;
  planned_risk_aud: Value;
  quantity: number | null;
  floor_override: boolean | null;
  risk_aud: Value;
  stop: Value;
  target: Value;
  entry: Value;
  entry_at: Value;
  entry_fx: Value;
  mark: Value;
  marked_at: Value;
  mark_fx: Value;
  open_aud: Value;
  exit: Value;
  exit_at: Value;
  exit_fx: Value;
  fees_aud: Value;
  gross_aud: Value;
  net_aud: Value;
};

function stats(rows: ShadowTrade[]) {
  const closed = rows.filter((r) => r.status === "closed" && r.net_aud != null);
  const count = (status: string) =>
    rows.filter((r) => r.status === status).length;
  return {
    count: rows.length,
    sole: rows.filter((r) => r.checks.length === 1).length,
    closed: closed.length,
    wins: closed.filter((r) => Number(r.net_aud) > 0).length,
    losses: closed.filter((r) => Number(r.net_aud) < 0).length,
    net: closed.length
      ? closed.reduce((v, r) => v + Number(r.net_aud), 0)
      : null,
    fees: closed.length
      ? closed.reduce((v, r) => v + Number(r.fees_aud), 0)
      : null,
    open: count("open"),
    waiting: count("waiting"),
    expired: count("expired"),
    blocked: count("blocked"),
    unresolved: count("unresolved") + count("unrecorded"),
  };
}

export function summarizeShadow(rows: ShadowTrade[]) {
  const groups = new Map<
    string,
    { key: string; label: string; rows: ShadowTrade[] }
  >();
  for (const row of rows)
    for (const c of row.checks) {
      let group = groups.get(c.key);
      if (!group) {
        group = { key: c.key, label: c.label, rows: [] };
        groups.set(c.key, group);
      }
      group.rows.push(row);
    }
  const rules = Array.from(groups.values(), (g) => ({
    key: g.key,
    label: g.label,
    ...stats(g.rows),
  }));
  rules.sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  return { ...stats(rows), rules };
}
