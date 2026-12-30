"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function LiveAlertsPage() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/long-otm");
  }, [router]);
  return null;
}
