// Sample recovery forecast for the demo. Fictional contacts, same formula as the service.

import { demoSummary } from "@/lib/demo/data";
import type { PlannedContact, Recovery, RecoveryForecast } from "@/lib/types";

const DAY = 86_400_000;
const HALF_LIVES = { low: 6, mid: 10, high: 16 };
const READY = 30;

/** Load relative to the usual rate of four contacts a week. */
function load(contacts: { at: number; units: number }[], at: number, halfLife: number): number {
  const sum = contacts.reduce((total, c) => (c.at <= at ? total + c.units * 2 ** (-(at - c.at) / DAY / halfLife) : total), 0);
  return sum / (((4 / 7) * halfLife) / Math.LN2);
}

export function demoRecovery(domain: string, planned: PlannedContact[] = []): Recovery {
  const now = Date.now();
  const every = 1 + (100 - (demoSummary(domain).fatigue?.score ?? 30)) / 25;
  const past = Array.from({ length: 24 }, (_, i) => ({ at: now - (1 + i * every) * DAY, units: 1 }));
  const plan = planned.map((c) => ({ at: new Date(c.at).getTime(), units: c.channel === "PHONE" ? 2 : 1 }));

  const level = (contacts: typeof past, at: number) => {
    const values = Object.values(HALF_LIVES).map((h) => 100 * (1 - 2 ** -load(contacts, at, h)));
    return { level: values[1]!, low: Math.min(...values), high: Math.max(...values) };
  };
  const forecast = (contacts: typeof past, start: number): RecoveryForecast => {
    const at = level(contacts, start);
    const target = -Math.log2(1 - READY / 100);
    const dates = Object.values(HALF_LIVES).map((h) => start + Math.max(0, h * Math.log2(load(contacts, start, h) / target)) * DAY);
    const iso = (time: number) => new Date(time).toISOString();
    return {
      level: at.level, level_low: at.low, level_high: at.high, half_life_days: HALF_LIVES.mid,
      ready_at: iso(dates[1]!), ready_low: iso(Math.min(...dates)), ready_high: iso(Math.max(...dates)),
    };
  };

  const last = Math.max(now, ...plan.map((c) => c.at));
  const all = [...past, ...plan];
  return {
    account_domain: domain,
    model_version: "built-in",
    is_learned: false,
    sets_pauses: false,
    ready_level: READY,
    current: forecast(past, now),
    curve: Array.from({ length: 76 }, (_, i) => {
      const at = now + (i - 30) * DAY;
      return { at: new Date(at).toISOString(), ...level(all, at) };
    }),
    without_plan: plan.length > 0 ? forecast(past, last) : null,
    with_plan: plan.length > 0 ? forecast(all, last) : null,
  };
}
