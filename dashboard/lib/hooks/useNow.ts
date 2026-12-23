"use client";

import { useEffect, useState } from "react";

const MINUTE_MS = 60_000;

/** The current time in milliseconds, refreshed each minute so that a page left open stays correct. */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), MINUTE_MS);
    return () => clearInterval(timer);
  }, []);
  return now;
}
