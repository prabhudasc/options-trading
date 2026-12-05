"use client";

import { useState } from "react";
import { Database, Mail, Radio, RefreshCw, Send, Server, Sliders } from "lucide-react";
import { useMarketStreamContext } from "@/context/MarketStreamContext";
import type { MockScenario } from "@/types/market";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const SCENARIO_CARDS: { id: MockScenario; title: string; description: string }[] = [
  {
    id: "AUTO",
    title: "Auto Mean-Reversion Walk",
    description: "Realistic mean-reverting SPX/SPY random walk in positive gamma contango.",
  },
  {
    id: "MEAN_REVERSION",
    title: "Forced MEAN_REVERSION",
    description: "Strong positive dealer Net GEX with VIX1D < VIX contango for credit spread alerts.",
  },
  {
    id: "TREND_VOLATILE",
    title: "Forced TREND_VOLATILE",
    description: "Negative Net GEX + VIX1D > VIX backwardation — engages Hard Circuit Breaker.",
  },
  {
    id: "OPENING_LOCKOUT",
    title: "08:30–09:00 AM CST Lockout",
    description: "Simulates opening volatility window at 08:42 AM CST — blocks all credit spreads.",
  },
  {
    id: "BLACKOUT",
    title: "Macro FOMC Blackout",
    description: "Simulates active FOMC macro event blackout window — engages No-Trade Lock.",
  },
];

export default function SystemFeedsPage() {
  const { health, status, engineConfig, switchMockScenario, refreshStaticData } =
    useMarketStreamContext();
  const [testingEmail, setTestingEmail] = useState(false);
  const [emailResult, setEmailResult] = useState<{ ok: boolean; message: string } | null>(null);

  const handleSendTestEmail = async () => {
    setTestingEmail(true);
    setEmailResult(null);
    try {
      const res = await fetch(`${API_BASE}/api/alerts/test-email`, { method: "POST" });
      const data = (await res.json()) as { ok?: boolean; message?: string; detail?: string };
      if (!res.ok) {
        setEmailResult({ ok: false, message: data.detail || `HTTP ${res.status}` });
      } else {
        setEmailResult({ ok: true, message: data.message || "Test email sent!" });
      }
    } catch (err) {
      setEmailResult({
        ok: false,
        message: err instanceof Error ? err.message : "Failed to reach backend.",
      });
    } finally {
      setTestingEmail(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-bold tracking-wider text-white uppercase">
            System Telemetry &amp; Data Feeds
          </h1>
          <p className="text-xs text-slate-400">
            Backend ingestion status, WebSocket fan-out diagnostics, webhook readiness, and mock scenario simulator
          </p>
        </div>
        <button
          onClick={refreshStaticData}
          className="inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-[#0b111b] px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800 transition-colors"
        >
          <RefreshCw className="h-3.5 w-3.5 text-sky-400" />
          Refresh Config
        </button>
      </div>

      {/* Infrastructure Cards */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>Ingestion Feed</span>
            <Radio className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="font-mono-num mt-2 text-lg font-bold text-white">
            {health?.mock_mode ? "MOCK REPLAY" : "THETADATA V3 DIRECT"}
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            Cadence:{" "}
            {engineConfig
              ? `${
                  health?.mock_mode
                    ? engineConfig.mock_tick_interval_seconds
                    : engineConfig.poll_interval_seconds
                }s`
              : "--"}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>WebSocket Stream</span>
            <Server className="h-4 w-4 text-sky-400" />
          </div>
          <div
            className={`font-mono-num mt-2 text-lg font-bold uppercase ${
              status === "connected" ? "text-emerald-400" : "text-amber-400"
            }`}
          >
            {status}
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            Active Hub Clients: {health?.ws_clients ?? 0}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>Persistence &amp; Engine</span>
            <Database className="h-4 w-4 text-sky-400" />
          </div>
          <div className="font-mono-num mt-2 text-lg font-bold text-white">
            Polars + SQLite WAL
          </div>
          <div className="font-mono-num mt-1 text-[11px] text-slate-400">
            Tickers: {health?.tickers.join(", ") ?? "SPX, SPY"}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800/90 bg-[#0b111b] p-4 space-y-2.5">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-400 uppercase">
            <span>Alert Channels</span>
            <Send className="h-4 w-4 text-amber-400" />
          </div>
          <div className="space-y-1 font-mono-num text-xs">
            <div className="flex justify-between">
              <span className="text-slate-400">Gmail:</span>
              <span
                className={
                  engineConfig?.gmail_configured ? "text-emerald-400 font-bold" : "text-slate-500"
                }
              >
                {engineConfig?.gmail_configured
                  ? `CONFIGURED (${engineConfig.gmail_alert_scope ?? "ALL"})`
                  : "UNSET (.env)"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">Discord:</span>
              <span
                className={
                  engineConfig?.discord_configured ? "text-emerald-400 font-bold" : "text-slate-500"
                }
              >
                {engineConfig?.discord_configured ? "CONFIGURED" : "UNSET (.env)"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">Telegram:</span>
              <span
                className={
                  engineConfig?.telegram_configured ? "text-emerald-400 font-bold" : "text-slate-500"
                }
              >
                {engineConfig?.telegram_configured ? "CONFIGURED" : "UNSET (.env)"}
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={() => void handleSendTestEmail()}
            disabled={testingEmail}
            className="w-full inline-flex items-center justify-center gap-1.5 rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1.5 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20 disabled:opacity-50 transition-colors"
          >
            <Mail className="h-3.5 w-3.5" />
            {testingEmail ? "Sending Test Email..." : "Send Test Email"}
          </button>
          {emailResult && (
            <div
              className={`rounded border px-2 py-1.5 text-[11px] leading-snug ${
                emailResult.ok
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/10 text-rose-300"
              }`}
            >
              {emailResult.message}
            </div>
          )}
        </div>
      </div>

      {/* Interactive Mock Scenario Control Deck */}
      <section className="rounded-lg border border-slate-800/90 bg-[#0b111b] overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-2.5">
          <div className="flex items-center gap-2">
            <Sliders className="h-4 w-4 text-amber-400" />
            <h2 className="text-xs font-bold tracking-wider text-slate-200 uppercase">
              Mock Mode Scenario Simulator
            </h2>
          </div>
          <span className="font-mono-num text-[11px] text-slate-400">
            {health?.mock_mode ? `Active: ${health.mock_scenario ?? "AUTO"}` : "Live Mode Active"}
          </span>
        </div>

        <div className="p-4">
          {!health?.mock_mode ? (
            <p className="text-xs text-slate-400">
              Backend is currently running in live ThetaData mode (`MOCK_MODE=false`). Set{" "}
              <code className="text-slate-200">MOCK_MODE=true</code> in{" "}
              <code className="text-slate-200">backend/.env</code> to enable synthetic scenario testing.
            </p>
          ) : (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-5">
              {SCENARIO_CARDS.map((card) => {
                const isActive = health.mock_scenario === card.id;
                return (
                  <button
                    key={card.id}
                    onClick={() => switchMockScenario(card.id)}
                    className={`flex flex-col items-start rounded-lg border p-3.5 text-left transition-all ${
                      isActive
                        ? "border-sky-500/60 bg-sky-500/10 ring-1 ring-sky-500/30"
                        : "border-slate-800 bg-[#070b11] hover:border-slate-700 hover:bg-slate-900/60"
                    }`}
                  >
                    <div className="flex w-full items-center justify-between gap-2">
                      <span className="font-mono-num text-[11px] font-bold text-white">
                        {card.id}
                      </span>
                      {isActive && (
                        <span className="h-2 w-2 rounded-full bg-sky-400 shadow-[0_0_8px_#38bdf8]" />
                      )}
                    </div>
                    <div className="mt-1 text-xs font-semibold text-slate-200">{card.title}</div>
                    <p className="mt-1 text-[11px] text-slate-400 leading-snug">
                      {card.description}
                    </p>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
