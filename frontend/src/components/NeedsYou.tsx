import type { ReactNode } from "react";
import type { Control, InboxQuestion, Review } from "../api/client";
import { Link } from "../lib/router";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function names(xs: string[]): string {
  const all = [...new Set(xs)];
  return all.length < 2 ? (all[0] ?? "") : `${all.slice(0, -1).join(", ")} and ${all.at(-1)!}`;
}

const Warn = () => (
  <span aria-hidden style={{ color: "var(--status-warning)" }}>
    ▲{" "}
  </span>
);

function Row({ title, detail, children }: { title: string; detail: ReactNode; children: ReactNode }) {
  return (
    <li>
      <div>
        <h3>{title}</h3>
        <p>{detail}</p>
      </div>
      {children}
    </li>
  );
}

/** What waits for you, most important first. The server decides whether the agents stand still because of it. */
export function NeedsYou({ questions, review, control }: { questions?: InboxQuestion[]; review?: Review; control?: Control }) {
  if (!questions || !review || !control) return null; // never say "nothing" before it is known
  const runs = review.runs.filter((r) => !r.merging);
  const failing = runs.filter((r) => r.tests === "fail").length;
  const waiting = control.waiting;
  const broken = control.breaker_paused;
  const nothing = questions.length + runs.length + broken.length + (waiting?.proposed ?? 0) === 0;
  return (
    <section aria-labelledby="needs-you">
      <h2 id="needs-you" className="calm-h2">
        Needs you
      </h2>
      {waiting && (
        <p className="mt-1">
          <Warn />
          Agents are idle: they wait on you.
        </p>
      )}
      {nothing ? (
        <p className="mt-3 muted">Nothing right now.</p>
      ) : (
        <ul className="rows">
          {broken.length > 0 && (
            <Row
              title={`Paused after 3 failed runs: ${broken.join(", ")}`}
              detail={
                <>
                  <Warn />
                  Check the runs, then set the project active.
                </>
              }
            >
              <Link href="/projects" className="btn btn-big">
                Open projects
              </Link>
            </Row>
          )}
          {questions.length > 0 && (
            <Row
              title={plural(questions.length, "question from an agent", "questions from agents")}
              detail={`${names(questions.map((q) => q.project_name))}: waiting for your answer.`}
            >
              <Link href="/inbox" className="btn btn-big btn-primary">
                Answer
              </Link>
            </Row>
          )}
          {runs.length > 0 && (
            <Row
              title={plural(runs.length, "finished run to look at", "finished runs to look at")}
              detail={
                failing > 0 ? (
                  <>
                    <span aria-hidden style={{ color: "var(--status-critical)" }}>
                      ■{" "}
                    </span>
                    {runs.length === 1 ? "The tests fail." : `In ${failing} of them the tests fail.`}
                  </>
                ) : (
                  names(runs.map((r) => r.project_name))
                )
              }
            >
              <Link href={runs.length === 1 ? `/review/${runs[0]!.id}` : "/review"} className="btn btn-big">
                Review
              </Link>
            </Row>
          )}
          {waiting && waiting.proposed > 0 && (
            <Row title={plural(waiting.proposed, "proposed task")} detail="Accept the ones you want, and agents can start on them.">
              <span className="flex flex-wrap gap-2">
                {waiting.proposed_projects.map((id) => (
                  <Link key={id} href={`/projects/${encodeURIComponent(id)}/backlog/proposals`} className="btn btn-big">
                    {waiting.proposed_projects.length > 1 ? `Decide in ${id}` : "Decide"}
                  </Link>
                ))}
              </span>
            </Row>
          )}
        </ul>
      )}
    </section>
  );
}
