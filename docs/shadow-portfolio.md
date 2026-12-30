# Book B shadow portfolio

Open **Reports → Shadow portfolio** in the forward simulation. Select a New York date range. The view refreshes every 15 seconds when the range ends today. Select a filter to narrow the table and use the row details to inspect the measurements, original decision, planned and filled quantities, prices, FX, fees and outcome. **Export CSV → Shadow portfolio** includes the selected dates across all filters.

A single shadow balance starts at A$5,000 per experiment cohort. It compounds its own closed results and marks open trades using the same capacity function as Book B. Its positions share the same risk, sector, buying power, portfolio loss and position limits with one another. They consume no Book B or C capital.

The worker records each failed Book B context check and its decision-time threshold. These include prior sessions, relative volume, VWAP, benchmark, sector and spread. More than one filter may apply to a single signal. Filter totals overlap. The portfolio counts a trade once. The breakdown describes the trades each filter rejected, without estimating the effect of removing any one filter in isolation.

Only the strategy checks are waived. Missing inputs, bad quotes, expired opportunities and risk failures cannot create simulated fills. Each eligible rejection must get a new executable quote before the existing deadline. Size is recalculated on the entry ask. Stops, targets and the final ten minutes of the session use the shared bid exit code. Open marks are before fees. Net AUD includes both FX conversions and the simulated round-trip fee. Blocked, expired, unresolved and waiting entries have no realised result.

The shadow portfolio uses the original B decision ID and a hypothetical S trade in the same transaction. It submits no orders and requests no model calls. Book C model declines remain in the AI journal. Historical decisions stay unchanged. A prior-session unresolved position will block new shadow entries pending reconciliation without preventing Book B or C entries.
