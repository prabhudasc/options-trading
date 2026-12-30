"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function SimulatedLiveAlertsPage() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/simulated-long-otm");
  }, [router]);
  return null;
}
