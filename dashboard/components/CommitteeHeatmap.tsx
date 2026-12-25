// Committee members by channel. A darker cell has more signals.

interface HeatmapCell {
  memberName: string;
  memberTitle: string;
  email: number;
  web: number;
  webinar: number;
  crm: number;
}

interface CommitteeHeatmapProps {
  data: HeatmapCell[];
}

const CHANNELS = ["email", "web", "webinar", "crm"] as const;

function cellColor(value: number): string {
  if (value === 0) return "#F4F6F9";
  if (value < 3)  return "#E0EAF4"; // primary-10
  if (value < 8)  return "#99BBDD"; // primary-30
  if (value < 15) return "#336699"; // primary-60
  return "#003366";                  // primary
}

function cellTextColor(value: number): string {
  return value >= 8 ? "#ffffff" : "var(--dark)";
}

export function CommitteeHeatmap({ data }: CommitteeHeatmapProps) {
  if (!data.length) {
    return (
      <div
        style={{
          backgroundColor: "var(--white)",
          borderRadius: 12,
          padding: "28px",
          textAlign: "center",
          color: "var(--mid)",
          fontFamily: "var(--fb)",
          fontSize: 14,
        }}
      >
        No committee member data available.
      </div>
    );
  }

  return (
    <div style={{ overflowX: "auto" }}>
      <table className="ui-table" aria-label="Committee engagement heatmap">
        <thead>
          <tr>
            <th scope="col" style={{ minWidth: 180 }}>Member</th>
            {CHANNELS.map((ch) => <th key={ch} scope="col" style={{ textAlign: "center", minWidth: 72 }}>{ch}</th>)}
          </tr>
        </thead>
        <tbody>
          {data.map((row, i) => (
            <tr key={`${i}-${row.memberName}`}>
              <td>
                <div style={{ fontWeight: 600 }}>{row.memberName}</div>
                <div style={{ fontSize: 13, color: "var(--mid)" }}>{row.memberTitle}</div>
              </td>
              {CHANNELS.map((ch) => {
                const val = row[ch];
                return (
                  <td
                    key={ch}
                    style={{ textAlign: "center", verticalAlign: "middle", backgroundColor: cellColor(val), color: cellTextColor(val), fontWeight: val > 0 ? 600 : 400 }}
                    title={`${row.memberName} · ${ch}: ${val} signals`}
                  >
                    {val > 0 ? val : "—"}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
