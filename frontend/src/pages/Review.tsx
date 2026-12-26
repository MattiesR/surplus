import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, type AutoMerged, type Idea, type Review, type ReviewRun } from "../api/client";
import { CheckMark, CheckResult } from "../components/Check";
import { MediaList } from "../components/Media";
import { RateRun, RatingMark } from "../components/Rating";
import { SpeakField } from "../components/SpeakField";
import { since } from "../lib/format";
import { brief, byProject, type Draft, mergeRun, nextId, undoQuestion, useDraft } from "../lib/review";
import { Link, navigate } from "../lib/router";
import { QuestionCard } from "./Inbox";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const size = (d: Draft) => d.accept.length + (d.text.trim() ? 1 : 0);
const FLASH = ["flash"];

export function useReview() {
  return useQuery({ queryKey: ["review"], queryFn: api.review, refetchInterval: 60_000 });
}

/** What the last action did, shown on the screen that follows it. */
function Flash() {
  const qc = useQueryClient();
  const text = useQuery<string>({ queryKey: FLASH, queryFn: () => "", enabled: false, initialData: "" }).data;
  useEffect(() => {
    if (!text) return;
    const t = setTimeout(() => qc.setQueryData(FLASH, ""), 5000);
    return () => clearTimeout(t);
  }, [text, qc]);
  return (
    <p role="status" className={text ? "card px-4 py-2 text-sm" : "sr-only"} style={{ borderColor: "var(--status-good)" }}>
      {text}
    </p>
  );
}

function Problem({ error }: { error: Error | null }) {
  if (!error) return null;
  return (
    <p className="text-sm" role="alert">
      <span aria-hidden style={{ color: "var(--status-critical)" }}>
        ▲
      </span>{" "}
      {error.message}
    </p>
  );
}

function Tests({ run }: { run: ReviewRun }) {
  const [icon, color, label] =
    run.tests === "pass"
      ? ["●", "var(--status-good)", "tests pass"]
      : run.tests === "fail"
        ? ["■", "var(--status-critical)", "tests fail"]
        : ["○", "var(--text-secondary)", "no tests"];
  return (
    <span className="whitespace-nowrap text-xs">
      <span aria-hidden style={{ color }}>
        {icon}
      </span>{" "}
      {label}
    </span>
  );
}

/** Newer work was in the way of the merge: what Claude is doing about it. */
const mergeStatus = (r: ReviewRun) =>
  r.fix_run_id
    ? "Claude is combining it with newer work"
    : r.merge_after
      ? `Waiting until r${r.merge_after} is merged or discarded: they change the same project, so they go one at a time`
      : r.merge_waits
        ? `Cannot be combined with newer work yet: ${r.merge_waits}`
        : "Waiting for Claude to combine it with newer work";

/** Suggestions to tick, and a box for your own words. */
function Improve({ ideas, draft, onDraft, id, prompt }: { ideas: Idea[]; draft: Draft; onDraft: (d: Draft) => void; id: string; prompt: string }) {
  const toggle = (task: string) =>
    onDraft({ ...draft, accept: draft.accept.includes(task) ? draft.accept.filter((t) => t !== task) : [...draft.accept, task] });
  return (
    <div className="space-y-3">
      {ideas.length > 0 && (
        <ul className="space-y-2">
          {ideas.map((i) => (
            <li key={i.task_id}>
              <label className="pick">
                <input type="checkbox" checked={draft.accept.includes(i.task_id)} onChange={() => toggle(i.task_id)} />
                <span className="min-w-0">
                  <span className="block text-sm font-medium">{i.title}</span>
                  {i.why && <span className="mt-0.5 block text-xs muted">{brief(i.why, 160)}</span>}
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
      <SpeakField
        id={id}
        label={prompt}
        placeholder={prompt}
        value={draft.text}
        maxLength={1000}
        onChange={(text) => onDraft({ ...draft, text })}
      />
    </div>
  );
}

/** Drop ticks for suggestions that were accepted or deleted elsewhere. */
function current(draft: Draft, ideas: Idea[]): Draft {
  return { ...draft, accept: draft.accept.filter((t) => ideas.some((i) => i.task_id === t)) };
}

function ProjectIdeas({ project, ideas }: { project: Review["projects"][number]; ideas: Idea[] }) {
  const qc = useQueryClient();
  const [saved, setDraft] = useDraft(`project:${project.id}`);
  const draft = current(saved, ideas);
  const send = useMutation({
    mutationFn: () => api.improve(project.id, { ...draft, text: draft.text.trim() }),
    onSuccess: () => {
      setDraft({ accept: [], text: "" });
      qc.setQueryData(FLASH, `${plural(size(draft), "task")} ready for the agents in ${project.name}.`);
      window.scrollTo(0, 0);
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: ["review"] }),
  });
  const n = size(draft);
  return (
    <section className="space-y-3" aria-labelledby={`ideas-${project.id}`}>
      <h2 id={`ideas-${project.id}`} className="font-semibold">
        {project.name} <span className="text-sm font-normal muted">{plural(ideas.length, "idea")}</span>
      </h2>
      <Improve ideas={ideas} draft={draft} onDraft={setDraft} id={`idea-${project.id}`} prompt={`Your own idea for ${project.name}…`} />
      <Problem error={send.error} />
      {n > 0 && (
        <div className="sticky-send">
          <button type="button" className="btn btn-big btn-primary w-full" disabled={send.isPending} onClick={() => send.mutate()}>
            Give {plural(n, "task")} to the agents
          </button>
        </div>
      )}
    </section>
  );
}

/** Everything finished and everything suggested, per project: made to go through on a phone. */
export function ReviewPage() {
  const review = useReview();
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: api.inbox });
  const [tab, setTab] = useState<"work" | "ideas">(() => (sessionStorage.getItem("surplus.review.tab") === "ideas" ? "ideas" : "work"));
  const [only, setOnly] = useState<string | null>(null);
  useEffect(() => sessionStorage.setItem("surplus.review.tab", tab), [tab]);
  const d = review.data;
  if (!d) return review.error ? <Problem error={review.error} /> : <p className="text-sm muted">Loading…</p>;

  const mine = <T extends { project_id: string }>(xs: T[]) => (only ? xs.filter((x) => x.project_id === only) : xs);
  const runs = mine(byProject(d.runs, d.projects));
  // A waiting run shows its own questions; the rest would otherwise be missed here.
  const questions = mine(inbox.data ?? []).filter((q) => !d.runs.some((r) => r.id === q.run_id));
  const projects = d.projects.filter((p) => !only || p.id === only);
  const count = (id: string) => (tab === "work" ? d.runs : d.ideas).filter((x) => x.project_id === id).length;
  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <h1 className="sr-only">Review</h1>
      <Flash />
      <div className="segments" role="group" aria-label="Show">
        <button type="button" aria-pressed={tab === "work"} onClick={() => setTab("work")}>
          Work done <span className="muted">{d.runs.length}</span>
        </button>
        <button type="button" aria-pressed={tab === "ideas"} onClick={() => setTab("ideas")}>
          Ideas <span className="muted">{d.ideas.length}</span>
        </button>
      </div>
      {d.projects.length > 1 && (
        <div className="chips" role="group" aria-label="Project">
          <button type="button" className="chip" aria-pressed={only === null} onClick={() => setOnly(null)}>
            All
          </button>
          {d.projects.map((p) => (
            <button key={p.id} type="button" className="chip" aria-pressed={only === p.id} onClick={() => setOnly(p.id)}>
              {p.name} <span className="muted">{count(p.id)}</span>
            </button>
          ))}
        </div>
      )}

      {tab === "ideas" ? (
        projects.map((p) => <ProjectIdeas key={p.id} project={p} ideas={d.ideas.filter((i) => i.project_id === p.id)} />)
      ) : (
        <>
          {questions.length > 0 && <ul className="space-y-3">{questions.map((q) => <QuestionCard key={`${q.run_id}-${q.question_id}`} q={q} />)}</ul>}
          {runs.length === 0 && questions.length === 0 && (
            <div className="card space-y-3 p-6 text-center">
              <p className="font-medium">All caught up</p>
              <p className="text-sm muted">Pick the next ideas and the agents have something to do.</p>
              <button type="button" className="btn btn-big" onClick={() => setTab("ideas")}>
                See {plural(d.ideas.length, "idea")}
              </button>
            </div>
          )}
          <ul className="space-y-3">
            {runs.map((r) => {
              const asks = (inbox.data ?? []).filter((q) => q.run_id === r.id).length;
              const ideas = d.ideas.filter((i) => i.run_id === r.id).length;
              return (
                <li key={r.id}>
                  <Link href={`/review/${r.id}`} className="card block space-y-1.5 p-4">
                    <span className="flex items-center gap-2 text-xs muted">
                      <span className="min-w-0 truncate">
                        {r.project_name}
                        {r.ended_at ? ` · ${since(r.ended_at)}` : ""}
                      </span>
                      <span className="ml-auto whitespace-nowrap" style={{ color: "var(--text-primary)" }}>
                        {r.rating && <RatingMark rating={r.rating} />} <CheckMark check={r.check} /> <Tests run={r} />
                      </span>
                    </span>
                    <span className="block font-medium">{r.task_title ?? `Run ${r.id}`}</span>
                    <span className="block text-sm muted">{brief(r.summary, 130)}</span>
                    {(r.merging || r.note) && <span className="block text-xs">{r.merging ? `◐ ${mergeStatus(r)}` : "▲ Not merged yet: have a look"}</span>}
                    {asks + ideas > 0 && (
                      <span className="block text-xs">
                        {[asks && plural(asks, "question"), ideas && plural(ideas, "suggestion")].filter(Boolean).join(" · ")}
                      </span>
                    )}
                  </Link>
                </li>
              );
            })}
          </ul>
          <MergedByItself runs={mine(d.auto_merged)} />
        </>
      )}
    </div>
  );
}

/** What Surplus merged without asking (ADR 0067), with the way back. */
function MergedByItself({ runs }: { runs: AutoMerged[] }) {
  const qc = useQueryClient();
  const undo = useMutation({
    mutationFn: (id: number) => api.runAction(id, "undo"),
    onSettled: () => {
      for (const key of ["review", "runs", "run", "projects", "project"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  if (runs.length === 0 && !undo.error) return null;
  return (
    <section aria-label="Merged by itself" className="space-y-2">
      <h2 className="text-sm font-medium">Merged by itself this week</h2>
      <Problem error={undo.error} />
      <ul className="card divide-y">
        {runs.map((r) => (
          <li key={r.id} className="flex items-start gap-3 p-3 text-sm" style={{ borderColor: "var(--border)" }}>
            <div className="min-w-0 flex-1">
              <Link href={`/runs/${r.id}`} className="font-medium">
                {r.task_title ?? `Run ${r.id}`}
              </Link>
              <span className="block text-xs muted">
                {r.project_name}
                {r.ended_at ? ` · ${since(r.ended_at)}` : ""}
              </span>
              <span className="block muted">{brief(r.summary, 130)}</span>
            </div>
            <button
              type="button"
              className="btn"
              aria-label={`Undo r${r.id}`}
              disabled={undo.isPending}
              onClick={() => confirm(undoQuestion(`r${r.id}`)) && undo.mutate(r.id)}
            >
              Undo
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Points({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <details className="card">
      <summary className="cursor-pointer px-4 py-3 text-sm font-medium">
        {title} <span className="font-normal muted">{items.length}</span>
      </summary>
      <ul className="list-disc space-y-1.5 pb-4 pl-8 pr-4 text-sm">
        {items.map((t, i) => (
          <li key={i} className="break-words">
            {t}
          </li>
        ))}
      </ul>
    </details>
  );
}

/** One finished run on one screen: what it did, what it asks, what to do next, and Merge or Discard. */
export function ReviewRunPage({ id }: { id: number }) {
  const qc = useQueryClient();
  const review = useReview();
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: api.inbox });
  const [saved, setDraft] = useDraft(`run:${id}`);
  const [more, setMore] = useState(false);
  const [merged, setMerged] = useState(false);
  const combining = useRef(false); // newer work was in the way: Claude finishes the merge
  const d = review.data;
  const runs = d ? byProject(d.runs, d.projects) : [];
  const last = useRef<ReviewRun | undefined>(undefined);
  const found = runs.find((r) => r.id === id);
  if (found) last.current = found; // still shown when sending fails after the merge took it off the list
  const run = found ?? last.current;
  const ideas = d?.ideas.filter((i) => i.run_id === id) ?? [];
  const draft = current(saved, ideas);
  const n = size(draft);
  const ids = runs.map((r) => r.id);
  const at = ids.indexOf(id);

  const act = useMutation({
    mutationFn: async (what: "merge" | "discard" | "send") => {
      // Merge first: an agent that picks up a request then starts from this work.
      if (what === "merge" && !merged) {
        combining.current = (await mergeRun(id)).state !== "done";
        setMerged(true);
      }
      if (n > 0 && what !== "discard") await api.improve(run!.project_id, { ...draft, text: draft.text.trim(), run_id: id });
      if (what === "discard") await api.runAction(id, "discard");
    },
    onSuccess: (_, what) => {
      setDraft({ accept: [], text: "" });
      const sent = n > 0 ? `${plural(n, "task")} given to the agents` : "";
      const did = { merge: combining.current ? "Claude combines it with newer work, then merges" : "Merged", discard: "Discarded", send: "" }[what];
      qc.setQueryData(FLASH, `${[did, what === "discard" ? "" : sent].filter(Boolean).join(", ")}: ${run!.task_title ?? `run ${id}`}`);
      if (what !== "send") {
        const next = nextId(ids, id);
        navigate(next === null ? "/review" : `/review/${next}`, true);
      }
    },
    onSettled: () => {
      for (const key of ["review", "runs", "projects", "project", "inbox"]) void qc.invalidateQueries({ queryKey: [key] });
      void qc.invalidateQueries({ queryKey: ["run", id] });
    },
  });

  if (!run) {
    if (!d) return review.error ? <Problem error={review.error} /> : <p className="text-sm muted">Loading…</p>;
    return (
      <div className="card space-y-3 p-6 text-center">
        <p>This run no longer waits for a review.</p>
        <p className="flex justify-center gap-4 text-sm underline">
          <Link href="/review">Back to Review</Link>
          <Link href={`/runs/${id}`}>See run r{id}</Link>
        </p>
      </div>
    );
  }

  const sendOnly = run.merging || run.commits === 0; // Claude already merges it, or there is nothing to merge
  const short = brief(run.summary);
  const questions = (inbox.data ?? []).filter((q) => q.run_id === id);
  const discard = () => {
    const lost = n > 0 ? " What you selected or wrote below is not sent." : "";
    if (confirm(`Discard “${run.task_title ?? `run ${id}`}”? Its branch is deleted.${lost}`)) act.mutate("discard");
  };
  const merge = () => {
    if (sendOnly) return act.mutate("send");
    const warn = run.tests === "fail" ? "Its tests FAIL. " : "";
    if (merged || confirm(`${warn}Merge into ${run.base_branch ?? "the current branch"} of ${run.project_name}?`)) act.mutate("merge");
  };
  return (
    <div className="with-actions mx-auto max-w-2xl space-y-4">
      <div className="flex items-center gap-2 text-sm">
        <Link href="/review" className="btn btn-big" aria-label="Back to Review">
          ‹ Review
        </Link>
        {at >= 0 && (
          <span className="ml-auto flex items-center gap-1">
            <button type="button" className="btn btn-big" aria-label="Previous" disabled={at === 0} onClick={() => navigate(`/review/${ids[at - 1]}`, true)}>
              ‹
            </button>
            <span className="px-1 text-xs muted">
              {at + 1} of {ids.length}
            </span>
            <button type="button" className="btn btn-big" aria-label="Next" disabled={at === ids.length - 1} onClick={() => navigate(`/review/${ids[at + 1]}`, true)}>
              ›
            </button>
          </span>
        )}
      </div>
      <Flash />
      <div>
        <p className="flex items-center gap-2 text-xs muted">
          {run.project_name}
          {run.ended_at ? ` · ${since(run.ended_at)}` : ""}
          <span className="ml-auto" style={{ color: "var(--text-primary)" }}>
            <Tests run={run} />
          </span>
        </p>
        <h1 className="mt-1 text-xl font-semibold leading-snug">{run.task_title ?? `Run ${id}`}</h1>
      </div>
      {(run.merging || run.note) && (
        <p className="card px-4 py-3 text-sm" role="status">
          {run.merging ? `${mergeStatus(run)}. It merges by itself; you get a message when it is done.` : run.note}
        </p>
      )}
      {(run.commits === 0 || run.can_continue) && (
        <p className="card px-4 py-3 text-sm">
          <span aria-hidden style={{ color: "var(--status-warning)" }}>
            ▲
          </span>{" "}
          {run.commits === 0 ? "This run changed nothing, so there is nothing to merge." : "This run stopped early, so the work may be unfinished."}
        </p>
      )}
      <p className="whitespace-pre-wrap break-words">
        {more ? run.summary : short}{" "}
        {short !== run.summary.trim() && (
          <button type="button" className="text-sm underline muted" aria-expanded={more} onClick={() => setMore(!more)}>
            {more ? "Less" : "More"}
          </button>
        )}
      </p>
      <CheckResult check={run.check} />
      <MediaList run={id} items={run.media ?? []} />
      <RateRun run={run} />
      <Points title="What changed" items={run.done} />
      <Points title="Not done" items={run.not_done} />
      {questions.length > 0 && (
        <section className="space-y-2" aria-labelledby="asks">
          <h2 id="asks" className="font-semibold">
            The agent asks
          </h2>
          <ul className="space-y-3">
            {questions.map((q) => (
              <QuestionCard key={q.question_id} q={q} compact />
            ))}
          </ul>
        </section>
      )}
      <section className="space-y-2" aria-labelledby="next">
        <h2 id="next" className="font-semibold">
          Improve next
        </h2>
        <Improve ideas={ideas} draft={draft} onDraft={setDraft} id="improve" prompt="Say or type what should change…" />
        {n > 0 && !merged && !sendOnly && (
          <p className="text-xs muted">
            <button type="button" className="underline" disabled={act.isPending} onClick={() => act.mutate("send")}>
              Send without merging
            </button>{" "}
            · agents then start without this work.
          </p>
        )}
      </section>
      <p className="text-center text-sm">
        <Link href={`/runs/${id}`} className="underline muted">
          Code, log and details
        </Link>
      </p>
      <div className="actions">
        <Problem error={act.error} />
        <div className="mx-auto flex max-w-2xl gap-2">
          {!merged && (
            <button type="button" className="btn btn-big" disabled={act.isPending} onClick={discard}>
              Discard
            </button>
          )}
          <button type="button" className="btn btn-big btn-primary flex-1" disabled={act.isPending || (sendOnly && n === 0)} onClick={merge}>
            {act.isPending ? "Working…" : run.merging && n === 0 ? "Merging…" : merged || (sendOnly && n > 0) ? `Send ${plural(n, "task")}` : n > 0 ? `Merge and send ${plural(n, "task")}` : "Merge"}
          </button>
        </div>
      </div>
    </div>
  );
}
