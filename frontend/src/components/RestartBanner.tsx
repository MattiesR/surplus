import type { Restart } from "../api/client";

/** Shown while the running server is older than its own source files, for example after a merge into Surplus (ADR 0053). */
export function RestartBanner({ restart }: { restart: Restart | null }) {
  if (!restart) return null;
  const runs = restart.active_runs;
  return (
    <section
      className="card space-y-2 p-4 text-sm"
      style={{ borderColor: "var(--status-warning)" }}
      aria-labelledby="restart-title"
    >
      <h2 id="restart-title" className="font-medium">
        <span aria-hidden style={{ color: "var(--status-warning)" }}>
          ▲
        </span>{" "}
        Restart Surplus to use its new code
      </h2>
      <p>
        Surplus's own code changed after this server started, for example through a merge.{" "}
        {restart.service ? (
          <>
            On your PC, run <code>systemctl --user restart surplus</code>.
          </>
        ) : (
          <>
            On your PC, stop <code>surplus serve</code> and start it again.
          </>
        )}
      </p>
      {runs > 0 && (
        <p>
          {runs === 1 ? "1 agent run is" : `${runs} agent runs are`} active. A restart now ends {runs === 1 ? "it" : "them"} early.
        </p>
      )}
    </section>
  );
}
