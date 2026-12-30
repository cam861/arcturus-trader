import assert from "node:assert/strict";
import test from "node:test";
import { emptyFilters, filterWatchlist } from "../src/watchlist.ts";

const stock = {
  symbol: "ABC",
  name: "Acme Corp.",
  industry: "Banks",
  exchange: "NYSE",
  sector: "Finance",
  archived: false,
  reference_data: { market_cap: 2e9 },
};

test("filters combine across active and archived views without changing the list", () => {
  const archived = { ...stock, symbol: "ARC", archived: true };
  const rows = Object.freeze([
    stock,
    archived,
    { ...stock, symbol: "DEF", industry: "Insurance" },
    { ...stock, symbol: "GHI", name: "Other" },
    { ...stock, symbol: "JKL", reference_data: null },
  ]);
  const filters = { cap: "$2B – $10B", industry: "Banks", search: " acMe " };
  assert.deepEqual(filterWatchlist(rows, false, filters), [stock]);
  assert.deepEqual(filterWatchlist(rows, true, filters), [archived]);
  assert.equal(filterWatchlist(rows, false, emptyFilters).length, 4);
});

test("search is literal and matches symbol, company, exchange and classifications", () => {
  for (const search of ["abc", "corp.", "yse", "FIN", "bank"]) {
    assert.deepEqual(
      filterWatchlist([stock], false, { ...emptyFilters, search }),
      [stock],
    );
  }
  assert.deepEqual(
    filterWatchlist([stock], false, { ...emptyFilters, search: ".*" }),
    [],
  );
});

test("cap ranges include their lower bound and keep missing data separate", () => {
  const rows = [3e8 - 1, 3e8, 2e9, 1e10, 2e11].map((market_cap) => ({
    ...stock,
    reference_data: { market_cap },
  }));
  rows.push({ ...stock, industry: null, reference_data: null });
  const labels = [
    "Under $300M",
    "$300M – $2B",
    "$2B – $10B",
    "$10B – $200B",
    "$200B+",
    "Unknown",
  ];
  labels.forEach((cap, i) => {
    assert.deepEqual(filterWatchlist(rows, false, { ...emptyFilters, cap }), [
      rows[i],
    ]);
  });
  assert.deepEqual(
    filterWatchlist(rows, false, { ...emptyFilters, industry: "Unknown" }),
    [rows.at(-1)],
  );
});
