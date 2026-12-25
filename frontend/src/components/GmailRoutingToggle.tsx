"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, Loader2, Mail, MailX, Send } from "lucide-react";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type GmailAlertScope =
  | "THREE_K_CHALLENGE"
  | "ALL"
  | "OFF"
  | "LAST_30_MINS"
  | "ENTRIES_ONLY";

interface EmailConfigResponse {
  gmail_configured: boolean;
  gmail_alert_scope: GmailAlertScope;
  recipients_count: number;
  recipient_hint: string;
}

interface GmailRoutingToggleProps {
  variant?: "full" | "compact";
}

const SCOPE_OPTIONS: Array<{
  value: "THREE_K_CHALLENGE" | "ALL" | "OFF";
  label: string;
  activeCls: string;
  title: string;
}> = [
  {
    value: "THREE_K_CHALLENGE",
    label: "3K Only",
    activeCls: "border-amber-500/60 bg-amber-500/20 text-amber-200",
    title: "Email ONLY Rank #1–#5 (3K Challenge Live, including ME BONUS 14:45 only; mutes all other 11 desks)",
  },
  {
    value: "ALL",
    label: "All Desks",
    activeCls: "border-emerald-500/50 bg-emerald-500/15 text-emerald-200",
    title: "Email all live Consolidated Alerts desks",
  },
  {
    value: "OFF",
    label: "Email Off",
    activeCls: "border-rose-500/50 bg-rose-500/15 text-rose-200",
    title: "Pause all outbound Gmail alert emails",
  },
];

export function GmailRoutingToggle({ variant = "full" }: GmailRoutingToggleProps) {
  const [config, setConfig] = useState<EmailConfigResponse | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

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

  const handleSetScope = async (nextScope: "THREE_K_CHALLENGE" | "ALL" | "OFF") => {
    if (saving || config?.gmail_alert_scope === nextScope) return;
    setSaving(true);
    setFeedback(null);
    try {
      const res = await fetch(`${API_BASE}/api/alerts/email-config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ gmail_alert_scope: nextScope }),
      });
      const json = (await res.json()) as EmailConfigResponse & { detail?: string };
      if (!res.ok) {
        throw new Error(json.detail || `HTTP ${res.status}`);
      }
      setConfig(json);
      setFeedback({
        ok: true,
        text:
          nextScope === "THREE_K_CHALLENGE"
            ? "Gmail routed to 3K Challenge (Rank #1–#5) ONLY."
            : nextScope === "ALL"
            ? "Gmail routed to All Live Desks."
            : "Gmail alert emails paused.",
      });
      window.setTimeout(() => setFeedback(null), 4000);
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
      const json = (await res.json()) as { ok?: boolean; message?: string; detail?: string };
      if (!res.ok) {
        throw new Error(json.detail || `HTTP ${res.status}`);
      }
      setFeedback({ ok: true, text: json.message || "Test email sent." });
      window.setTimeout(() => setFeedback(null), 5000);
    } catch (err) {
      setFeedback({
        ok: false,
        text: err instanceof Error ? err.message : "Failed to send test email",
      });
    } finally {
      setTesting(false);
    }
  };

  const currentScope = config?.gmail_alert_scope ?? "THREE_K_CHALLENGE";
  const gmailReady = config?.gmail_configured ?? false;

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
        {SCOPE_OPTIONS.map((opt) => {
          const isActive = currentScope === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              disabled={saving}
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
        {currentScope === "THREE_K_CHALLENGE" && (
          <span className="text-[10px] text-amber-300/90 hidden sm:inline">
            (Non-3K desks muted)
          </span>
        )}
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
            <Mail className="h-4 w-4 text-amber-400" />
          )}
          <span>Gmail Alert Routing:</span>
        </div>

        <div className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-[#060a10] p-0.5">
          {SCOPE_OPTIONS.map((opt) => {
            const isActive = currentScope === opt.value;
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
            : currentScope === "THREE_K_CHALLENGE"
            ? `Rank #1–#5 Entries + Exits only (11 other desks & 10:30 ME muted) · ${config?.recipient_hint}`
            : currentScope === "ALL"
            ? `All live desks emailing · ${config?.recipient_hint}`
            : "All live Gmail alerts paused"}
        </span>
      </div>

      <div className="flex items-center gap-2">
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
