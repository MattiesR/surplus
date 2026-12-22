import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type RunLogEntry } from "./api/client";
import { ChatPanel } from "./components/ChatPanel";
import { Link, match, navigate, usePath, useShortcuts } from "./lib/router";
import { Dashboard } from "./pages/Dashboard";
import { NewProject } from "./pages/NewProject";
import { ProjectDetailPage } from "./pages/ProjectDetail";
import { InboxPage } from "./pages/Inbox";
import { Projects } from "./pages/Projects";
import { appendRunLog, RunDetailPage } from "./pages/RunDetail";

const EVENTS = [
  "usage.updated",
  "limits.updated",
  "reset.shifted",
  "source.error",
  "project.changed",
  "run.changed",
  "run.reported",
  "run.log",
  "dispatcher.updated",
  "inbox.changed",
  "project.paused",
  "cost_model.fitted",
];

/** Live updates: the API pushes events over SSE and each one refetches the queries it affects. */
function useLiveUpdates(): boolean {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    const es = new EventSource("/api/events");
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    for (const type of EVENTS) {
      es.addEventListener(type, (ev) => {
        const data = JSON.parse((ev as MessageEvent).data) as Record<string, unknown>;
        if (type === "project.changed") {
          const id = data.id as string | undefined;
          void qc.invalidateQueries({ queryKey: ["projects"] });
          if (id) void qc.invalidateQueries({ queryKey: ["project", id] });
        } else if (type === "inbox.changed") {
          void qc.invalidateQueries({ queryKey: ["inbox"] });
        } else if (type === "dispatcher.updated" || type === "project.paused") {
          void qc.invalidateQueries({ queryKey: ["control"] });
          void qc.invalidateQueries({ queryKey: ["projects"] });
          void qc.invalidateQueries({ queryKey: ["plan"] });
        } else if (type === "cost_model.fitted") {
          void qc.invalidateQueries({ queryKey: ["cost-model"] });
          void qc.invalidateQueries({ queryKey: ["plan"] });
        } else if (type === "run.log") {
          appendRunLog(qc, Number(data.id), data.entry as RunLogEntry);
        } else if (type === "run.changed" || type === "run.reported") {
          void qc.invalidateQueries({ queryKey: ["runs"] });
          if (type === "run.reported") void qc.invalidateQueries({ queryKey: ["inbox"] });
          void qc.invalidateQueries({ queryKey: ["run", Number(data.id)] });
          if (type === "run.reported" && typeof data.project_id === "string") {
            void qc.invalidateQueries({ queryKey: ["project", data.project_id] });
          }
        } else {
          void qc.invalidateQueries({ queryKey: ["status"] });
          void qc.invalidateQueries({ queryKey: ["week"] });
          void qc.invalidateQueries({ queryKey: ["plan"] });
          void qc.invalidateQueries({ queryKey: ["control"] });
        }
      });
    }
    return () => es.close();
  }, [qc]);
  return connected;
}

function NavLink({ href, label, active, badge }: { href: string; label: string; active: boolean; badge?: number }) {
  return (
    <Link
      href={href}
      className="rounded-md px-2.5 py-1 text-sm"
      aria-current={active ? "page" : undefined}
      style={active ? { background: "var(--surface-2)" } : { color: "var(--text-secondary)" }}
    >
      {label}
      {badge ? (
        <span className="ml-1.5 rounded-full px-1.5 text-xs tabular-nums" style={{ background: "var(--surface-2)" }}>
          {badge}
          <span className="sr-only"> open</span>
        </span>
      ) : null}
    </Link>
  );
}

export function App() {
  const path = usePath();
  const live = useLiveUpdates();
  // A cheap authenticated call decides between the app and the sign-in hint.
  const auth = useQuery({ queryKey: ["status"], queryFn: api.status, refetchInterval: 60_000 });
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: api.inbox, refetchInterval: 60_000, enabled: auth.isSuccess });
  const [chatOpen, setChatOpen] = useState(() => localStorage.getItem("surplus.chat.open") === "1");
  useEffect(() => localStorage.setItem("surplus.chat.open", chatOpen ? "1" : "0"), [chatOpen]);
  const shortcuts = useMemo(
    () => ({
      "g d": () => navigate("/"),
      "g p": () => navigate("/projects"),
      "g i": () => navigate("/inbox"),
      "n p": () => navigate("/projects/new"),
      "g a": () => setChatOpen((o) => !o),
    }),
    [],
  );
  useShortcuts(shortcuts);

  if (auth.error instanceof ApiError && auth.error.status === 401) {
    return (
      <main className="mx-auto max-w-xl p-8">
        <h1 className="text-xl font-semibold">Surplus</h1>
        <p className="mt-2 muted">
          Not signed in. Open the link that <code>surplus serve</code> printed (it ends in <code>/auth?token=…</code>).
        </p>
      </main>
    );
  }

  let page: React.ReactNode;
  let params: Record<string, string> | null;
  if (path === "/") page = <Dashboard />;
  else if (match("/projects", path)) page = <Projects />;
  else if (match("/projects/new", path)) page = <NewProject />;
  else if ((params = match("/projects/:id/:tab?", path)))
    page = <ProjectDetailPage id={params.id!} tab={params.tab ?? "overview"} />;
  else if ((params = match("/runs/:id", path))) page = <RunDetailPage id={Number(params.id)} />;
  else if (match("/inbox", path)) page = <InboxPage />;
  else
    page = (
      <p className="card p-4 text-sm">
        Page not found. <Link href="/">Go to the dashboard</Link>
      </p>
    );

  return (
    <div className="flex items-start">
      <div className="mx-auto min-w-0 max-w-6xl flex-1 space-y-4 p-4 md:p-6">
        <header className="flex flex-wrap items-center gap-3">
          <Link href="/" className="text-xl font-semibold tracking-tight">
            Surplus
          </Link>
          <nav aria-label="Main" className="flex gap-1">
            <NavLink href="/" label="Dashboard" active={path === "/"} />
            <NavLink href="/projects" label="Projects" active={path.startsWith("/projects")} />
            <NavLink href="/inbox" label="Inbox" active={path === "/inbox"} badge={inbox.data?.length} />
          </nav>
          <button
            type="button"
            className="btn ml-auto"
            aria-expanded={chatOpen}
            aria-controls="chat"
            onClick={() => setChatOpen((o) => !o)}
            title="Ask Claude how Surplus works (g a)"
          >
            Ask
          </button>
          <span className="text-xs muted" role="status" title="Shortcuts: g d · g p · g i · n p · g a">
            <span aria-hidden style={{ color: live ? "var(--status-good)" : "var(--status-warning)" }}>
              ●
            </span>{" "}
            {live ? "live" : "reconnecting"}
          </span>
        </header>
        <main>{page}</main>
        <footer className="pb-4 text-xs muted">
          Surplus {auth.data?.version} · shortcuts: <kbd>g d</kbd> dashboard · <kbd>g p</kbd> projects · <kbd>g i</kbd> inbox ·{" "}
          <kbd>n p</kbd> new project · <kbd>g a</kbd> ask
        </footer>
      </div>
      {chatOpen ? (
        <aside id="chat" className="chat-aside">
          <ChatPanel path={path} onClose={() => setChatOpen(false)} />
        </aside>
      ) : null}
    </div>
  );
}
