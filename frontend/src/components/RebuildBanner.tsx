import type { Rebuild } from "../api/client";

/** Shown while the built pages are older than `frontend/`, for example after a merge into Surplus (ADR 0056). */
export function RebuildBanner({ rebuild }: { rebuild: Rebuild | null }) {
  if (!rebuild) return null;
  return (
    <section
      className="card space-y-2 p-4 text-sm"
      style={{ borderColor: "var(--status-warning)" }}
      aria-labelledby="rebuild-title"
    >
      <h2 id="rebuild-title" className="font-medium">
        <span aria-hidden style={{ color: "var(--status-warning)" }}>
          ▲
        </span>{" "}
        Build the dashboard to see its new pages
      </h2>
      <p>
        The source of these pages changed after they were built, for example through a merge. On your PC, run{" "}
        <code>{rebuild.install ? "make install && make build" : "make build"}</code> in the Surplus folder. Then reload this page.
      </p>
    </section>
  );
}
