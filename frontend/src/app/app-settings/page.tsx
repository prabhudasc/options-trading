"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Bell,
  Check,
  Database,
  ExternalLink,
  Loader2,
  Mail,
  MailCheck,
  MailX,
  RefreshCw,
  RotateCcw,
  Send,
  Settings,
  ShieldAlert,
  ShieldCheck,
  TrendingUp,
  Trophy,
  Volume2,
} from "lucide-react";
import type { ConvexCallC1Variant, ConvexCallLiveConfig } from "@/types/market";
import {
  THREE_K_BALANCE_STORAGE_KEY,
  THREE_K_CHIME_STORAGE_KEY,
  THREE_K_MAX_CONCURRENT,
  THREE_K_MAX_DEPLOYED_USD,
  THREE_K_STARTING_CAPITAL,
  playThreeKChime,
} from "@/lib/threeKChallenge";
import { CHALLENGE_PROFILES } from "@/lib/challengeProfiles";
import { API_BASE, readApiError } from "@/lib/apiClient";

const FIVE_K_PROFILE = CHALLENGE_PROFILES["5K"];

const PUSH_PREF_KEY = "zero_dte_3k_challenge_push_v1";
const MAX_CONCURRENT_KEY = "zero_dte_3k_max_concurrent_v1";
const MAX_DEPLOYED_KEY = "zero_dte_3k_max_deployed_usd_v1";

interface EmailConfigData {
  gmail_configured: boolean;
  gmail_alert_scope: string;
  three_k_alerts_mail: boolean;
  five_k_alerts_mail: boolean;
  consolidated_alerts_mail: boolean;
  recipients_count: number;
  recipient_hint: string;
}

interface KillSwitchRow {
  desk_id: string;
  label: string;
  href: string;
  active: boolean;
  detail: string;
  rank_3k: number | null;
  rank_5k?: number | null;
}

interface KillSwitchesResponse {
  total: number;
  tripped_count: number;
  items: KillSwitchRow[];
}

interface BackfillLastResult {
  finished_at_iso?: string | null;
  downloaded?: string[];
  no_data_holidays?: string[];
  errors?: Record<string, string>;
  latest_cached_date?: string | null;
}

interface BackfillStatus {
  enabled?: boolean;
  running?: boolean;
  backfill_in_progress?: boolean;
  schedule_cst?: string;
  latest_cached_date?: string | null;
  pending_missing_dates?: string[];
  last_result?: BackfillLastResult | null;
}

function ToggleSwitch({
  checked,
  disabled,
  onChange,
  label,
}: {
  checked: boolean;
  disabled?: boolean;
  onChange: (next: boolean) => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border transition-colors disabled:opacity-50 ${
        checked
          ? "border-emerald-500/60 bg-emerald-500/30"
          : "border-slate-700 bg-slate-800/90"
      }`}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full transition-transform ${
          checked ? "translate-x-5 bg-emerald-400" : "translate-x-1 bg-slate-400"
        }`}
      />
    </button>
  );
}

export default function AppSettingsPage() {
  // 1. Email routing state
  const [emailCfg, setEmailCfg] = useState<EmailConfigData | null>(null);
  const [savingEmail, setSavingEmail] = useState(false);
  const [testingEmail, setTestingEmail] = useState(false);
  const [emailToast, setEmailToast] = useState<{ ok: boolean; text: string } | null>(null);

  // 1B. 1DTE Convex Call live alert gate config
  const [cc1Cfg, setCc1Cfg] = useState<ConvexCallLiveConfig | null>(null);
  const [savingCc1, setSavingCc1] = useState(false);
  const [cc1Toast, setCc1Toast] = useState<{ ok: boolean; text: string } | null>(null);

  // 2. Kill-switch center
  const [ksData, setKsData] = useState<KillSwitchesResponse | null>(null);
  const [resettingDesk, setResettingDesk] = useState<string | null>(null);

  // 3. 3K Challenge Guardrails (localStorage synced)
  const [balanceStr, setBalanceStr] = useState(String(THREE_K_STARTING_CAPITAL));
  const [maxConcStr, setMaxConcStr] = useState(String(THREE_K_MAX_CONCURRENT));
  const [maxDepStr, setMaxDepStr] = useState(String(THREE_K_MAX_DEPLOYED_USD));
  const [savedGuardrails, setSavedGuardrails] = useState(false);

  // 3B. 5K Challenge Guardrails (localStorage synced)
  const [balance5kStr, setBalance5kStr] = useState(String(FIVE_K_PROFILE.startingCapital));
  const [maxConc5kStr, setMaxConc5kStr] = useState(String(FIVE_K_PROFILE.maxConcurrent));
  const [maxDep5kStr, setMaxDep5kStr] = useState(String(FIVE_K_PROFILE.maxDeployedUsd));
  const [saved5kGuardrails, setSaved5kGuardrails] = useState(false);

  // 4. Audio & Push prefs
  const [chimeOn, setChimeOn] = useState(true);
  const [pushOn, setPushOn] = useState(false);

  // 5. EOD Backfill
  const [backfill, setBackfill] = useState<BackfillStatus | null>(null);
  const [runningBackfill, setRunningBackfill] = useState(false);
  const [backfillMsg, setBackfillMsg] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    try {
      const [eRes, cc1Res, kRes, bRes] = await Promise.all([
        fetch(`${API_BASE}/api/alerts/email-config`).catch(() => null),
        fetch(`${API_BASE}/api/convex-call-1dte/config`).catch(() => null),
        fetch(`${API_BASE}/api/system/kill-switches`).catch(() => null),
        fetch(`${API_BASE}/api/system/eod-backfill/status`).catch(() => null),
      ]);
      if (eRes && eRes.ok) setEmailCfg((await eRes.json()) as EmailConfigData);
      if (cc1Res && cc1Res.ok) setCc1Cfg((await cc1Res.json()) as ConvexCallLiveConfig);
      if (kRes && kRes.ok) setKsData((await kRes.json()) as KillSwitchesResponse);
      if (bRes && bRes.ok) setBackfill((await bRes.json()) as BackfillStatus);
    } catch {
      // Non-fatal
    }
  }, []);

  useEffect(() => {
    void loadAll();
    try {
      const b = window.localStorage.getItem(THREE_K_BALANCE_STORAGE_KEY);
      if (b) setBalanceStr(b);
      const mc = window.localStorage.getItem(MAX_CONCURRENT_KEY);
      if (mc) setMaxConcStr(mc);
      const md = window.localStorage.getItem(MAX_DEPLOYED_KEY);
      if (md) setMaxDepStr(md);
      const b5 = window.localStorage.getItem(FIVE_K_PROFILE.storageKeys.balance);
      if (b5) setBalance5kStr(b5);
      const mc5 = window.localStorage.getItem(FIVE_K_PROFILE.storageKeys.maxConcurrent);
      if (mc5) setMaxConc5kStr(mc5);
      const md5 = window.localStorage.getItem(FIVE_K_PROFILE.storageKeys.maxDeployed);
      if (md5) setMaxDep5kStr(md5);
      const ch = window.localStorage.getItem(THREE_K_CHIME_STORAGE_KEY);
      if (ch === "false") setChimeOn(false);
      const pu = window.localStorage.getItem(PUSH_PREF_KEY);
      if (pu === "true" && typeof Notification !== "undefined" && Notification.permission === "granted") {
        setPushOn(true);
      }
    } catch {
      // Ignore storage errors
    }
  }, [loadAll]);

  const updateEmailToggles = async (next3k: boolean, next5k: boolean, nextCons: boolean) => {
    setSavingEmail(true);
    setEmailToast(null);
    try {
      const res = await fetch(`${API_BASE}/api/alerts/email-config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          three_k_alerts_mail: next3k,
          five_k_alerts_mail: next5k,
          consolidated_alerts_mail: nextCons,
        }),
      });
      if (!res.ok) throw new Error(await readApiError(res, `HTTP ${res.status}`));
      const json = (await res.json()) as EmailConfigData;
      setEmailCfg(json);
      setEmailToast({ ok: true, text: `Saved: active email scope is ${json.gmail_alert_scope}` });
      window.setTimeout(() => setEmailToast(null), 4000);
    } catch (err) {
      setEmailToast({ ok: false, text: err instanceof Error ? err.message : "Failed to save email settings" });
    } finally {
      setSavingEmail(false);
    }
  };

  const updateCc1Config = async (patch: {
    preset?: "CRO_V3" | "LEGACY_BASELINE";
    c1_variant?: ConvexCallC1Variant;
    c1_ratio_gate?: boolean;
    c1_open_veto?: boolean;
    c1_ask_cap?: boolean;
    c2_sma50_gate?: boolean;
    no_concurrent?: boolean;
  }) => {
    setSavingCc1(true);
    setCc1Toast(null);
    try {
      const res = await fetch(`${API_BASE}/api/convex-call-1dte/config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!res.ok) throw new Error(await readApiError(res, `HTTP ${res.status}`));
      const json = (await res.json()) as ConvexCallLiveConfig;
      setCc1Cfg(json);
      const profLbl =
        json.profile === "CRO_V3"
          ? "CRO V3 Gates"
          : json.profile === "LEGACY_BASELINE"
            ? "Legacy Baseline"
            : "Custom Gates";
      setCc1Toast({ ok: true, text: `Saved: ${profLbl} active on next live tick` });
      window.setTimeout(() => setCc1Toast(null), 4000);
    } catch (err) {
      setCc1Toast({
        ok: false,
        text: err instanceof Error ? err.message : "Failed to save 1DTE Convex Call config",
      });
    } finally {
      setSavingCc1(false);
    }
  };

  const handleSendTestEmail = async () => {
    setTestingEmail(true);
    setEmailToast(null);
    try {
      const res = await fetch(`${API_BASE}/api/alerts/test-email`, { method: "POST" });
      if (!res.ok) throw new Error(await readApiError(res, `HTTP ${res.status}`));
      const json = (await res.json()) as { message?: string };
      setEmailToast({ ok: true, text: json.message || "Test email sent!" });
      window.setTimeout(() => setEmailToast(null), 5000);
    } catch (err) {
      setEmailToast({ ok: false, text: err instanceof Error ? err.message : "Test email failed" });
    } finally {
      setTestingEmail(false);
    }
  };

  const handleResetKs = async (deskId: string) => {
    setResettingDesk(deskId);
    try {
      const res = await fetch(`${API_BASE}/api/system/kill-switches/${encodeURIComponent(deskId)}/reset`, {
        method: "POST",
      });
      if (!res.ok) {
        throw new Error(await readApiError(res, `HTTP ${res.status}`));
      }
      await loadAll();
    } catch (err) {
      setEmailToast({
        ok: false,
        text: err instanceof Error ? err.message : `Failed to reset ${deskId} kill switch`,
      });
    } finally {
      setResettingDesk(null);
    }
  };

  const handleSaveGuardrails = () => {
    const bal = Math.max(0, Math.round(Number(balanceStr) || THREE_K_STARTING_CAPITAL));
    const mc = Math.max(1, Math.min(5, Math.round(Number(maxConcStr) || THREE_K_MAX_CONCURRENT)));
    const md = Math.max(500, Math.round(Number(maxDepStr) || THREE_K_MAX_DEPLOYED_USD));
    setBalanceStr(String(bal));
    setMaxConcStr(String(mc));
    setMaxDepStr(String(md));
    try {
      window.localStorage.setItem(THREE_K_BALANCE_STORAGE_KEY, String(bal));
      window.localStorage.setItem(MAX_CONCURRENT_KEY, String(mc));
      window.localStorage.setItem(MAX_DEPLOYED_KEY, String(md));
    } catch {
      // ignore
    }
    setSavedGuardrails(true);
    window.setTimeout(() => setSavedGuardrails(false), 2500);
  };

  const handleSave5kGuardrails = () => {
    const bal = Math.max(0, Math.round(Number(balance5kStr) || FIVE_K_PROFILE.startingCapital));
    const mc = Math.max(1, Math.min(5, Math.round(Number(maxConc5kStr) || FIVE_K_PROFILE.maxConcurrent)));
    const md = Math.max(500, Math.round(Number(maxDep5kStr) || FIVE_K_PROFILE.maxDeployedUsd));
    setBalance5kStr(String(bal));
    setMaxConc5kStr(String(mc));
    setMaxDep5kStr(String(md));
    try {
      window.localStorage.setItem(FIVE_K_PROFILE.storageKeys.balance, String(bal));
      window.localStorage.setItem(FIVE_K_PROFILE.storageKeys.maxConcurrent, String(mc));
      window.localStorage.setItem(FIVE_K_PROFILE.storageKeys.maxDeployed, String(md));
    } catch {
      // ignore
    }
    setSaved5kGuardrails(true);
    window.setTimeout(() => setSaved5kGuardrails(false), 2500);
  };

  const handleToggleChime = (next: boolean) => {
    setChimeOn(next);
    try {
      window.localStorage.setItem(THREE_K_CHIME_STORAGE_KEY, String(next));
    } catch {
      // ignore
    }
  };

  const handleTogglePush = async (next: boolean) => {
    if (!next) {
      setPushOn(false);
      try {
        window.localStorage.setItem(PUSH_PREF_KEY, "false");
      } catch {
        // ignore
      }
      return;
    }
    if (typeof Notification === "undefined") return;
    const perm = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
    const ok = perm === "granted";
    setPushOn(ok);
    try {
      window.localStorage.setItem(PUSH_PREF_KEY, String(ok));
    } catch {
      // ignore
    }
  };

  const handleRunBackfill = async () => {
    setRunningBackfill(true);
    setBackfillMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/system/eod-backfill/run`, { method: "POST" });
      if (!res.ok) throw new Error(await readApiError(res, `HTTP ${res.status}`));
      const json = (await res.json()) as BackfillLastResult;
      const errCount = json.errors ? Object.keys(json.errors).length : 0;
      const dlCount = Array.isArray(json.downloaded) ? json.downloaded.length : 0;
      if (errCount > 0) {
        const firstErr = Object.entries(json.errors || {})[0];
        setBackfillMsg(
          `Backfill finished with ${errCount} error(s) (${dlCount} downloaded): ${firstErr ? `${firstErr[0]}: ${firstErr[1]}` : ""}`
        );
      } else if (dlCount > 0) {
        setBackfillMsg(`Downloaded ${dlCount} missing session(s). Latest cached: ${json.latest_cached_date || "—"}`);
      } else {
        setBackfillMsg(`Cache already up to date (latest: ${json.latest_cached_date || "—"}).`);
      }
      await loadAll();
    } catch (err) {
      setBackfillMsg(err instanceof Error ? err.message : "Failed to trigger backfill");
    } finally {
      setRunningBackfill(false);
    }
  };

  const routingSummary = (() => {
    if (!emailCfg) return { label: "Loading...", cls: "border-slate-700 bg-slate-800/70 text-slate-300" };
    const k3 = Boolean(emailCfg.three_k_alerts_mail);
    const k5 = Boolean(emailCfg.five_k_alerts_mail);
    const cons = Boolean(emailCfg.consolidated_alerts_mail);
    if (k3 && cons) {
      return {
        label: "ALL DESKS (DEDUPED — 1 EMAIL PER ALERT)",
        cls: "border-emerald-500/50 bg-emerald-500/15 text-emerald-300",
      };
    }
    if (k3 && k5 && !cons) {
      return {
        label: "3K + 5K CHALLENGES (6 DESKS · DEDUPED)",
        cls: "border-emerald-500/50 bg-emerald-500/15 text-emerald-200",
      };
    }
    if (k5 && !k3 && !cons) {
      return {
        label: "5K CHALLENGE ONLY (P1 RANK #1–#5)",
        cls: "border-emerald-500/50 bg-emerald-500/15 text-emerald-200",
      };
    }
    if (k5 && cons && !k3) {
      return {
        label: "5K + CONSOLIDATED DESKS (DEDUPED)",
        cls: "border-sky-500/50 bg-sky-500/15 text-sky-200",
      };
    }
    if (k3 && !k5 && !cons) {
      return {
        label: "3K CHALLENGE ONLY (RANK #1–#5 · LAST 30M #4)",
        cls: "border-amber-500/50 bg-amber-500/15 text-amber-200",
      };
    }
    if (!k3 && !k5 && cons) {
      return {
        label: "CONSOLIDATED NON-3K DESKS ONLY (RANK #1–#5 MUTED)",
        cls: "border-sky-500/50 bg-sky-500/15 text-sky-200",
      };
    }
    return {
      label: "ALL GMAIL ALERTS PAUSED (OFF)",
      cls: "border-rose-500/50 bg-rose-500/15 text-rose-300",
    };
  })();

  return (
    <div className="min-h-screen bg-[#070b11] text-slate-100 p-4 md:p-6 space-y-5 max-w-6xl mx-auto">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
        <div>
          <div className="flex items-center gap-2.5">
            <Settings className="h-5 w-5 text-sky-400" />
            <h1 className="text-xl font-bold tracking-tight">Settings</h1>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            App-wide email alert routing, unified kill-switch controls, 3K &amp; 5K Challenge guardrails, notifications &amp; EOD data automation.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadAll()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh Status
        </button>
      </div>

      {/* Section 1: Gmail Alert Routing */}
      <section className="rounded-xl border border-slate-800 bg-[#0b111b] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {emailCfg?.three_k_alerts_mail ||
            emailCfg?.five_k_alerts_mail ||
            emailCfg?.consolidated_alerts_mail ? (
              <MailCheck className="h-4 w-4 text-emerald-400" />
            ) : (
              <MailX className="h-4 w-4 text-rose-400" />
            )}
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              Gmail Alert Routing &amp; Diagnostics
            </h2>
          </div>
          <span className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold tracking-wide ${routingSummary.cls}`}>
            {routingSummary.label}
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {/* Toggle 1: 3K Challenge Alerts Mail */}
          <div className="flex items-center justify-between gap-4 rounded-lg border border-slate-800 bg-[#070b11] p-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Trophy className="h-4 w-4 text-amber-400" />
                <span className="text-sm font-semibold text-white">3K Challenge Alerts Mail</span>
              </div>
              <p className="text-xs text-slate-400">
                Rank #1–#5 live desks (Vertical Desk, Midday Butterfly, Wall-Break, Last 30 Mins, Gamma-Flip).
              </p>
            </div>
            <ToggleSwitch
              label="Toggle 3K Challenge Alerts Mail"
              checked={Boolean(emailCfg?.three_k_alerts_mail)}
              disabled={savingEmail || !emailCfg}
              onChange={(next) =>
                void updateEmailToggles(
                  next,
                  Boolean(emailCfg?.five_k_alerts_mail),
                  Boolean(emailCfg?.consolidated_alerts_mail)
                )
              }
            />
          </div>

          {/* Toggle 2: 5K Challenge Alerts Mail */}
          <div className="flex items-center justify-between gap-4 rounded-lg border border-emerald-500/25 bg-[#070b11] p-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Trophy className="h-4 w-4 text-emerald-400" />
                <span className="text-sm font-semibold text-white">5K Challenge Alerts Mail</span>
              </div>
              <p className="text-xs text-slate-400">
                P1 Top-5 desks (Midday Butterfly, Long Strangles ME Full, Vertical Desk, Wall-Break, Last 30 Mins). Deduped with 3K/Consolidated.
              </p>
            </div>
            <ToggleSwitch
              label="Toggle 5K Challenge Alerts Mail"
              checked={Boolean(emailCfg?.five_k_alerts_mail)}
              disabled={savingEmail || !emailCfg}
              onChange={(next) =>
                void updateEmailToggles(
                  Boolean(emailCfg?.three_k_alerts_mail),
                  next,
                  Boolean(emailCfg?.consolidated_alerts_mail)
                )
              }
            />
          </div>

          {/* Toggle 3: Consolidated Alerts Mail */}
          <div className="flex items-center justify-between gap-4 rounded-lg border border-slate-800 bg-[#070b11] p-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Mail className="h-4 w-4 text-sky-400" />
                <span className="text-sm font-semibold text-white">Consolidated Alerts Mail</span>
              </div>
              <p className="text-xs text-slate-400">
                All other live Consolidated desks (ODF, Long OTM, IC, ME Strangles, Non-ME, BWB, Call Condor, Calendar, Post-MOC). Deduped when multiple switches are ON.
              </p>
            </div>
            <ToggleSwitch
              label="Toggle Consolidated Alerts Mail"
              checked={Boolean(emailCfg?.consolidated_alerts_mail)}
              disabled={savingEmail || !emailCfg}
              onChange={(next) =>
                void updateEmailToggles(
                  Boolean(emailCfg?.three_k_alerts_mail),
                  Boolean(emailCfg?.five_k_alerts_mail),
                  next
                )
              }
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/80 pt-3 text-xs">
          <div className="flex flex-wrap items-center gap-3 text-slate-400">
            <span>
              SMTP Status:{" "}
              <strong className={emailCfg?.gmail_configured ? "text-emerald-400" : "text-rose-400"}>
                {emailCfg?.gmail_configured ? "Configured" : "Not Configured"}
              </strong>
            </span>
            {emailCfg?.recipient_hint && (
              <span className="font-mono-num text-slate-300">
                Recipient: {emailCfg.recipient_hint}
                {emailCfg.recipients_count > 1 ? ` (+${emailCfg.recipients_count - 1})` : ""}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {emailToast && (
              <span className={`text-xs font-medium ${emailToast.ok ? "text-emerald-400" : "text-rose-400"}`}>
                {emailToast.text}
              </span>
            )}
            <button
              type="button"
              onClick={() => void handleSendTestEmail()}
              disabled={testingEmail || !emailCfg?.gmail_configured}
              className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/45 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-50"
            >
              {testingEmail ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
              Send Test Email
            </button>
          </div>
        </div>
      </section>

      {/* Section 2: 1DTE Convex Call Live Alert Configuration */}
      <section className="rounded-xl border border-slate-800 bg-[#0b111b] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <TrendingUp className="h-4 w-4 text-sky-400" />
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              1DTE Convex Call Live Alert Gates
            </h2>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold tracking-wide ${
                !cc1Cfg
                  ? "border-slate-700 bg-slate-800/70 text-slate-300"
                  : cc1Cfg.profile === "CRO_V3"
                    ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                    : cc1Cfg.profile === "LEGACY_BASELINE"
                      ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                      : "border-sky-500/50 bg-sky-500/15 text-sky-200"
              }`}
            >
              {!cc1Cfg
                ? "LOADING..."
                : cc1Cfg.profile === "CRO_V3"
                  ? "ACTIVE: CRO V3 GATES (RECOMMENDED)"
                  : cc1Cfg.profile === "LEGACY_BASELINE"
                    ? "ACTIVE: LEGACY BASELINE"
                    : "ACTIVE: CUSTOM MIX"}
            </span>
            <Link
              href="/convex-call-1dte"
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-300 hover:bg-slate-800"
            >
              Live Desk <ExternalLink className="h-3 w-3" />
            </Link>
          </div>
        </div>

        <p className="text-xs text-slate-400">
          Applies immediately on the next live tick across background Auto-Alerts,{" "}
          <code className="text-slate-300">/convex-call-1dte</code>, and Consolidated Alerts. Persisted across backend
          restarts; taken entries are always recorded for cooldown accuracy even if No Overlap is temporarily OFF.
        </p>

        {/* Preset & C1 Variant Row */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-[#070b11] p-3.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400 mr-1">Preset:</span>
            <button
              type="button"
              disabled={savingCc1 || !cc1Cfg}
              onClick={() => void updateCc1Config({ preset: "CRO_V3" })}
              className={`rounded-md border px-3 py-1.5 text-xs font-semibold transition disabled:opacity-50 ${
                cc1Cfg?.profile === "CRO_V3"
                  ? "border-emerald-500/60 bg-emerald-500/20 text-emerald-200"
                  : "border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800"
              }`}
            >
              CRO V3 Gates (Default · -$4.9K DD)
            </button>
            <button
              type="button"
              disabled={savingCc1 || !cc1Cfg}
              onClick={() => void updateCc1Config({ preset: "LEGACY_BASELINE" })}
              className={`rounded-md border px-3 py-1.5 text-xs font-semibold transition disabled:opacity-50 ${
                cc1Cfg?.profile === "LEGACY_BASELINE"
                  ? "border-amber-500/60 bg-amber-500/20 text-amber-200"
                  : "border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800"
              }`}
            >
              Legacy Baseline (-$14.0K DD)
            </button>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">C1 Exit Mode:</span>
            <div className="inline-flex rounded-md border border-slate-700 bg-slate-950 p-0.5 text-xs">
              <button
                type="button"
                disabled={savingCc1 || !cc1Cfg}
                onClick={() => void updateCc1Config({ c1_variant: "CORE_25D_0930" })}
                className={`rounded px-2.5 py-1 font-medium transition disabled:opacity-50 ${
                  cc1Cfg?.c1_variant === "CORE_25D_0930"
                    ? "bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                25Δ Core (09:30)
              </button>
              <button
                type="button"
                disabled={savingCc1 || !cc1Cfg}
                onClick={() => void updateCc1Config({ c1_variant: "FREEROLL_35D" })}
                className={`rounded px-2.5 py-1 font-medium transition disabled:opacity-50 ${
                  cc1Cfg?.c1_variant === "FREEROLL_35D"
                    ? "bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                35Δ Free-Roll
              </button>
            </div>
          </div>
        </div>

        {/* 5 Individual Gate Toggles */}
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
          {(
            [
              {
                key: "c1_ratio_gate" as const,
                title: "C1 VIX1D/VIX ≥ 1.08",
                desc: "Scale-invariant inversion depth floor; rejects shallow quote jitter (<1.08x).",
                checked: Boolean(cc1Cfg?.c1_ratio_gate),
              },
              {
                key: "c1_open_veto" as const,
                title: "C1 Open→14:45 > -1%",
                desc: "Intraday liquidation veto (fail-closed if 08:30 open is missing).",
                checked: Boolean(cc1Cfg?.c1_open_veto),
              },
              {
                key: "c1_ask_cap" as const,
                title: "C1 Ask ≤ $2.5K",
                desc: "Hard panic-IV ticket cap on SPX (≤$250 XSP) for both 25Δ & 35Δ variants.",
                checked: Boolean(cc1Cfg?.c1_ask_cap),
              },
              {
                key: "c2_sma50_gate" as const,
                title: "C2 Spot ≥ SMA50",
                desc: "Causal prior-50-session uptrend filter (fail-closed if <50 cached sessions).",
                checked: Boolean(cc1Cfg?.c2_sma50_gate),
              },
              {
                key: "no_concurrent" as const,
                title: "No Overlap / Cooldown",
                desc: "Blocks simultaneous C1+C2 overnight exposure and enforces 1-session cooldown.",
                checked: Boolean(cc1Cfg?.no_concurrent),
              },
            ]
          ).map((g) => (
            <div
              key={g.key}
              className="flex items-center justify-between gap-3 rounded-lg border border-slate-800 bg-[#070b11] p-3.5"
            >
              <div className="space-y-0.5">
                <div className="text-xs font-semibold text-white">{g.title}</div>
                <p className="text-[11px] text-slate-400 leading-snug">{g.desc}</p>
              </div>
              <ToggleSwitch
                label={`Toggle ${g.title}`}
                checked={g.checked}
                disabled={savingCc1 || !cc1Cfg}
                onChange={(next) => void updateCc1Config({ [g.key]: next })}
              />
            </div>
          ))}
        </div>

        {cc1Toast && (
          <div className={`text-xs font-medium ${cc1Toast.ok ? "text-emerald-400" : "text-rose-400"}`}>
            {cc1Toast.text}
          </div>
        )}
      </section>

      {/* Section 3: Unified Kill-Switch Control Center */}
      <section className="rounded-xl border border-slate-800 bg-[#0b111b] p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {(ksData?.tripped_count ?? 0) > 0 ? (
              <ShieldAlert className="h-4 w-4 text-rose-400" />
            ) : (
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
            )}
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              Unified Kill-Switch Control Center
            </h2>
          </div>
          <span className="font-mono-num text-xs text-slate-400">
            {ksData ? `${ksData.tripped_count} tripped / ${ksData.total} monitored desks` : "Loading..."}
          </span>
        </div>

        {ksData && (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[10px] font-bold uppercase tracking-wider text-slate-500">
                  <th className="py-2 pr-3">Desk</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">Rolling Metrics / Reason</th>
                  <th className="py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {ksData.items.map((row) => (
                  <tr key={row.desk_id} className="hover:bg-slate-800/30">
                    <td className="py-2.5 pr-3 font-semibold text-slate-200 whitespace-nowrap">
                      <div className="inline-flex items-center gap-1.5">
                        {row.rank_3k !== null && (
                          <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-bold text-amber-200">
                            3K #{row.rank_3k}
                          </span>
                        )}
                        {row.rank_5k !== null && row.rank_5k !== undefined && (
                          <span className="rounded border border-emerald-500/45 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-200">
                            5K #{row.rank_5k}
                          </span>
                        )}
                        <span>{row.label}</span>
                      </div>
                    </td>
                    <td className="py-2.5 pr-3 whitespace-nowrap">
                      <span
                        className={`inline-flex rounded border px-2 py-0.5 text-[10px] font-bold ${
                          row.active
                            ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
                            : "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                        }`}
                      >
                        {row.active ? "TRIPPED" : "OK"}
                      </span>
                    </td>
                    <td className="py-2.5 pr-3 font-mono-num text-slate-400">{row.detail}</td>
                    <td className="py-2.5 text-right whitespace-nowrap">
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => void handleResetKs(row.desk_id)}
                          disabled={resettingDesk === row.desk_id}
                          className="inline-flex items-center gap-1 rounded border border-slate-700 bg-[#070b11] px-2 py-1 text-[11px] font-semibold text-slate-300 hover:border-amber-500/50 hover:text-amber-200 disabled:opacity-50"
                        >
                          <RotateCcw className="h-3 w-3" /> Reset
                        </button>
                        <Link
                          href={row.href}
                          className="rounded border border-slate-700 bg-[#070b11] p-1 text-slate-400 hover:text-sky-300"
                          title={`Open ${row.label}`}
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </Link>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Section 3 & 4: 3K & 5K Guardrails + Audio/Push */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="rounded-xl border border-slate-800 bg-[#0b111b] p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Trophy className="h-4 w-4 text-amber-400" />
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              3K Challenge Account &amp; Risk Guardrails
            </h2>
          </div>
          <div className="grid grid-cols-3 gap-2.5 text-xs">
            <label className="space-y-1">
              <span className="text-[11px] text-slate-400 block">Challenge Balance ($)</span>
              <input
                type="number"
                value={balanceStr}
                onChange={(e) => setBalanceStr(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-slate-400 block">Max Concurrent</span>
              <input
                type="number"
                value={maxConcStr}
                onChange={(e) => setMaxConcStr(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-slate-400 block">Max Deployed ($)</span>
              <input
                type="number"
                value={maxDepStr}
                onChange={(e) => setMaxDepStr(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
              />
            </label>
          </div>
          <div className="flex items-center justify-between pt-1">
            <button
              type="button"
              onClick={() => {
                setBalanceStr(String(THREE_K_STARTING_CAPITAL));
                setMaxConcStr(String(THREE_K_MAX_CONCURRENT));
                setMaxDepStr(String(THREE_K_MAX_DEPLOYED_USD));
              }}
              className="text-xs text-slate-400 hover:text-slate-200 underline"
            >
              Restore Defaults ($3,000 / 2 / $1,800)
            </button>
            <button
              type="button"
              onClick={handleSaveGuardrails}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/50 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-200 hover:bg-amber-500/25"
            >
              {savedGuardrails ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : null}
              {savedGuardrails ? "Saved" : "Save Guardrails"}
            </button>
          </div>
        </section>

        <section className="rounded-xl border border-emerald-500/25 bg-[#0b111b] p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Trophy className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              5K Challenge Account &amp; Risk Guardrails
            </h2>
          </div>
          <div className="grid grid-cols-3 gap-2.5 text-xs">
            <label className="space-y-1">
              <span className="text-[11px] text-slate-400 block">Challenge Balance ($)</span>
              <input
                type="number"
                value={balance5kStr}
                onChange={(e) => setBalance5kStr(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-slate-400 block">Max Concurrent</span>
              <input
                type="number"
                value={maxConc5kStr}
                onChange={(e) => setMaxConc5kStr(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-slate-400 block">Max Deployed ($)</span>
              <input
                type="number"
                value={maxDep5kStr}
                onChange={(e) => setMaxDep5kStr(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-[#070b11] px-2.5 py-1.5 font-mono-num text-white"
              />
            </label>
          </div>
          <div className="flex items-center justify-between pt-1">
            <button
              type="button"
              onClick={() => {
                setBalance5kStr(String(FIVE_K_PROFILE.startingCapital));
                setMaxConc5kStr(String(FIVE_K_PROFILE.maxConcurrent));
                setMaxDep5kStr(String(FIVE_K_PROFILE.maxDeployedUsd));
              }}
              className="text-xs text-slate-400 hover:text-slate-200 underline"
            >
              Restore Defaults ($5,000 / 3 / $3,000)
            </button>
            <button
              type="button"
              onClick={handleSave5kGuardrails}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/50 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/25"
            >
              {saved5kGuardrails ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : null}
              {saved5kGuardrails ? "Saved" : "Save 5K Guardrails"}
            </button>
          </div>
        </section>
      </div>

      {/* Audio & Push Notifications */}
      <section className="rounded-xl border border-slate-800 bg-[#0b111b] p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Bell className="h-4 w-4 text-sky-400" />
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              Audio Chime &amp; Browser Push Notifications
            </h2>
          </div>
          <div className="space-y-2.5">
            <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-[#070b11] px-3.5 py-2.5">
              <div className="flex items-center gap-2 text-xs">
                <Volume2 className="h-4 w-4 text-amber-400" />
                <div>
                  <div className="font-semibold text-slate-200">Live Alert Audio Chime</div>
                  <div className="text-[11px] text-slate-500">Plays a 3-note chime when a live alert fires</div>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => playThreeKChime()}
                  className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-medium text-slate-300 hover:text-white"
                >
                  Test
                </button>
                <ToggleSwitch label="Toggle Audio Chime" checked={chimeOn} onChange={handleToggleChime} />
              </div>
            </div>
            <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-[#070b11] px-3.5 py-2.5">
              <div className="flex items-center gap-2 text-xs">
                <Bell className="h-4 w-4 text-sky-400" />
                <div>
                  <div className="font-semibold text-slate-200">Browser Push Notifications</div>
                  <div className="text-[11px] text-slate-500">Desktop OS alert popup even when tab is minimized</div>
                </div>
              </div>
              <ToggleSwitch label="Toggle Browser Push" checked={pushOn} onChange={(n) => void handleTogglePush(n)} />
            </div>
          </div>
        </section>

      {/* Section 5: EOD ThetaData Auto-Backfill */}
      <section className="rounded-xl border border-slate-800 bg-[#0b111b] p-5 flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-bold uppercase tracking-wider text-white">
              EOD ThetaData Auto-Backfill
            </h2>
          </div>
          <div className="text-xs text-slate-400 font-mono-num">
            {backfill
              ? `Scheduler: ${backfill.enabled ? "ACTIVE" : "DISABLED"}${
                  backfill.schedule_cst ? ` (${backfill.schedule_cst})` : ""
                } · Latest Cached: ${backfill.latest_cached_date || "—"} · Pending: ${
                  backfill.pending_missing_dates?.length ?? 0
                }${backfill.last_result?.finished_at_iso ? ` · Last Run: ${backfill.last_result.finished_at_iso}` : ""}`
              : "Checking EOD backfill scheduler..."}
          </div>
          {backfillMsg && <div className="text-xs text-emerald-300">{backfillMsg}</div>}
        </div>
        <button
          type="button"
          onClick={() => void handleRunBackfill()}
          disabled={runningBackfill || Boolean(backfill?.backfill_in_progress)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/45 bg-emerald-500/15 px-3.5 py-2 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
        >
          {runningBackfill ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Database className="h-3.5 w-3.5" />}
          Run Backfill Now
        </button>
      </section>
    </div>
  );
}
