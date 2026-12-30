// PRO-141. From frontend, after npm run build, with Playwright and Chromium installed:
//   node tests/console-smoke.mjs                         # offline dist
//   node tests/console-smoke.mjs http://127.0.0.1:8080   # served HTML and assets
// Optionally set CHROMIUM_PATH to a local headless executable. No runtime downloads.
// All API responses are synthetic in both modes. No login or journal access.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import { fileURLToPath } from "node:url";

const served = process.argv[2];
if (served) assert.match(served, /^http:\/\/(127\.0\.0\.1|localhost):\d+$/);
const origin = served || "http://console.test";
const previous = "2026-12-29";
const now = "2026-12-30T14:00:00Z";
const stock = {
  symbol: "ABC",
  name: "Acme Bank",
  conid: "1",
  archived: false,
  industry: "Banks",
  exchange: "NYSE",
  sector: "Finance",
  reference_data: {
    session: previous,
    market_cap: 2e9,
    low_52w: "21",
    high_52w: "42",
  },
};
const state = {
  profile: "paper",
  worker_online: true,
  broker_status: "disconnected",
  run: { forward: true, intents: [] },
  scanner: [],
  feed: {
    symbols: [],
    status: "waiting",
    qualification: { status: "Pending", days: [], sessions: 0, required: 20 },
  },
  watchlist: [
    stock,
    { ...stock, symbol: "DEF", conid: "2", industry: "Insurance" },
    { ...stock, symbol: "GHI", conid: "3", reference_data: null },
    { ...stock, symbol: "ARC", conid: "4", archived: true },
  ],
};

function report(params) {
  const start = params.get("start");
  const end = params.get("end");
  const row = {
    at: previous + "T15:10:00Z",
    symbol: "ABC",
    reason: "Fixture only",
  };
  const prior = start === previous && end === previous;
  return {
    start,
    end,
    profile: "paper",
    version: "fixture",
    as_of: now,
    reviews: prior ? [{ ...row, id: "C1", opinion: "Not asked" }] : [],
    shadow: prior
      ? [
          {
            ...row,
            id: "B1",
            bar_end: row.at,
            status: "blocked",
            checks: [
              {
                key: "samples",
                label: "Samples",
                value: null,
                limit: 5,
                required: "≥",
                unit: "",
              },
            ],
          },
        ]
      : [],
  };
}

async function check(browser, width) {
  const page = await browser.newPage({
    viewport: { width, height: 900 },
    serviceWorkers: "block",
  });
  page.setDefaultTimeout(5000);
  await page.clock.setFixedTime(new Date(now));
  const failures = [];
  page.on("pageerror", (error) => failures.push(error.message));
  page.on("response", (response) => {
    if (!response.ok()) failures.push(response.status() + " " + response.url());
  });
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin === origin && request.method() === "GET") {
      if (path === "/api/state") return route.fulfill({ json: state });
      if (path === "/api/reports")
        return route.fulfill({ json: report(url.searchParams) });
      if (path.startsWith("/api/chart/"))
        return route.fulfill({ json: { bars: [] } });
      if (path === "/" || /^\/assets\/[\w.-]+$/.test(path)) {
        if (served)
          return route.fulfill({
            response: await route.fetch({ maxRedirects: 0 }),
          });
        const file = path === "/" ? "/index.html" : path;
        return route.fulfill({
          path: fileURLToPath(new URL("../dist" + file, import.meta.url)),
        });
      }
    }
    failures.push("Blocked " + request.method() + " " + path);
    return route.abort();
  });

  const button = (name) => page.getByRole("button", { name });
  const visible = (text) => page.getByText(text, { exact: true }).waitFor();
  const checkWidth = async () => {
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      `Page overflow at ${width}px on ${page.url()}`,
    );
  };
  await page.goto(origin + "/#scanner");
  await visible("Previous session · " + previous);
  await checkWidth();
  const search = page.getByLabel("Search watchlist");
  await search.fill("aCmE");
  await page.getByLabel("Industry", { exact: true }).selectOption("Banks");
  await page.getByLabel("Market cap").selectOption("$2B – $10B");
  await visible("1 of 3 symbols");
  await button(/^Archived /).click();
  await visible("Saved session · " + previous);
  await visible("1 of 1 symbols");
  await search.fill(".*");
  await visible("No symbols match these filters.");
  await button("Clear filters").click();
  await button(/^Active /).click();
  await button(/^GHI /).click();
  await visible("Configure Massive for market cap and daily prices.");

  await page.goto(origin + "/#reports");
  await page.getByText(/^No C decisions in this period/).waitFor();
  await button("Shadow portfolio").click();
  await page.getByText(/^No shadow signals in this period/).waitFor();
  await page.getByLabel("From", { exact: true }).fill(previous);
  await page.getByLabel("Through").fill(previous);
  await button("Apply").click();
  await visible("Samples · Missing");
  await checkWidth();
  await button("AI journal").click();
  await page.getByRole("cell", { name: "Not asked" }).waitFor();
  await visible("Fixture only");
  await checkWidth();
  assert.deepEqual(failures, []);
  await page.close();
  console.log(
    `PASS ${width}px scanner, AI journal and shadow (${served || "dist"}, synthetic API)`,
  );
}

const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_PATH,
});
try {
  for (const width of [390, 1440]) await check(browser, width);
} finally {
  await browser.close();
}
