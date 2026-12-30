import assert from "node:assert/strict";
import test from "node:test";
import { summarizeShadow } from "../src/shadow-stats.ts";

function trade(status, net_aud, ...filters) {
  return {
    status,
    net_aud,
    fees_aud: net_aud == null ? null : "3",
    checks: filters.map((key) => ({ key, label: key })),
  };
}

test("a multi-filter trade contributes only once to the portfolio", () => {
  const result = summarizeShadow([
    trade("closed", "13.07", "Volume", "Sector"),
    trade("closed", "-7.15", "Volume", "Benchmark"),
    trade("closed", "-8.44", "Volume", "Benchmark", "Sector"),
    trade("expired", null, "Volume", "Benchmark", "Sector"),
    trade("blocked", null, "Spread"),
  ]);
  assert.equal(result.net.toFixed(2), "-2.52");
  assert.equal(result.fees, 9);
  assert.equal(result.closed, 3);
  assert.equal(result.wins, 1);
  assert.equal(result.losses, 2);
  assert.equal(result.expired, 1);
  assert.equal(result.blocked, 1);
  assert.equal(result.rules[0].count, 4);
  assert.equal(result.rules[0].sole, 0);
  assert.equal(result.rules.find((r) => r.key === "Spread").sole, 1);
  assert.equal(result.rules.find((r) => r.key === "Spread").net, null);
});

test("open and missing outcomes never appear as flat closes", () => {
  const summary = summarizeShadow(
    ["open", "waiting", "expired", "unresolved", "unrecorded"].map((s) =>
      trade(s, null, "Volume"),
    ),
  );
  assert.equal(summary.net, null);
  assert.equal(summary.unresolved, 2);
  assert.equal(summary.rules[0].closed, 0);
  assert.equal(summarizeShadow([trade("closed", "0", "Spread")]).net, 0);
});
