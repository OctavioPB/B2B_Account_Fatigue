// Contacts and responses, latest first.

import { formatDistanceToNow } from "date-fns";

export interface TimelineSignal {
  id: string;
  signal_type: string;
  channel: string;
  member_name?: string;
  occurred_at: string;
}

function formatSignalType(t: string): string {
  return t.toLowerCase().replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function ago(iso: string): string {
  try {
    return formatDistanceToNow(new Date(iso), { addSuffix: true });
  } catch {
    return iso;
  }
}

export function SignalTimeline({ signals, maxItems = 10 }: { signals: TimelineSignal[]; maxItems?: number }) {
  const visible = signals.slice(0, maxItems);
  if (!visible.length) return <p style={{ margin: 0, color: "var(--mid)" }}>No signals recorded yet.</p>;

  return (
    <ol className="ui-timeline">
      {visible.map((signal) => (
        <li key={signal.id}>
          <span>
            <strong>{formatSignalType(signal.signal_type)}</strong>
            <span style={{ display: "block", color: "var(--mid)" }}>
              <span>{signal.member_name ?? "Unknown member"}</span> · <span>{signal.channel}</span>
            </span>
          </span>
          <time dateTime={signal.occurred_at}>{ago(signal.occurred_at)}</time>
        </li>
      ))}
    </ol>
  );
}
