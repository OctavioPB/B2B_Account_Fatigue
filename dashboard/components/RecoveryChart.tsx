"use client";

// BRAND.md: "Recovery and Score Certainty" — one line with its range.

import { useState } from "react";
import { Button, Table } from "@/components/ui";
import { useNow } from "@/lib/hooks/useNow";
import type { RecoveryPoint } from "@/lib/types";

const W = 760;
const H = 250;
const BOX = { left: 34, right: 12, top: 18, bottom: 26 };

export const shortDate = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
const range = (p: RecoveryPoint) => `${Math.round(p.low)} to ${Math.round(p.high)}`;

export function RecoveryChart({ curve, readyLevel, label }: { curve: RecoveryPoint[]; readyLevel: number; label: string }) {
  const [picked, setPicked] = useState<number | null>(null);
  const now = useNow();
  const [isTable, setTable] = useState(false);
  const x = (i: number) => BOX.left + (i / (curve.length - 1)) * (W - BOX.left - BOX.right);
  const y = (v: number) => BOX.top + (1 - v / 100) * (H - BOX.top - BOX.bottom);
  // The day closest to now, so that the chart does not depend on how many days are sent
  const distance = (p: RecoveryPoint) => Math.abs(new Date(p.at).getTime() - now);
  const today = curve.reduce((best, p, i) => (distance(p) < distance(curve[best]!) ? i : best), 0);
  const line = (key: "level" | "low" | "high") => curve.map((p, i) => `${x(i).toFixed(1)},${y(p[key]).toFixed(1)}`);
  const point = picked === null ? undefined : curve[picked];
  const move = (step: number) => setPicked((i) => Math.min(curve.length - 1, Math.max(0, (i ?? today) + step)));

  const toggle = (
    <Button variant="secondary" onClick={() => setTable(!isTable)}>
      {isTable ? "Show as chart" : "Show as table"}
    </Button>
  );
  if (isTable)
    return (
      <div style={{ display: "grid", gap: 12, justifyItems: "start" }}>
        <Table
          label={label}
          head={["Date", "Contact load", "Likely range"]}
          rows={curve
            .filter((_, i) => (i - today) % 7 === 0)
            .map((p) => ({ key: p.at, cells: [shortDate(p.at), Math.round(p.level), range(p)] }))}
        />
        {toggle}
      </div>
    );

  return (
    <div style={{ display: "grid", gap: 12, justifyItems: "start", fontFamily: "var(--fb)" }}>
      <div style={{ position: "relative", width: "100%", maxWidth: W }}>
        <svg
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-label={`${label}. Use the arrow keys to read single days.`}
          tabIndex={0}
          style={{ display: "block", width: "100%", touchAction: "pan-y" }}
          onPointerMove={(e) => {
            const box = e.currentTarget.getBoundingClientRect();
            const at = ((e.clientX - box.left) / box.width) * W;
            const i = Math.round(((at - BOX.left) / (W - BOX.left - BOX.right)) * (curve.length - 1));
            setPicked(Math.min(curve.length - 1, Math.max(0, i)));
          }}
          onPointerLeave={() => setPicked(null)}
          onBlur={() => setPicked(null)}
          onKeyDown={(e) => {
            if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
            e.preventDefault();
            move(e.key === "ArrowLeft" ? -1 : 1);
          }}
        >
          {[0, 50, 100].map((v) => (
            <g key={v}>
              <line x1={BOX.left} x2={W - BOX.right} y1={y(v)} y2={y(v)} stroke="var(--primary-10)" />
              <text x={BOX.left - 8} y={y(v) + 4} textAnchor="end" fontSize={11} fill="var(--mid)">{v}</text>
            </g>
          ))}
          <polygon points={[...line("high"), ...line("low").reverse()].join(" ")} fill="var(--primary-30)" opacity={0.4} />
          <line x1={BOX.left} x2={W - BOX.right} y1={y(readyLevel)} y2={y(readyLevel)} stroke="var(--mid)" strokeDasharray="4 4" />
          <text x={BOX.left + 4} y={y(readyLevel) + 14} fontSize={11} fill="var(--mid)">Contact is fine below this line</text>
          <line x1={x(today)} x2={x(today)} y1={BOX.top} y2={H - BOX.bottom} stroke="var(--mid)" strokeDasharray="2 3" />
          <text x={x(today)} y={BOX.top - 6} textAnchor="middle" fontSize={11} fill="var(--mid)">Today</text>
          <polyline points={line("level").join(" ")} fill="none" stroke="var(--primary)" strokeWidth={2} strokeLinejoin="round" />
          {curve.map((p, i) =>
            (i - today) % 15 === 0 ? (
              <text key={p.at} x={x(i)} y={H - 8} textAnchor={i === 0 ? "start" : i === curve.length - 1 ? "end" : "middle"} fontSize={11} fill="var(--mid)">
                {shortDate(p.at)}
              </text>
            ) : null,
          )}
          {point && picked !== null && (
            <g>
              <line x1={x(picked)} x2={x(picked)} y1={BOX.top} y2={H - BOX.bottom} stroke="var(--dark)" strokeWidth={1} />
              <circle cx={x(picked)} cy={y(point.level)} r={5} fill="var(--primary)" stroke="#ffffff" strokeWidth={2} />
            </g>
          )}
        </svg>
        {point && picked !== null && (
          <div
            role="status"
            style={{
              position: "absolute", top: 20, pointerEvents: "none", whiteSpace: "nowrap", backgroundColor: "#ffffff", color: "var(--dark)",
              border: "1px solid var(--primary-10)", borderRadius: 8, padding: "8px 12px", fontSize: 12, boxShadow: "0 1px 6px rgba(0,51,102,0.09)",
              ...(picked > curve.length / 2 ? { right: `${100 - (x(picked) / W) * 100 + 1.5}%` } : { left: `${(x(picked) / W) * 100 + 1.5}%` }),
            }}
          >
            <strong style={{ fontWeight: 600 }}>{Math.round(point.level)}</strong> on {shortDate(point.at)}
            <div style={{ color: "var(--mid)" }}>Likely {range(point)}</div>
          </div>
        )}
      </div>
      {toggle}
    </div>
  );
}
