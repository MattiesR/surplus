import { useQuery } from "@tanstack/react-query";
import { api, type CostModel, type CostModelFit } from "../api/client";
import {
  familyLabel,
  fitConsequence,
  fitReasons,
  fitStatus,
  perMillion,
  r2Verdict,
  windowsSummary,
} from "../lib/costModel";
import { bucketLabel, since } from "../lib/format";

function FitBlock({ fit, model }: { fit: CostModelFit; model: CostModel }) {
  const status = fitStatus(fit);
  const reasons = fitReasons(fit);
  return (
    <div>
      <h3 className="flex items-baseline justify-between gap-2 text-sm font-medium">
        <span>{bucketLabel(fit.bucket)}</span>
        <span className="text-xs font-normal">
          <span aria-hidden style={{ color: status.color }}>
            {status.glyph}
          </span>{" "}
          {status.label}
        </span>
      </h3>
      <p className="mt-1 text-sm">{r2Verdict(fit.r2, model.r2_threshold)}</p>
      <p className="text-sm">{windowsSummary(fit, model.min_windows)}</p>
      <p className="mt-1 text-xs muted">{fitConsequence(fit)}</p>
      <h4 className="mt-2 text-xs muted">Why</h4>
      {reasons.length === 0 ? (
        <p className="text-xs muted">Nothing flagged.</p>
      ) : (
        <ul className="list-disc space-y-0.5 pl-4 text-xs" aria-label={`Reasons for the ${bucketLabel(fit.bucket)} fit`}>
          {reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {fit.coefficients.length > 0 && (
        <table className="mt-2 w-full text-sm tabular-nums">
          <thead>
            <tr className="text-left text-xs muted">
              <th className="font-normal">Model</th>
              <th className="font-normal">% per M tokens</th>
              <th className="font-normal">Source</th>
            </tr>
          </thead>
          <tbody>
            {fit.coefficients.map((c) => (
              <tr key={c.family}>
                <td>{familyLabel(c.family)}</td>
                <td>{perMillion(c.pct_per_weighted_token)}</td>
                <td className={c.source === "fit" ? "" : "muted"}>
                  {c.source === "fit" ? `fit (${c.n_windows} windows)` : "prior"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="mt-1 text-xs muted">Fitted {since(fit.fitted_at)}.</p>
    </div>
  );
}

/** The cost model (plan §5.3, ADR 0009): R², windows left out and why each fit is or is not trusted. */
export function CostModelCard() {
  const q = useQuery({ queryKey: ["cost-model"], queryFn: api.costModel, refetchInterval: 15 * 60_000 });
  const data = q.data;
  return (
    <section className="card p-4" aria-labelledby="cost-model-title">
      <h2 id="cost-model-title" className="mb-1 text-sm font-medium muted">
        Cost model
      </h2>
      <p className="mb-3 text-xs muted">
        How many percent of each limit a million input-token equivalents cost, fitted from your logs and limit
        readings. Refitted every {data?.refit_every_hours ?? 24} h.
      </p>
      {q.error && (
        <p className="text-sm" role="alert">
          <span aria-hidden>▲</span> {q.error.message}
        </p>
      )}
      {data && data.fits.length === 0 && (
        <p className="text-sm muted">No fit yet: it needs limit readings and logged tokens from a few windows.</p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        {data?.fits.map((f) => <FitBlock key={f.bucket} fit={f} model={data} />)}
      </div>
    </section>
  );
}
