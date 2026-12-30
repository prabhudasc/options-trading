"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function LiveAlertsHistoryPage() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/historical-long-otm");
  }, [router]);
  return null;
}
