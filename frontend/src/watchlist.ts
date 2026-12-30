import type { State } from "@/api";

export const capBands = [
  { label: "Under $300M", upper: 3e8 },
  { label: "$300M – $2B", upper: 2e9 },
  { label: "$2B – $10B", upper: 1e10 },
  { label: "$10B – $200B", upper: 2e11 },
  { label: "$200B+", upper: Infinity },
];
export const emptyFilters = { search: "", cap: "", industry: "" };

export function filterWatchlist(
  watchlist: State["watchlist"],
  archived: boolean,
  filters: typeof emptyFilters,
) {
  const search = filters.search.trim().toLowerCase();
  return watchlist.filter((row) => {
    if (row.archived !== archived) return false;
    if (filters.industry && (row.industry || "Unknown") !== filters.industry)
      return false;
    const cap = row.reference_data?.market_cap;
    const band =
      cap == null
        ? "Unknown"
        : capBands.find(({ upper }) => cap < upper)?.label;
    if (filters.cap && filters.cap !== band) return false;
    return (
      !search ||
      [row.symbol, row.name, row.exchange, row.sector, row.industry].some(
        (field) => field?.toLowerCase().includes(search),
      )
    );
  });
}
