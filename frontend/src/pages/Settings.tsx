import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api } from "../api/client";
import { AppCard } from "../components/AppCard";
import { ControlCard } from "../components/Control";
import { CostModelCard } from "../components/CostModel";
import { CostModelHistoryCard } from "../components/CostModelHistory";
import { ForecastBacktestCard } from "../components/ForecastBacktest";
import { ForecastContextCard } from "../components/ForecastContext";
import { ForecastModelCard } from "../components/ForecastModel";
import { CalibrateCard, SourcesCard } from "../components/Panels";
import { PhoneCard } from "../components/Phone";
import { QuietModesCard } from "../components/QuietModes";
import { WeeklyTargetCard } from "../components/WeeklyTarget";
import { WorkingHoursCard } from "../components/WorkingHours";
import { useNow } from "../lib/useNow";

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-3 text-xl font-semibold">{title}</h2>
      <div className="grid gap-4 md:grid-cols-2">{children}</div>
    </section>
  );
}

const Wide = ({ children }: { children: ReactNode }) => <div className="md:col-span-2">{children}</div>;

/** Everything you set once, and the checks behind the plan. What changes during the day is on the dashboard. */
export function SettingsPage() {
  const qc = useQueryClient();
  const now = useNow();
  const status = useQuery({ queryKey: ["status"], queryFn: api.status, refetchInterval: 60_000 });
  const manual = useMutation({
    mutationFn: ({ bucket, value }: { bucket: string; value: number }) => api.manual(bucket, value),
    onSettled: () => {
      for (const key of ["status", "week", "plan", "control"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  return (
    <div className="mx-auto max-w-4xl space-y-12">
      <h1 className="calm-h1">Settings</h1>
      <Group title="Agent runs">
        <Wide>
          <ControlCard now={now} />
        </Wide>
      </Group>
      <Group title="Your time">
        <WorkingHoursCard />
        <QuietModesCard />
        <ForecastContextCard />
      </Group>
      <Group title="Limits and forecast">
        <WeeklyTargetCard />
        <ForecastModelCard />
        <CalibrateCard busy={manual.isPending} onSubmit={(bucket, value) => manual.mutate({ bucket, value })} />
      </Group>
      <Group title="Devices and checks">
        <PhoneCard />
        <AppCard />
        <SourcesCard sources={status.data?.sources ?? []} />
        <Wide>
          <ForecastBacktestCard />
        </Wide>
        <Wide>
          <CostModelCard />
        </Wide>
        <Wide>
          <CostModelHistoryCard />
        </Wide>
      </Group>
    </div>
  );
}
