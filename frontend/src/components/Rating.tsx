import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, type Rating, type Run } from "../api/client";

export const RATINGS: Record<Rating, { icon: string; label: string }> = {
  good: { icon: "👍", label: "Good" },
  bad: { icon: "👎", label: "Bad" },
};

/** A run's rating in a list: the icon, with its word for screen readers. */
export function RatingMark({ rating }: { rating: Rating }) {
  const { icon, label } = RATINGS[rating];
  return (
    <span role="img" aria-label={`Rated ${label.toLowerCase()}`} title={`You rated it ${label.toLowerCase()}`}>
      {icon}
    </span>
  );
}

/** 👍/👎 for a run that has ended (plan §10.2). Pressing the chosen one again takes the rating back. */
export function RateRun({ run }: { run: Pick<Run, "id" | "rating"> }) {
  const qc = useQueryClient();
  const rate = useMutation({
    mutationFn: (rating: Rating | null) => api.rateRun(run.id, rating),
    onSettled: () =>
      Promise.all([["run", run.id], ["runs"], ["review"]].map((queryKey) => qc.invalidateQueries({ queryKey }))),
  });
  return (
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Rate this run">
      {(Object.keys(RATINGS) as Rating[]).map((r) => (
        <button
          key={r}
          type="button"
          className="btn btn-rate"
          aria-pressed={run.rating === r}
          disabled={rate.isPending}
          onClick={() => rate.mutate(run.rating === r ? null : r)}
        >
          <span aria-hidden>{RATINGS[r].icon}</span> {RATINGS[r].label}
        </button>
      ))}
      {rate.error && (
        <span role="alert" className="text-sm">
          <span aria-hidden style={{ color: "var(--status-critical)" }}>
            ▲
          </span>{" "}
          {rate.error.message}
        </span>
      )}
    </div>
  );
}
