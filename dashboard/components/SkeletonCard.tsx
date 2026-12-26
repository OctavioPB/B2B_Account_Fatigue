// Loading placeholders, about the size of the content.

const bar = (width: string, height = 12): React.CSSProperties => ({
  width, height, borderRadius: 4, backgroundColor: "var(--primary-10)", animation: "shimmer 1.4s infinite",
});

export function SkeletonCard({ lines = 3, height = 120 }: { lines?: number; height?: number }) {
  return (
    <div className="ui-card" style={{ minHeight: height, display: "grid", gap: 10, alignContent: "start" }} aria-busy="true" aria-label="Loading…">
      {Array.from({ length: lines }).map((_, i) => <div key={i} style={i === 0 ? bar("60%", 18) : bar(`${80 - i * 10}%`)} />)}
    </div>
  );
}

export function SkeletonRow() {
  return (
    <div style={{ display: "flex", gap: 12, padding: "16px 0", borderBottom: "1px solid var(--line)" }} aria-busy="true">
      {[40, 20, 15, 15].map((flex, i) => <div key={i} style={{ ...bar("auto"), flex }} />)}
    </div>
  );
}
