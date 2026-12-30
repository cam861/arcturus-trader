import {
  lazy,
  Suspense,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  BookOpen,
  Radar,
  Workflow,
  FileChartColumn,
  Cpu,
  ChartNoAxesCombined,
  Database,
  LayoutDashboard,
  LogOut,
  OctagonPause,
  WalletCards,
} from "lucide-react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
  useSidebar,
} from "@/ui/sidebar";
import { Button } from "@/ui/button";
import { Environment, Message, age, timestamp } from "@/shared";
import { Journal } from "@/records";
import { Accounts, Portfolio, Overview } from "@/portfolio";

import type { Controls, State } from "@/api";
import { cn } from "@/utils";

import { engine } from "@/run";
import { Decisions } from "@/decisions";
const History = lazy(() =>
  import("@/history").then((module) => ({ default: module.History })),
);
const Reports = lazy(() => import("@/reports"));
const Scanner = lazy(() => import("@/scanner"));
const pages = {
  overview: { title: "Overview", icon: LayoutDashboard },
  scanner: { title: "Scanner", icon: Radar },
  decisions: { title: "Decisions", icon: Workflow },
  accounts: { title: "Accounts", icon: WalletCards },
  portfolio: { title: "Orders & positions", icon: ChartNoAxesCombined },
  history: { title: "Market data", icon: Database },
  reports: { title: "Reports", icon: FileChartColumn },
  usage: { title: "AI usage", icon: Cpu },
  journal: { title: "Journal", icon: BookOpen },
};
type Page = keyof typeof pages;
function pageFromHash(): Page {
  const page = location.hash.slice(1).split("/")[0];
  return Object.hasOwn(pages, page) ? (page as Page) : "overview";
}

function Navigation({ page, controls }: { page: Page; controls: Controls }) {
  const { setOpenMobile } = useSidebar();
  return (
    <Sidebar>
      <SidebarHeader className="flex-row items-center gap-2.5 px-5 py-6 text-base font-semibold tracking-tight">
        <img className="size-8" alt="" src="/assets/arcturus.svg" />
        Arcturus Trader
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup className="px-3">
          <nav aria-label="Console">
            <SidebarMenu>
              {Object.entries(pages).map(([id, { title, icon: Icon }]) => (
                <SidebarMenuItem key={id}>
                  <SidebarMenuButton
                    asChild
                    isActive={id === page}
                    className="h-11 gap-3 px-3 text-muted-foreground"
                  >
                    <a
                      href={"#" + id}
                      aria-current={page === id ? "page" : undefined}
                      onClick={() => setOpenMobile(false)}
                    >
                      <Icon />
                      {title}
                    </a>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </nav>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter className="border-t p-3">
        <SidebarMenuButton
          className="h-11 gap-3 px-3"
          onClick={() => void controls.run("logout")}
        >
          <LogOut />
          Sign out
        </SidebarMenuButton>
      </SidebarFooter>
    </Sidebar>
  );
}

function clock(zone: string, now: Date) {
  return now.toLocaleString("en-GB", {
    timeZone: zone,
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

interface Props {
  state: State;
  controls: Controls;
  message: ReactNode;
  theme: ReactNode;
  offline: boolean;
}
export function Dashboard({ state, controls, message, theme, offline }: Props) {
  const [hash, setHash] = useState(location.hash);
  const page = pageFromHash();
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    function navigate() {
      setHash(location.hash);
      window.scrollTo(0, 0);
    }
    const timer = setInterval(() => setNow(new Date()), 1000);
    window.addEventListener("hashchange", navigate);
    return () => {
      clearInterval(timer);
      window.removeEventListener("hashchange", navigate);
    };
  }, []);
  // The clock keeps advancing even if an HTTP request stalls.
  const observed = useMemo(() => Date.now(), [state]);
  const slow = now.getTime() - observed > 5000;
  const unavailable = offline || slow || !state.worker_online;
  const last = state.broker?.synced_at;
  const stale =
    last &&
    (now.getTime() - Date.parse(last) > 35000 ||
      unavailable ||
      state.broker_status !== "connected");
  return (
    <SidebarProvider>
      <Navigation page={page} controls={controls} />
      <SidebarInset className="min-w-0">
        <header className="sticky top-0 z-20 border-b bg-background">
          <div className="flex min-h-15 items-center gap-1 px-2 lg:gap-3 sm:px-5">
            <SidebarTrigger className="size-9" />
            <Environment profile={state.profile} />
            <span className="min-w-0 truncate font-mono text-xs lg:text-sm">
              {state.broker?.account ??
                (state.account ? "Unverified" : "Unlinked")}
            </span>
            <span className="hidden border-l pl-3 text-muted-foreground lg:block">
              {engine(state)}
            </span>
            <div className="ml-auto flex items-center gap-0.5 lg:gap-3">
              {theme}
              <Button
                variant="outline"
                className="h-10 gap-1.5 border-destructive/35 bg-destructive/5 text-destructive hover:bg-destructive/15 hover:text-destructive max-sm:px-2! max-sm:text-xs"
                onClick={() => void controls.run("stop")}
              >
                <OctagonPause />
                Stop entries
              </Button>
            </div>
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 border-t bg-card px-4 py-2 font-mono text-[11px] text-muted-foreground sm:px-6 sm:text-xs">
            <span
              className={cn(
                "capitalize",
                state.broker_status === "connected" && !stale
                  ? "text-success"
                  : "text-warning",
              )}
            >
              IBKR{" "}
              {state.broker_status === "connected"
                ? "observing"
                : state.broker_status}
            </span>
            <span>NY {clock("America/New_York", now)}</span>
            <span>Brisbane {clock("Australia/Brisbane", now)}</span>
            <span className="lg:hidden">{engine(state)}</span>
            <span
              className={cn("sm:ml-auto", stale && "text-warning")}
              title={timestamp(last)}
            >
              {stale ? "Stale · " : ""}
              {last ? "Sync " + age(last, now) + " ago" : "No broker sync"}
            </span>
          </div>
          {message && <div className="p-2">{message}</div>}
        </header>
        <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-5 p-4 sm:gap-6 sm:p-6 lg:px-8 lg:pt-8">
          <h1>{pages[page].title}</h1>
          {state.eligibility &&
            state.worker_online &&
            !offline &&
            !slow &&
            (state.eligibility.level === "ready" ? (
              <p role="status" className="text-sm text-muted-foreground">
                {state.eligibility.message}
              </p>
            ) : (
              <div
                role="alert"
                className="rounded-md border border-destructive p-3 text-sm text-destructive"
              >
                <strong>
                  {state.eligibility.level === "unavailable"
                    ? "Scanner unavailable"
                    : "Reduced coverage"}
                </strong>
                <p>{state.eligibility.message}</p>
              </div>
            ))}
          {offline && (
            <Message>
              Console offline. Last known values only. Check IBKR directly.
            </Message>
          )}
          {slow && !offline && (
            <Message>
              Updates delayed. Displayed values and controls may be stale. Check
              IBKR directly.
            </Message>
          )}
          {!state.worker_online && (
            <Message>
              Worker offline. Broker and scanner data are stale. Check IBKR
              directly.
            </Message>
          )}
          {state.broker_error && <Message>{state.broker_error}</Message>}
          {stale && (
            <Message>
              Broker data is stale. Reconcile in Accounts before relying on
              these values.
            </Message>
          )}
          <Suspense fallback={<p role="status">Loading…</p>}>
            {(page === "reports" || page === "usage") && (
              <Reports state={state} usage={page === "usage"} />
            )}
            {page === "history" && (
              <History
                key={hash}
                state={state}
                controls={controls}
                qualification={hash === "#history/qualification"}
              />
            )}
            {page === "scanner" && (
              <Scanner
                state={state}
                controls={{ ...controls, disabled: controls.disabled || slow }}
                stale={unavailable || !!stale}
              />
            )}
          </Suspense>
          {page === "overview" && (
            <Overview
              state={state}
              controls={{ ...controls, disabled: controls.disabled || slow }}
            />
          )}
          {page === "decisions" && (
            <Decisions rows={state.decisions} id={hash.split("/")[1]} />
          )}
          {page === "accounts" && (
            <Accounts state={state} controls={controls} />
          )}
          {page === "portfolio" && <Portfolio state={state} />}

          {page === "journal" && <Journal events={state.events} />}
        </div>
      </SidebarInset>
    </SidebarProvider>
  );
}
