import type { Restart } from "../api/client";

/**
 * Shown while the running server is older than its own source files, for example after a merge into Surplus
 * (ADR 0053). As the systemd service, Surplus restarts itself; then this only says what it waits for (ADR 0061).
 */
export function RestartBanner({ restart }: { restart: Restart | null }) {
  if (!restart) return null;
  const { active_runs: runs, waiting_for: waiting } = restart;
  return (
    <section
      className="card space-y-2 p-4 text-sm"
      style={{ borderColor: restart.automatic ? undefined : "var(--status-warning)" }}
      aria-labelledby="restart-title"
    >
      <h2 id="restart-title" className="font-medium">
        <span aria-hidden style={{ color: restart.automatic ? undefined : "var(--status-warning)" }}>
          {restart.automatic ? "↻" : "▲"}
        </span>{" "}
        {restart.automatic ? "Surplus restarts by itself to use its new code" : "Restart Surplus to use its new code"}
      </h2>
      {restart.automatic ? (
        <p>
          Surplus's own code changed after this server started, for example through a merge.{" "}
          {waiting.length > 0
            ? `It restarts when what is still working has ended: ${waiting.join(", ")}.`
            : "It first checks that the new code can start, and then restarts within a minute or so."}{" "}
          You do not need to do anything.
        </p>
      ) : (
        <>
          {restart.problem && (
            <p>Surplus did not restart by itself: {restart.problem.replace(/\.$/, "")}. The old version keeps running.</p>
          )}
          <p>
            Surplus's own code changed after this server started, for example through a merge.{" "}
            {restart.service ? (
              <>
                {restart.problem ? "To restart it anyway, run" : "On your PC, run"} <code>systemctl --user restart surplus</code>
                {restart.problem ? " on your PC" : ""}.
              </>
            ) : (
              <>
                On your PC, stop <code>surplus serve</code> and start it again.
              </>
            )}
          </p>
        </>
      )}
      {restart.blocks_runs && <p>No new agent run starts until then.</p>}
      {!restart.automatic && runs > 0 && (
        <p>
          {runs === 1 ? "1 agent run is" : `${runs} agent runs are`} active. A restart now ends {runs === 1 ? "it" : "them"} early.
        </p>
      )}
    </section>
  );
}
