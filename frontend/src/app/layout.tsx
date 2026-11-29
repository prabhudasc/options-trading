import type { Metadata } from "next";
import { AppShell } from "@/components/AppShell";
import { MarketStreamProvider } from "@/context/MarketStreamContext";
import "./globals.css";

export const metadata: Metadata = {
  title: "0DTE/1DTE Quant Options Terminal | SPX & SPY Microstructure Engine",
  description:
    "Real-time SPX/SPY dealer gamma exposure (GEX), volatility term structure, and credit spread alerting dashboard powered by ThetaData and Polars.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#070b11] text-slate-100 antialiased">
        <MarketStreamProvider>
          <AppShell>{children}</AppShell>
        </MarketStreamProvider>
      </body>
    </html>
  );
}
