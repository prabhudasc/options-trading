export interface ThreeKRuleRow {
  rank: string;
  strategy: string;
  entryWindow: string;
  exitRule: string;
  side: "CREDIT" | "DEBIT" | "BOTH";
  maxRisk: string;
  liveAlertSamples: string[];
}

export const THREE_K_RULES: ThreeKRuleRow[] = [
  {
    rank: "#1",
    strategy: "Vertical Desk",
    entryWindow: "13:30 CST (V3/V4 only)",
    exitRule: "15:00 CST cash settle (V1 09:30 OFF)",
    side: "BOTH",
    maxRisk: "$450–$850",
    liveAlertSamples: [
      "V4 · 13:30 Bull Put Credit · Sell 7495P / Buy 7485P",
      "V3 · 13:30 Bear Put Debit · Buy 7500P / Sell 7490P",
    ],
  },
  {
    rank: "#2",
    strategy: "Midday Butterfly",
    entryWindow: "11:30–12:00 CST",
    exitRule: "40% TP / 14:45 CST time stop",
    side: "CREDIT",
    maxRisk: "$700–$1,100",
    liveAlertSamples: [
      "IRON FLY Buy 7380P / Sell 7400P+C / Buy 7420C (20w)",
    ],
  },
  {
    rank: "#3",
    strategy: "Wall-Break Debit",
    entryWindow: "09:00–13:30 CST",
    exitRule: "15:00 CST cash settle / 80% TP",
    side: "DEBIT",
    maxRisk: "$500–$750",
    liveAlertSamples: [
      "Buy 7390C / Sell 7405C (15w)",
      "Buy 7100P / Sell 7085P (15w)",
    ],
  },
  {
    rank: "#4",
    strategy: "Last 30 Mins",
    entryWindow: "14:30 CST",
    exitRule: "15:00 CST cash settle",
    side: "CREDIT",
    maxRisk: "$850–$950",
    liveAlertSamples: [
      "BEAR CALL 7420/7430C (10w)",
      "BULL PUT 7410/7400P (10w)",
    ],
  },
  {
    rank: "#5",
    strategy: "Gamma-Flip Cross",
    entryWindow: "09:00–14:00 CST",
    exitRule: "TP / SL / 14:45 CST time stop",
    side: "DEBIT",
    maxRisk: "$400–$800",
    liveAlertSamples: [
      "Buy 7295C (45Δ)",
      "Buy 7220P (45Δ)",
    ],
  },
  {
    rank: "#6",
    strategy: "Strangles ME (14:45 Bonus)",
    entryWindow: "14:45 CST (Month-End Only)",
    exitRule: "15:00 CST cash settle (10:30 Primary OFF)",
    side: "DEBIT",
    maxRisk: "~$348 avg (≤$753)",
    liveAlertSamples: [
      "Buy 7350P / Buy 7375C",
    ],
  },
];

export interface RobinhoodGuide {
  title: string;
  subtitle: string;
  steps: string[];
}

export const ROBINHOOD_GUIDES: RobinhoodGuide[] = [
  {
    title: "4-Leg Iron Butterfly (Midday Fly)",
    subtitle: "e.g. Buy 7380P / Sell 7400P+C / Buy 7420C (20w)",
    steps: [
      "Search SPX -> Trade SPX Options -> select Today's 0DTE expiration.",
      "Tap Select (top-right) to enable multi-leg mode.",
      "Buy -> Put -> tap 7380P. Switch to Sell -> Put -> tap 7400P.",
      "Stay on Sell -> Call -> tap 7400C. Switch to Buy -> Call -> tap 7420C.",
      "Verify 4 legs say 'Iron Butterfly' for a NET CREDIT, set Limit at Mid, and submit.",
    ],
  },
  {
    title: "2-Leg Vertical Credit Spread (V4 / Last 30m)",
    subtitle: "e.g. Sell 7495P / Buy 7485P or BEAR CALL 7420/7430C",
    steps: [
      "Search SPX -> Trade SPX Options -> select Today's 0DTE expiration.",
      "Tap Select -> Sell the closer strike (e.g. 7495P) and Buy the further wing (7485P).",
      "Confirm label shows Put Credit Spread / Call Credit Spread with NET CREDIT.",
      "Enter Limit price near Mid/Natural and submit.",
    ],
  },
  {
    title: "2-Leg Vertical Debit Spread (V1 / V3 / Wall-Break)",
    subtitle: "e.g. Buy 7390C / Sell 7405C (15w)",
    steps: [
      "Search SPX -> Trade SPX Options -> select Today's 0DTE expiration.",
      "Tap Select -> Buy the closer strike (7390C) and Sell the further strike (7405C).",
      "Confirm label shows Call Debit Spread / Put Debit Spread with NET DEBIT.",
      "Note: Robinhood does not support stop-loss on spreads; max loss is capped at debit paid.",
    ],
  },
  {
    title: "1-Leg Directional Scalp (Gamma-Flip Cross)",
    subtitle: "e.g. Buy 7295C (45Δ) or Buy 7220P (45Δ)",
    steps: [
      "Search SPX -> Trade SPX Options -> select Today's 0DTE expiration.",
      "Select Buy -> Call (or Put) -> tap the exact alert strike.",
      "Submit a Limit order near Mid. Single-leg options DO support Stop-Limit orders on Robinhood.",
    ],
  },
];
