import { useEffect, useId, useState } from "react";
import { Search } from "lucide-react";
import type { Ticker } from "@/api";
import { Input } from "@/ui/input";
import { cn } from "@/utils";

const SYMBOL = /^[A-Z][A-Z0-9]{0,9}([.-][A-Z0-9]{1,5})?$/;
const types: Record<string, string> = {
  CS: "Stock",
  ETF: "ETF",
  ADRC: "ADR",
  PFD: "Preferred",
  WARRANT: "Warrant",
  FUND: "Fund",
  UNIT: "Unit",
  RIGHT: "Right",
};

export function TickerSearch({
  value,
  onChange,
}: {
  value?: Ticker;
  onChange: (ticker?: Ticker) => void;
}) {
  const id = useId();
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [found, setFound] = useState<{
    text: string;
    ready: boolean;
    results: Ticker[];
  }>();
  const query = text.trim();
  useEffect(() => {
    if (!query || value) return;
    const abort = new AbortController();
    // Wait for a pause in typing. An aborted reply can never replace a newer one.
    const timer = setTimeout(async () => {
      try {
        const response = await fetch(
          "/api/tickers?" + new URLSearchParams({ q: query }),
          { cache: "no-store", signal: abort.signal },
        );
        const data = response.ok ? await response.json() : null;
        if (abort.signal.aborted) return;
        setFound({ text: query, ready: false, results: [], ...data });
        setActive(0);
      } catch {
        if (!abort.signal.aborted)
          setFound({ text: query, ready: false, results: [] });
      }
    }, 200);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [query, value]);

  const current = found?.text === query ? found : undefined;
  const typed = query.toUpperCase();
  const options: (Ticker & { typed?: boolean })[] = [
    ...(current?.results ?? []),
  ];
  // Delisted tickers aren't in the active list but may still have history.
  if (
    current &&
    SYMBOL.test(typed) &&
    !options.some((option) => option.symbol === typed)
  )
    options.push({ symbol: typed, name: "", type: "", typed: true });
  const expanded = open && !value && !!query && !!current;

  function choose(option: Ticker) {
    onChange({ symbol: option.symbol, name: option.name, type: option.type });
    setText(option.symbol + (option.name ? " · " + option.name : ""));
    setOpen(false);
  }
  return (
    <div className="relative grid gap-2">
      <label htmlFor={id} className="font-medium">
        Stock or fund
      </label>
      <div className="relative">
        <Search className="pointer-events-none absolute top-3 left-3 size-4 text-muted-foreground" />
        <Input
          id={id}
          role="combobox"
          aria-expanded={expanded}
          aria-controls={id + "-list"}
          aria-autocomplete="list"
          aria-activedescendant={
            expanded && options.length ? `${id}-${active}` : undefined
          }
          required
          autoComplete="off"
          spellCheck={false}
          maxLength={60}
          placeholder="Name or ticker, e.g. Tesla"
          className="h-10 pl-9"
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            if (value) onChange(undefined);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={(event) => {
            if (event.key === "Escape") setOpen(false);
            // Never submit a company name that hasn't been resolved to a ticker.
            if (event.key === "Enter" && !value) event.preventDefault();
            if (!expanded || !options.length) return;
            if (event.key === "Enter") choose(options[active]);
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              const step = event.key === "ArrowDown" ? 1 : -1;
              setActive((active + step + options.length) % options.length);
            }
          }}
        />
      </div>
      {expanded && (
        <div className="absolute top-full z-30 mt-1 w-full overflow-hidden rounded-md border bg-popover text-popover-foreground shadow-md">
          {!current.ready && (
            <p className="px-3 py-2 text-xs text-muted-foreground">
              Search isn't ready. You can still use an exact ticker.
            </p>
          )}
          {current.ready && !options.length && (
            <p className="px-3 py-2 text-muted-foreground">No matches.</p>
          )}
          <ul
            id={id + "-list"}
            role="listbox"
            aria-label="Matching tickers"
            className="max-h-72 overflow-y-auto"
          >
            {options.map((option, index) => (
              <li
                key={option.symbol}
                id={`${id}-${index}`}
                role="option"
                aria-selected={index === active}
                ref={(node) => {
                  if (index === active)
                    node?.scrollIntoView({ block: "nearest" });
                }}
                className={cn(
                  "flex cursor-pointer items-baseline gap-3 px-3 py-2",
                  index === active && "bg-accent text-accent-foreground",
                )}
                onMouseMove={() => setActive(index)}
                // Keep focus in the field so blur can't close the list first.
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(option)}
              >
                <span className="w-16 shrink-0 font-mono font-medium">
                  {option.symbol}
                </span>
                <span className="min-w-0 flex-1 truncate">
                  {option.typed ? "Use this exact ticker" : option.name}
                </span>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {types[option.type] ?? option.type}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
