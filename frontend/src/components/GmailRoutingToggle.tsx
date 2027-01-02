"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Check, Loader2, Mail, MailX, Send, Settings } from "lucide-react";
import { API_BASE, readApiError } from "@/lib/apiClient";

export type GmailAlertScope =
  | "THREE_K_CHALLENGE"
  | "FIVE_K_CHALLENGE"
  | "CONSOLIDATED_NON_3K"
  | "ALL"
  | "OFF"
  | "LAST_30_MINS"
  | "ENTRIES_ONLY";

interface EmailConfigResponse {
  gmail_configured: boolean;
  gmail_alert_scope: GmailAlertScope;
  three_k_alerts_mail?: boolean;
  five_k_alerts_mail?: boolean;
  consolidated_alerts_mail?: boolean;
  recipients_count: number;
  recipient_hint: string;
}

interface GmailRoutingToggleProps {
  variant?: "full" | "compact";
  challengeProfile?: "3K" | "5K";
}

type SelectableScope =
  | "THREE_K_CHALLENGE"
  | "FIVE_K_CHALLENGE"
  | "CONSOLIDATED_NON_3K"
  | "ALL"
  | "OFF";

const THREE_K_OPTIONS: Array<{
  value: SelectableScope;
  label: string;
  activeCls: string;
  title: string;
}> = [
  {
    value: "THREE_K_CHALLENGE",
    label: "3K Only",
    activeCls: "border-amber-500/60 bg-amber-500/20 text-amber-200",
    title: "3K Alerts Mail ON / 5K & Consolidated OFF — emails ONLY 3K Rank #1–#5",
  },
  {
    value: "FIVE_K_CHALLENGE",
    label: "5K Only",
    activeCls: "border-emerald-500/60 bg-emerald-500/20 text-emerald-200",
    title: "5K Alerts Mail ON / 3K & Consolidated OFF — emails ONLY 5K P1 Rank #1–#5",
  },
  {
    value: "CONSOLIDATED_NON_3K",
    label: "Non-3K",
    activeCls: "border-sky-500/60 bg-sky-500/20 text-sky-200",
    title: "3K & 5K Mail OFF / Consolidated Mail ON — emails non-3K desks only",
  },
  {
    value: "ALL",
    label: "All Desks",
    activeCls: "border-emerald-500/50 bg-emerald-500/15 text-emerald-200",
    title: "Emails all live desks (deduped, 1 email per alert)",
  },
  {
    value: "OFF",
    label: "Email Off",
    activeCls: "border-rose-500/50 bg-rose-500/15 text-rose-200",
    title: "Pauses all outbound Gmail alert emails",
  },
];

export function GmailRoutingToggle({
  variant = "full",
  challengeProfile = "3K",
}: GmailRoutingToggleProps) {
  const [config, setConfig] = useState<EmailConfigResponse | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const scopeOptions =
    challengeProfile === "5K"
      ? [
          THREE_K_OPTIONS[1],
          THREE_K_OPTIONS[0],
          THREE_K_OPTIONS[3],
          THREE_K_OPTIONS[4],
        ]
      : THREE_K_OPTIONS;

  const loadConfig = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/alerts/email-config`);
      if (!res.ok) return;
      const json = (await res.json()) as EmailConfigResponse;
      setConfig(json);
    } catch {
      // Non-fatal
    }
  }, []);

  useEffect(() => {
    void loadConfig();
  }, [loadConfig]);

  const feedbackTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showFeedback = useCallback((fb: { ok: boolean; text: string }, ms = 4000) => {
    if (feedbackTimerRef.current) clearTimeout(feedbackTimerRef.current);
    setFeedback(fb);
    feedbackTimerRef.current = setTimeout(() => {
      setFeedback(null);
      feedbackTimerRef.current = null;
    }, ms);
  }, []);

  useEffect(() => {
    return () => {
      if (feedbackTimerRef.current) clearTimeout(feedbackTimerRef.current);
    };
  }, []);

  const currentScope = config?.gmail_alert_scope ?? null;
  const both3kAnd5k =
    Boolean(config?.three_k_alerts_mail) &&
    Boolean(config?.five_k_alerts_mail) &&
    !config?.consolidated_alerts_mail;
  const fiveKWithCons =
    Boolean(config?.five_k_alerts_mail) &&
    Boolean(config?.consolidated_alerts_mail) &&
    !config?.three_k_alerts_mail;
  const gmailReady = config?.gmail_configured ?? false;

  const handleSetScope = async (nextScope: SelectableScope) => {
    if (saving || !config || (!both3kAnd5k && !fiveKWithCons && config.gmail_alert_scope === nextScope)) return;
    setSaving(true);
    setFeedback(null);
    try {
      const res = await fetch(`${API_BASE}/api/alerts/email-config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ gmail_alert_scope: nextScope }),
      });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      const json = (await res.json()) as EmailConfigResponse;
      setConfig(json);
      showFeedback(
        {
          ok: true,
          text:
            nextScope === "THREE_K_CHALLENGE"
              ? "Gmail routed to 3K Challenge (Rank #1–#6) ONLY."
              : nextScope === "FIVE_K_CHALLENGE"
              ? "Gmail routed to 5K Challenge (P1 Rank #1–#6) ONLY."
              : nextScope === "CONSOLIDATED_NON_3K"
              ? "Gmail routed to Non-3K Consolidated desks ONLY."
              : nextScope === "ALL"
              ? "Gmail routed to All Live Desks."
              : "Gmail alert emails paused.",
        },
        4000
      );
    } catch (err) {
      setFeedback({
        ok: false,
        text: err instanceof Error ? err.message : "Failed to update email routing",
      });
    } finally {
      setSaving(false);
    }
  };

  const handleSendTest = async () => {
    if (testing) return;
    setTesting(true);
    setFeedback(null);
    try {
      const res = await fetch(`${API_BASE}/api/alerts/test-email`, { method: "POST" });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      const json = (await res.json()) as { ok?: boolean; message?: string };
      showFeedback({ ok: true, text: json.message || "Test email sent." }, 5000);
    } catch (err) {
      setFeedback({
        ok: false,
        text: err instanceof Error ? err.message : "Failed to send test email",
      });
    } finally {
      setTesting(false);
    }
  };

  if (variant === "compact") {
    return (
      <div className="inline-flex flex-wrap items-center gap-1.5 rounded-md border border-slate-800 bg-[#0b111b] px-2.5 py-1 text-[11px]">
        {currentScope === "OFF" ? (
          <MailX className="h-3.5 w-3.5 text-rose-400" />
        ) : (
          <Mail
            className={`h-3.5 w-3.5 ${
              currentScope === "THREE_K_CHALLENGE" ? "text-amber-400" : "text-emerald-400"
            }`}
          />
        )}
        <span className="text-slate-400 font-semibold">Gmail:</span>
        {scopeOptions.map((opt) => {
          const isActive = Boolean(config) && !both3kAnd5k && !fiveKWithCons && currentScope === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              disabled={saving || !config}
              onClick={() => void handleSetScope(opt.value)}
              title={opt.title}
              className={`rounded border px-1.5 py-0.5 text-[10px] font-bold transition-colors ${
                isActive
                  ? opt.activeCls
                  : "border-slate-800 bg-[#060a10] text-slate-500 hover:text-slate-200"
              }`}
            >
              {opt.label}
            </button>
          );
        })}
        {both3kAnd5k && (
          <span className="text-[10px] text-emerald-300/90 hidden sm:inline">
            (3K + 5K deduped)
          </span>
        )}
        {!both3kAnd5k && currentScope === "THREE_K_CHALLENGE" && (
          <span className="text-[10px] text-amber-300/90 hidden sm:inline">
            (Non-3K desks muted)
          </span>
        )}
        {currentScope === "FIVE_K_CHALLENGE" && (
          <span className="text-[10px] text-emerald-300/90 hidden sm:inline">
            (Non-5K desks muted)
          </span>
        )}
        <Link
          href="/app-settings"
          title="Open Settings"
          className="ml-0.5 rounded border border-slate-800 bg-[#060a10] p-1 text-slate-400 hover:border-sky-500/40 hover:text-sky-300"
        >
          <Settings className="h-3 w-3" />
        </Link>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-1.5 font-semibold text-slate-200">
          {currentScope === "OFF" ? (
            <MailX className="h-4 w-4 text-rose-400" />
          ) : (
            <Mail
              className={`h-4 w-4 ${
                challengeProfile === "5K" ? "text-emerald-400" : "text-amber-400"
              }`}
            />
          )}
          <span>Gmail Alert Routing:</span>
        </div>

        <div className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-[#060a10] p-0.5">
          {scopeOptions.map((opt) => {
            const isActive = !both3kAnd5k && currentScope === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                disabled={saving}
                onClick={() => void handleSetScope(opt.value)}
                title={opt.title}
                className={`rounded border px-2.5 py-1 text-[11px] font-bold transition-colors ${
                  isActive
                    ? opt.activeCls
                    : "border-transparent text-slate-400 hover:text-white"
                }`}
              >
                {opt.label}
              </button>
            );
          })}
        </div>

        <span className="text-[11px] text-slate-400">
          {!gmailReady
            ? "SMTP not configured in backend/.env"
            : both3kAnd5k
            ? `3K + 5K Challenge desks active (deduped 1 email/alert) · ${config?.recipient_hint}`
            : currentScope === "FIVE_K_CHALLENGE"
            ? `5K P1 Rank #1–#5 Entries + Exits only (Fly, ME Strangle Full, Vertical, Wall-Break, Last 30m) · ${config?.recipient_hint}`
            : currentScope === "THREE_K_CHALLENGE"
            ? `3K Rank #1–#5 Entries + Exits only (other desks muted) · ${config?.recipient_hint}`
            : currentScope === "CONSOLIDATED_NON_3K"
            ? `Non-3K Consolidated desks only (Rank #1–#5 muted) · ${config?.recipient_hint}`
            : currentScope === "ALL"
            ? `All live desks emailing (deduped) · ${config?.recipient_hint}`
            : "All live Gmail alerts paused"}
        </span>
      </div>

      <div className="flex items-center gap-2">
        <Link
          href="/app-settings"
          title="Manage all email, kill-switch & app settings"
          className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#060a10] px-2 py-1 text-[11px] font-semibold text-slate-300 hover:border-sky-500/40 hover:text-sky-200"
        >
          <Settings className="h-3 w-3" />
          Settings
        </Link>
        {feedback && (
          <span
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-semibold ${
              feedback.ok
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                : "border-rose-500/40 bg-rose-500/15 text-rose-300"
            }`}
          >
            {feedback.ok && <Check className="h-3 w-3" />}
            {feedback.text}
          </span>
        )}
        <button
          type="button"
          disabled={testing || !gmailReady}
          onClick={() => void handleSendTest()}
          title={
            gmailReady
              ? "Send a live test email to verify Gmail SMTP delivery"
              : "Configure GMAIL_SMTP_USER and GMAIL_APP_PASSWORD in backend/.env first"
          }
          className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] font-bold text-amber-200 hover:bg-amber-500/20 disabled:opacity-45 disabled:cursor-not-allowed transition-colors"
        >
          {testing ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <Send className="h-3 w-3" />
          )}
          Send Test Email
        </button>
      </div>
    </div>
  );
}
