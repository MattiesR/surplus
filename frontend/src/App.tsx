import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type RunLogEntry } from "./api/client";
import { ChatPanel } from "./components/ChatPanel";
import { signInCode } from "./lib/app";
import { Link, match, navigate, usePath, useShortcuts } from "./lib/router";
import { Dashboard } from "./pages/Dashboard";
import { NewProject } from "./pages/NewProject";
import { ProjectDetailPage } from "./pages/ProjectDetail";
import { InboxPage } from "./pages/Inbox";
import { InsightsPage } from "./pages/Insights";
import { Projects } from "./pages/Projects";
import { ReviewPage, ReviewRunPage, useReview } from "./pages/Review";
import { appendRunLog, RunDetailPage } from "./pages/RunDetail";
import { SettingsPage } from "./pages/Settings";

const EVENTS = [
  "usage.updated",
  "limits.updated",
  "reset.shifted",
  "source.error",
  "project.changed",
  "run.changed",
  "run.reported",
  "run.rated",
  "run.log",
  "dispatcher.updated",
  "inbox.changed",
  "project.paused",
  "cost_model.fitted",
  "chat.changed",
  "status.updated",
];

/** Live updates: the API pushes events over SSE and each one refetches the queries it affects. */
function useLiveUpdates(): boolean {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    let es: EventSource;
    const open = () => {
      es = new EventSource("/api/events");
      es.onopen = () => setConnected(true);
      es.onerror = () => setConnected(false);
      listen(es);
    };
    // A phone cuts the connection of a hidden app, sometimes without an error: open a new one when it is back.
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      es.close();
      open();
      void qc.invalidateQueries();
    };
    const listen = (es: EventSource) => EVENTS.forEach((type) => {
      es.addEventListener(type, (ev) => {
        const data = JSON.parse((ev as MessageEvent).data) as Record<string, unknown>;
        if (type === "project.changed") {
          const id = data.id as string | undefined;
          void qc.invalidateQueries({ queryKey: ["projects"] });
          void qc.invalidateQueries({ queryKey: ["chat-info"] }); // which projects' code the chat can read
          void qc.invalidateQueries({ queryKey: ["review"] });
          if (id) void qc.invalidateQueries({ queryKey: ["project", id] });
          void qc.invalidateQueries({ queryKey: ["control"] }); // the banner: an accepted proposal leaves it
        } else if (type === "inbox.changed") {
          void qc.invalidateQueries({ queryKey: ["inbox"] });
          void qc.invalidateQueries({ queryKey: ["control"] });
        } else if (type === "dispatcher.updated" || type === "project.paused") {
          void qc.invalidateQueries({ queryKey: ["control"] });
          void qc.invalidateQueries({ queryKey: ["projects"] });
          void qc.invalidateQueries({ queryKey: ["plan"] });
        } else if (type === "cost_model.fitted") {
          void qc.invalidateQueries({ queryKey: ["cost-model"] });
          void qc.invalidateQueries({ queryKey: ["plan"] });
        } else if (type === "chat.changed") {
          void qc.invalidateQueries({ queryKey: ["chats"] });
          void qc.invalidateQueries({ queryKey: ["chat", data.id] });
        } else if (type === "run.log") {
          appendRunLog(qc, Number(data.id), data.entry as RunLogEntry);
        } else if (type === "run.changed" || type === "run.reported" || type === "run.rated") {
          void qc.invalidateQueries({ queryKey: ["runs"] });
          void qc.invalidateQueries({ queryKey: ["review"] });
          void qc.invalidateQueries({ queryKey: ["control"] });
          if (type !== "run.rated") void qc.invalidateQueries({ queryKey: ["insights"] });
          if (type === "run.reported") void qc.invalidateQueries({ queryKey: ["inbox"] });
          void qc.invalidateQueries({ queryKey: ["run", Number(data.id)] });
          void qc.invalidateQueries({ queryKey: ["status"] }); // a merge into Surplus itself needs a restart or a build
          if (type === "run.reported" && typeof data.project_id === "string") {
            void qc.invalidateQueries({ queryKey: ["project", data.project_id] });
          }
        } else {
          void qc.invalidateQueries({ queryKey: ["status"] });
          void qc.invalidateQueries({ queryKey: ["week"] });
          void qc.invalidateQueries({ queryKey: ["insights", "utilisation"] });
          void qc.invalidateQueries({ queryKey: ["plan"] });
          void qc.invalidateQueries({ queryKey: ["control"] });
        }
      });
    });
    open();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      es.close();
    };
  }, [qc]);
  return connected;
}

function TabLink({ href, label, active, badge }: { href: string; label: string; active: boolean; badge?: number }) {
  return (
    <Link href={href} aria-current={active ? "page" : undefined}>
      <span>{label}</span>
      {badge ? <span className="tab-badge">{badge}</span> : null}
    </Link>
  );
}

function NavLink({ href, label, active, badge }: { href: string; label: string; active: boolean; badge?: number }) {
  return (
    <Link
      href={href}
      className="nav-link"
      aria-current={active ? "page" : undefined}
    >
      {label}
      {badge ? (
        <span className="ml-1.5 text-sm tabular-nums">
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
  const review = useReview();
  // The chat opens when the user asks for it, never by itself; `/?chat=1` is a tapped notification or app shortcut.
  const [chatOpen, setChatOpen] = useState(() => new URLSearchParams(location.search).has("chat"));
  useEffect(() => {
    // Without this a reload would open the chat again.
    if (new URLSearchParams(location.search).has("chat")) history.replaceState(null, "", location.pathname);
  }, []);
  const [badCode, setBadCode] = useState(false);
  const shortcuts = useMemo(
    () => ({
      "g d": () => navigate("/"),
      "g p": () => navigate("/projects"),
      "g i": () => navigate("/inbox"),
      "g n": () => navigate("/insights"),
      "g s": () => navigate("/settings"),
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
          Not signed in. On your PC, run <code>surplus phone link</code> (phone) or <code>surplus link</code> (this PC) and
          open what it prints.
        </p>
        <form
          className="mt-4 flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            const code = signInCode(String(new FormData(e.currentTarget).get("code")));
            if (code) location.assign(`/auth?code=${encodeURIComponent(code)}`);
            else setBadCode(true);
          }}
        >
          <label htmlFor="signin-code" className="sr-only">
            Sign-in link or code
          </label>
          <input id="signin-code" name="code" className="field min-w-0 flex-1" placeholder="Or paste a sign-in link or code" autoComplete="off" />
          <button type="submit" className="btn">
            Sign in
          </button>
        </form>
        {badCode && (
          <p className="mt-2 text-sm" role="alert">
            That is not a sign-in link or code.
          </p>
        )}
      </main>
    );
  }

  const reviewing = match("/review/:id", path);
  let page: React.ReactNode;
  let params: Record<string, string> | null;
  if (path === "/") page = <Dashboard />;
  else if (match("/projects", path)) page = <Projects />;
  else if (match("/projects/new", path)) page = <NewProject />;
  else if ((params = match("/projects/:id/:tab?/:view?", path)))
    page = <ProjectDetailPage id={params.id!} tab={params.tab ?? "overview"} view={params.view} />;
  else if ((params = match("/runs/:id", path))) page = <RunDetailPage id={Number(params.id)} />;
  else if (match("/inbox", path)) page = <InboxPage />;
  else if (match("/insights", path)) page = <InsightsPage />;
  else if (match("/settings", path)) page = <SettingsPage />;
  else if (match("/review", path)) page = <ReviewPage />;
  else if (reviewing) page = <ReviewRunPage key={reviewing.id} id={Number(reviewing.id)} />;
  else
    page = (
      <p className="card p-4 text-sm">
        Page not found. <Link href="/">Go to the dashboard</Link>
      </p>
    );

  return (
    <div className="flex items-start">
      <div className="page mx-auto min-w-0 max-w-6xl flex-1 space-y-4 p-4 md:p-6">
        <header className="flex items-center gap-x-6 sm:pb-6">
          <Link href="/" className="text-xl font-semibold">
            Surplus
          </Link>
          <nav aria-label="Main" className="mx-auto hidden gap-x-6 sm:flex">
            <NavLink href="/" label="Dashboard" active={path === "/"} />
            <NavLink href="/review" label="Review" active={path.startsWith("/review")} badge={review.data?.runs.length} />
            <NavLink href="/inbox" label="Inbox" active={path === "/inbox"} badge={inbox.data?.length} />
            <NavLink href="/projects" label="Projects" active={path.startsWith("/projects")} />
            <NavLink href="/insights" label="Insights" active={path === "/insights"} />
          </nav>
          <div className="flex items-center gap-x-5 max-sm:ml-auto">
            <span className={live ? "sr-only" : "text-xs muted"} role="status">
              {live ? (
                "live"
              ) : (
                <>
                  <span aria-hidden style={{ color: "var(--status-warning)" }}>
                    ▲
                  </span>{" "}
                  reconnecting
                </>
              )}
            </span>
            <button
              type="button"
              className="nav-link nav-side"
              aria-expanded={chatOpen}
              aria-controls="chat"
              onClick={() => setChatOpen((o) => !o)}
              title="Ask Claude about Surplus or a project (g a)"
            >
              Ask
            </button>
            <Link href="/settings" className="nav-link nav-side" aria-current={path === "/settings" ? "page" : undefined}>
              Settings
            </Link>
          </div>
        </header>
        <main>{page}</main>
        <footer className="pb-4 text-xs muted max-sm:hidden">
          Surplus {auth.data?.version} · shortcuts: <kbd>g d</kbd> dashboard · <kbd>g p</kbd> projects · <kbd>g i</kbd> inbox ·{" "}
          <kbd>g n</kbd> insights · <kbd>g s</kbd> settings · <kbd>n p</kbd> new project · <kbd>g a</kbd> ask
        </footer>
      </div>
      {/* A review has its own buttons there. */}
      {!reviewing && (
        <nav aria-label="Main" className="tabs">
          <TabLink href="/" label="Dashboard" active={path === "/"} />
          <TabLink href="/review" label="Review" active={path === "/review"} badge={review.data?.runs.length} />
          <TabLink href="/inbox" label="Inbox" active={path === "/inbox"} badge={inbox.data?.length} />
          <TabLink href="/projects" label="Projects" active={path.startsWith("/projects")} />
        </nav>
      )}
      {chatOpen ? (
        <aside id="chat" className="chat-aside">
          <ChatPanel path={path} onClose={() => setChatOpen(false)} />
        </aside>
      ) : null}
    </div>
  );
}
