import type { ReactNode } from "react";
import { AlertTriangle, Check, X } from "lucide-react";
import { Badge } from "@/ui/badge";
import { Alert, AlertDescription } from "@/ui/alert";
import { Button } from "@/ui/button";
import type { Profile } from "@/api";
import { cn } from "@/utils";

export function Environment({ profile }: { profile: Profile }) {
  return (
    <Badge
      variant="outline"
      className={cn(
        "rounded-md px-2 font-mono font-semibold",
        profile === "paper"
          ? "bg-info/10 text-info border-info/30"
          : "text-destructive border-destructive/30 bg-destructive/10",
      )}
    >
      {profile.toUpperCase()}
    </Badge>
  );
}
export function Message({
  children,
  success,
  close,
}: {
  children: ReactNode;
  success?: boolean;
  close?: () => void;
}) {
  return (
    <Alert
      role={success ? "status" : "alert"}
      className={cn(
        "items-center gap-y-0 py-2",
        success
          ? "text-success border-success/30 bg-success/5"
          : "text-warning border-warning/30 bg-warning/5",
      )}
    >
      {success ? <Check /> : <AlertTriangle />}
      <AlertDescription className="flex items-center justify-between gap-2 text-current">
        <span className="wrap-anywhere">{children}</span>
        {close && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Dismiss"
            onClick={close}
          >
            <X />
          </Button>
        )}
      </AlertDescription>
    </Alert>
  );
}
export function timestamp(iso?: string | null) {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
    timeZoneName: "short",
  }).format(new Date(iso));
}
export function age(iso: string, now: Date) {
  const seconds = Math.max(
    0,
    Math.floor((now.getTime() - Date.parse(iso)) / 1000),
  );
  if (seconds < 60) return seconds + "s";
  if (seconds < 3600)
    return Math.floor(seconds / 60) + "m " + (seconds % 60) + "s";
  return Math.floor(seconds / 3600) + "h";
}

import {
  CircleCheck,
  CircleAlert,
  Clock3,
  CircleMinus,
  CircleX,
} from "lucide-react";

export function Status({ status }: { status: string }) {
  const normal = status.toLowerCase();
  const [Icon, tone] = [
    "passed",
    "pass_check",
    "accepted",
    "accept",
    "qualified",
    "protected",
    "ready",
    "filled",
    "active",
    "real-time",
    "streaming",
    "reconciled",
    "settled",
  ].includes(normal)
    ? ([CircleCheck, "text-success"] as const)
    : [
          "failed",
          "unprotected",
          "error",
          "rejected",
          "cancelled",
          "fail",
          "drift",
        ].includes(normal)
      ? ([CircleX, "text-destructive"] as const)
      : [
            "blocked",
            "expired",
            "unqualified",
            "inconclusive",
            "stale",
            "delayed",
            "gap",
            "unresolved",
          ].includes(normal)
        ? ([CircleAlert, "text-warning"] as const)
        : ["pending", "waiting", "running", "submitted"].includes(normal)
          ? ([Clock3, "text-info"] as const)
          : ([CircleMinus, "text-muted-foreground"] as const);
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 text-xs font-medium capitalize",
        tone,
      )}
    >
      <Icon className="size-3.5 shrink-0" aria-hidden />
      {normal.replaceAll("_", " ")}
    </span>
  );
}

export function Stats({ values }: { values: [string, ReactNode][] }) {
  return (
    <dl className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(min(9rem,100%),1fr))] gap-x-4 gap-y-3">
      {values.map(([label, value]) => (
        <div key={label}>
          <dt className="mb-1 text-xs text-muted-foreground">{label}</dt>
          <dd className="font-mono text-sm font-medium wrap-anywhere">
            {value ?? "—"}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function Loading({
  error,
  retry,
}: {
  error?: string;
  retry: () => void;
}) {
  if (error)
    return (
      <Message>
        {error}{" "}
        <Button variant="link" size="sm" onClick={retry}>
          Retry
        </Button>
      </Message>
    );
  return (
    <p role="status" className="text-muted-foreground">
      Loading…
    </p>
  );
}
