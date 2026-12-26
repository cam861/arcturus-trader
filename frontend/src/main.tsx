import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowRight,
  Eye,
  EyeOff,
  KeyRound,
  Moon,
  ShieldCheck,
  Sun,
} from "lucide-react";
import { useSession } from "@/api";
import { Button } from "@/ui/button";
import { Input } from "@/ui/input";
import { Environment, Message } from "@/shared";
import { Dashboard } from "@/dashboard";
import "./index.css";

function ThemeToggle() {
  const [dark, setDark] = useState(
    () => localStorage.getItem("theme") !== "light",
  );
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("theme", dark ? "dark" : "light");
  }, [dark]);
  const label = dark ? "Use light mode" : "Use dark mode";
  return (
    <Button
      aria-label={label}
      title={label}
      size="icon"
      variant="ghost"
      onClick={() => setDark(!dark)}
    >
      {dark ? <Sun /> : <Moon />}
    </Button>
  );
}

function App() {
  const { state, profile, notice, login, offline, pending, dismiss, controls } =
    useSession();
  const [revealed, reveal] = useState(false);
  const message = notice && (
    <Message success={!notice.error} close={dismiss}>
      {notice.text}
    </Message>
  );
  if (state)
    return (
      <Dashboard
        state={state}
        controls={controls}
        offline={offline}
        message={message}
        theme={<ThemeToggle />}
      />
    );
  return (
    <main className="flex min-h-svh flex-col bg-card">
      <header className="flex items-center justify-between p-5 sm:px-9 sm:py-7">
        <div className="flex items-center gap-2.5 text-base font-semibold tracking-tight">
          <img src="/assets/arcturus.svg" className="size-8" alt="" />
          Arcturus Trader
        </div>
        <ThemeToggle />
      </header>
      <div className="flex flex-1 items-center justify-center px-6 pt-10 pb-24">
        <div className="w-full max-w-sm space-y-6">
          <div className="flex items-center justify-between">
            <h1 className="text-[1.75rem]">Owner sign in</h1>
            {profile && <Environment profile={profile} />}
          </div>
          {message}
          {!profile ? (
            offline ? (
              <Message>Console unavailable. Retrying the connection…</Message>
            ) : (
              <p role="status">Checking session…</p>
            )
          ) : (
            <form
              className="space-y-5"
              onSubmit={(event) => {
                event.preventDefault();
                const fields = new FormData(event.currentTarget);
                void login({
                  password: String(fields.get("password")),
                  otp:
                    profile === "live" ? String(fields.get("otp")) : undefined,
                });
                event.currentTarget.reset();
                reveal(false);
              }}
            >
              <input type="hidden" autoComplete="username" value="owner" />
              <div className="space-y-2">
                <label className="font-medium" htmlFor="password">
                  Console password
                </label>
                <div className="relative">
                  <KeyRound
                    aria-hidden
                    className="absolute top-3.5 left-3.5 size-4 text-muted-foreground"
                  />
                  <Input
                    className="h-11 px-10"
                    autoFocus
                    id="password"
                    name="password"
                    type={revealed ? "text" : "password"}
                    autoComplete="current-password"
                    required
                  />
                  <Button
                    className="absolute top-1 right-1 text-muted-foreground"
                    type="button"
                    size="icon"
                    variant="ghost"
                    onClick={() => reveal(!revealed)}
                    aria-label={revealed ? "Hide password" : "Show password"}
                  >
                    {revealed ? <EyeOff /> : <Eye />}
                  </Button>
                </div>
              </div>
              {profile === "live" && (
                <label className="block font-medium">
                  Authenticator code
                  <Input
                    className="mt-2 h-11 font-mono"
                    name="otp"
                    autoComplete="one-time-code"
                    inputMode="numeric"
                    maxLength={6}
                    pattern="[0-9]{6}"
                    required
                  />
                </label>
              )}
              <Button disabled={pending} className="h-11 w-full">
                {pending ? "Signing in…" : "Sign in"}
                <ArrowRight />
              </Button>
            </form>
          )}
          <p className="flex items-start gap-2.5 border-t pt-5 text-[13px] leading-5 text-muted-foreground">
            <ShieldCheck aria-hidden className="mt-0.5 size-4 shrink-0" />
            Read-only access. Sign in to Interactive Brokers separately through
            Client Portal Gateway.
          </p>
        </div>
      </div>
    </main>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
