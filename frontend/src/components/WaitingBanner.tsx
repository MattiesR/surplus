import { Link } from "../lib/router";
import { type Waiting, waitingItems } from "../lib/waiting";

/** Shown only while automatic runs are idle because of you; the server decides that (`ControlOut.waiting`). */
export function WaitingBanner({ waiting }: { waiting: Waiting | null }) {
  const items = waitingItems(waiting);
  if (items.length === 0) return null;
  return (
    <section
      className="card space-y-2 p-4 text-sm"
      style={{ borderColor: "var(--status-warning)" }}
      aria-labelledby="waiting-title"
    >
      <h2 id="waiting-title" className="font-medium">
        <span aria-hidden style={{ color: "var(--status-warning)" }}>
          ▲
        </span>{" "}
        Agents are idle: they wait on you
      </h2>
      <ul className="flex flex-wrap gap-x-6 gap-y-2">
        {items.map((i) => (
          <li key={i.key} className="flex flex-wrap items-center gap-2">
            {i.text}
            {i.links.map((l) => (
              <Link key={l.href} href={l.href} className="btn" aria-label={`${l.label}: ${i.text}`}>
                {l.label}
              </Link>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );
}
