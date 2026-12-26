import { splitNdjson, type ChatEvent, type ChatModel } from "../lib/chat";
import type { ForecastRisk } from "../lib/forecastRisk";
import type { components } from "./schema";

type S = components["schemas"];
export type Status = S["StatusOut"];
export type Restart = NonNullable<Status["restart"]>;
export type Rebuild = NonNullable<Status["rebuild"]>;
export type Bucket = S["BucketOut"];
export type SeriesPoint = S["SeriesPointOut"];
export type Source = S["SourceOut"];
export type ProjectCard = S["ProjectCard"];
export type ProjectDetail = S["ProjectDetail"];
export type Task = S["TaskOut"];
export type CreateProject = S["CreateProjectIn"];
export type GoalIn = S["GoalIn"];
export type SettingsPatch = S["SettingsIn"];
export type TaskPatch = S["TaskPatch"];
export type TaskIn = S["TaskIn"];
export type SystemInfo = S["SystemOut"];
export type Run = S["RunOut"];
export type Rating = NonNullable<Run["rating"]>;
export type RunDetail = S["RunDetailOut"];
export type RunLogEntry = S["LogEntryOut"];
export type TaskOrder = S["Order"];
export type AutoMerged = S["AutoMergedOut"];
export type Check = S["Check"];
export type RunReport = S["RunReport"];
export type Preflight = S["PreflightOut"];
export type RunIn = S["RunIn"];
export type Effort = NonNullable<RunIn["effort"]>;
export type FeedbackFormat = ProjectDetail["feedback_format"];
export const EFFORTS: Effort[] = ["low", "medium", "high", "xhigh", "max"];
export type Control = S["ControlOut"];
export type PlanOut = S["PlanOut"];
export type CostModel = S["CostModelOut"];
export type CostModelFit = S["CostModelFitOut"];
export type CostModelHistory = S["CostModelHistoryOut"];
export type Preferences = S["PreferencesOut"];
export type ForecastModel = S["ForecastModelOut"];
export type NearTerm = S["NearTermOut"];
export type Insights = S["InsightsOut"];
export type Utilisation = S["UtilisationOut"];
export type WeekUse = S["WeekUseOut"];
export type AgentWork = S["WorkOut"];
export type InboxQuestion = S["QuestionOut"];
export type Media = S["Media"];
export type Reference = S["ReferenceOut"];
export type References = S["ReferencesOut"];
export type ReferenceLimits = S["LimitsOut"];
export type Backtest = S["BacktestOut"];
export type ForecastContext = S["ForecastContextOut"];
export type DayRange = S["DayRangeModel"];
export type BucketBacktest = S["BucketBacktestOut"];
export type DocName = "project" | "goals" | "backlog" | "decisions";
export type ChatInfo = S["ChatInfoOut"];
export type ChatSummary = S["ChatSummaryOut"];
export type Chat = S["ChatOut"];
export type BrowserChat = Required<Omit<S["BrowserChatIn"], "messages">> & {
  messages: Required<S["BrowserMessageIn"]>[];
};
export type Review = S["ReviewOut"];
export type ReviewRun = S["ReviewRunOut"];
export type Idea = S["IdeaOut"];
export type Telegram = S["TelegramOut"];
export type PairCode = S["PairCodeOut"];
export type TelegramTest = S["TelegramTestOut"];

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public line: number | null = null,
    public currentHash: string | null = null,
    public problems: string[] = [],
  ) {
    super(message);
  }
  get isConflict(): boolean {
    return this.status === 409;
  }
}

function csrfToken(): string {
  const match = document.cookie.match(/(?:^|;\s*)surplus_csrf=([^;]+)/);
  return match?.[1] ?? "";
}

async function send(path: string, init: RequestInit): Promise<Response> {
  const method = init.method ?? "GET";
  const headers = new Headers(init.headers);
  if (method !== "GET") headers.set("x-csrf-token", csrfToken());
  if (init.body) headers.set("content-type", "application/json");
  const res = await fetch(path, { ...init, headers, credentials: "same-origin" });
  if (!res.ok) throw await toApiError(res);
  return res;
}

const toApiError = async (res: Response): Promise<ApiError> =>
  apiError(res.status, res.statusText, await res.json().catch(() => null));

function apiError(status: number, statusText: string, json: any): ApiError {
  const body = json && typeof json === "object" ? json : { detail: statusText };
  // FastAPI puts structured errors (e.g. run preflight problems) inside `detail`.
  const nested = body.detail && typeof body.detail === "object" && !Array.isArray(body.detail) ? body.detail : null;
  const problems: string[] = nested?.problems ?? body.problems ?? [];
  const detail = Array.isArray(body.detail)
    ? body.detail.map((d: { msg?: string }) => d.msg).join("; ")
    : nested
      ? [String(nested.detail ?? "request failed"), ...problems].join(": ")
      : String(body.detail ?? statusText);
  return new ApiError(status, detail, body.line ?? null, body.current_hash ?? null, problems);
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await send(path, init);
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export type ChatTurn = {
  message: string;
  model: ChatModel;
  chat_id: string;
  new_chat: boolean;
  page: string;
  project: string;
};

/**
 * Ask a question, or follow a running answer again by its id (ADR 0035): calls `onEvent` for each NDJSON event
 * until the stream ends. Aborting only stops listening; `api.chatStop` stops the answer.
 */
export async function streamChat(
  turn: ChatTurn | string,
  signal: AbortSignal,
  onEvent: (ev: ChatEvent) => void,
): Promise<void> {
  const res =
    typeof turn === "string"
      ? await send(`/api/chat/turns/${enc(turn)}`, { signal })
      : await send("/api/chat", { method: "POST", body: JSON.stringify(turn), signal });
  if (!res.body) throw new ApiError(500, "the server sent no answer");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const { events, rest } = splitNdjson(done ? buffer + "\n" : buffer);
    buffer = rest;
    events.forEach(onEvent);
    if (done) return;
  }
}

const referencePath = (id: string, name: string | null, query: Record<string, string | null>): string => {
  const given = Object.entries(query).filter((q): q is [string, string] => !!q[1]);
  const search = given.map(([k, v]) => `${k}=${enc(v)}`).join("&");
  return `/api/projects/${enc(id)}/references${name === null ? "" : `/${enc(name)}`}${search && `?${search}`}`;
};

/** Where a reference file can be seen. The time makes sure that a new file with an old name is not shown from memory. */
export const referenceUrl = (id: string, f: Reference): string =>
  referencePath(id, f.name, { task_id: f.task_id, v: f.modified_at });

export interface ReferenceUpload {
  projectId: string;
  taskId: string | null; // null: for the whole project
  file: File;
  note: string;
}

/** Send one file. `fetch` cannot tell how far an upload is, so this uses XMLHttpRequest. */
export function uploadReference(
  { projectId, taskId, file, note }: ReferenceUpload,
  onProgress: (sent: number) => void, // 0..1
  signal: AbortSignal,
): Promise<Reference> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", referencePath(projectId, null, { name: file.name, task_id: taskId, note }));
    xhr.setRequestHeader("x-csrf-token", csrfToken());
    xhr.setRequestHeader("content-type", "application/octet-stream");
    xhr.upload.onprogress = (e) => e.lengthComputable && e.total > 0 && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        // not from Surplus itself; the status says enough
      }
      if (xhr.status === 201 && body) resolve(body as Reference);
      else reject(apiError(xhr.status, xhr.statusText || `error ${xhr.status}`, body));
    };
    xhr.onerror = () => reject(new Error("the connection to Surplus was lost"));
    xhr.onabort = () => reject(new DOMException("cancelled", "AbortError"));
    signal.addEventListener("abort", () => xhr.abort());
    xhr.send(file);
  });
}

const json = (method: string, body: unknown): RequestInit => ({ method, body: JSON.stringify(body) });
const enc = encodeURIComponent;

export const api = {
  status: () => request<Status>("/api/status"),
  week: () => request<SeriesPoint[]>("/api/usage/week"),
  probe: () => request<{ readings: number }>("/api/probe", { method: "POST" }),
  manual: (bucket: string, used_pct: number) => request<Bucket>("/api/limits/manual", json("POST", { bucket, used_pct })),

  projects: () => request<ProjectCard[]>("/api/projects"),
  project: (id: string) => request<ProjectDetail>(`/api/projects/${enc(id)}`),
  createProject: (body: CreateProject) => request<ProjectDetail>("/api/projects", json("POST", body)),
  writeDoc: (id: string, doc: DocName, content: string, base_hash: string) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/docs/${doc}`, json("PUT", { content, base_hash })),
  writeDescription: (id: string, body: string, base_hash: string) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/description`, json("PUT", { body, base_hash })),
  chatInfo: () => request<ChatInfo>("/api/chat"),
  chats: () => request<ChatSummary[]>("/api/chats"),
  chat: (id: string) => request<Chat>(`/api/chats/${enc(id)}`),
  chatDelete: (id: string) => request<void>(`/api/chats/${enc(id)}`, { method: "DELETE" }),
  chatImport: (chat: BrowserChat) => request<S["BrowserChatOut"]>("/api/chats/import", json("POST", chat)),
  chatStop: (turnId: string) => request<void>(`/api/chat/turns/${enc(turnId)}/stop`, { method: "POST" }),
  chatSeen: (turnId: string) => request<void>(`/api/chat/turns/${enc(turnId)}/seen`, { method: "POST" }),
  pushKey: () => request<S["PushKeyOut"]>("/api/push"),
  pushSubscribe: (body: S["PushSubscriptionIn"]) => request<S["PushOut"]>("/api/push/subscribe", json("POST", body)),
  pushUnsubscribe: (endpoint: string) => request<S["PushOut"]>("/api/push/unsubscribe", json("POST", { endpoint })),
  pushTest: () => request<S["PushOut"]>("/api/push/test", { method: "POST" }),
  signInCode: () => request<S["LoginCodeOut"]>("/api/auth/code?phone=true", { method: "POST" }),
  updateSettings: (id: string, body: SettingsPatch) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/settings`, json("PATCH", body)),
  addTask: (id: string, body: TaskIn) => request<{ hash: string }>(`/api/projects/${enc(id)}/backlog`, json("POST", body)),
  addTasks: (id: string, tasks: S["NewTaskIn"][], decided: S["DecidedIn"][]) =>
    request<S["TasksAddedOut"]>(`/api/projects/${enc(id)}/backlog/tasks`, json("POST", { tasks, decided })),
  updateTask: (id: string, taskId: string, body: TaskPatch) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/backlog/${enc(taskId)}`, json("PATCH", body)),
  deleteTask: (id: string, taskId: string, base_hash: string) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/backlog/${enc(taskId)}?base_hash=${enc(base_hash)}`, {
      method: "DELETE",
    }),
  reorderTasks: (id: string, ids: string[], base_hash: string) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/backlog/reorder`, json("POST", { ids, base_hash })),
  decideProposals: (id: string, body: S["ProposalsIn"]) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/backlog/proposals`, json("POST", body)),
  suggestOrder: (id: string) => request<TaskOrder>(`/api/projects/${enc(id)}/backlog/order`, { method: "POST" }),
  addLinks: (id: string, links: S["LinkIn"][]) =>
    request<{ hash: string }>(`/api/projects/${enc(id)}/backlog/links`, json("POST", { links })),
  assist: (name: string, description: string, goals: string[]) =>
    request<{ goals: GoalIn[] }>("/api/assist/acceptance", json("POST", { name, description, goals })),
  system: () => request<SystemInfo>("/api/system"),
  references: (id: string) => request<References>(referencePath(id, null, {})),
  noteReference: (id: string, f: Pick<Reference, "name" | "task_id">, note: string) =>
    request<Reference>(referencePath(id, f.name, {}) + `/note${f.task_id ? `?task_id=${enc(f.task_id)}` : ""}`, json("PUT", { note })),
  deleteReference: (id: string, f: Pick<Reference, "name" | "task_id">) =>
    request<void>(referencePath(id, f.name, { task_id: f.task_id }), { method: "DELETE" }),

  runs: (projectId?: string) => request<Run[]>(`/api/runs${projectId ? `?project_id=${enc(projectId)}` : ""}`),
  /** The runs of all projects, newest first; enough for the busiest week. */
  recentRuns: () => request<Run[]>("/api/runs?limit=500"),
  run: (id: number) => request<RunDetail>(`/api/runs/${id}`),
  runLog: (id: number, after = 0) => request<RunLogEntry[]>(`/api/runs/${id}/log?after=${after}`),
  runDiff: (id: number) => request<{ text: string; truncated: boolean }>(`/api/runs/${id}/diff`),
  preflight: (body: RunIn) => request<Preflight>("/api/runs/preflight", json("POST", body)),
  startRun: (body: RunIn) => request<Run>("/api/runs", json("POST", body)),
  rateRun: (id: number, rating: Rating | null) => request<Run>(`/api/runs/${id}/rating`, json("PUT", { rating })),
  continueRun: (id: number, maxFiveHourPct: number) =>
    request<Run>(`/api/runs/${id}/continue`, json("POST", { max_five_hour_pct: maxFiveHourPct })),
  plan: () => request<PlanOut>("/api/plan"),
  costModel: () => request<CostModel>("/api/cost-model"),
  costModelHistory: () => request<CostModelHistory>("/api/cost-model/history"),
  backtest: () => request<Backtest>("/api/forecast/backtest"),
  runBacktest: () => request<Backtest>("/api/forecast/backtest/run", { method: "POST" }),
  preferences: () => request<Preferences>("/api/preferences"),
  setPreferences: (body: S["PreferencesIn"]) => request<Preferences>("/api/preferences", json("PUT", body)),
  forecastModel: () => request<ForecastModel>("/api/forecast/model"),
  setForecastModel: (model: "v1" | "v2") =>
    request<ForecastModel>("/api/forecast/model", json("PUT", { model })),
  setWeeklyTarget: (target: number) =>
    request<Preferences>("/api/preferences/weekly-target", json("PUT", { target })),
  setForecastRisk: (risk: ForecastRisk) =>
    request<Preferences>("/api/preferences/forecast-risk", json("PUT", { risk })),
  review: () => request<Review>("/api/review"),
  improve: (projectId: string, body: { accept: string[]; text: string; run_id?: number }) =>
    request<S["ImproveOut"]>(`/api/projects/${enc(projectId)}/improve`, json("POST", body)),
  insights: (weeks: number) => request<Insights>(`/api/insights?weeks=${weeks}`),
  utilisation: (weeks: number) => request<Utilisation>(`/api/insights/utilisation?weeks=${weeks}`),
  inbox: () => request<InboxQuestion[]>("/api/inbox"),
  answer: (body: S["AnswerIn"]) => request<InboxQuestion[]>("/api/inbox/answer", json("POST", body)),
  /** Whether a file of a run can be loaded; asks for its first byte only. */
  mediaExists: async (url: string) => (await fetch(url, { headers: { Range: "bytes=0-0" }, credentials: "same-origin" })).ok,
  runPrompt: (id: number) => request<{ text: string }>(`/api/runs/${id}/prompt`),
  control: () => request<Control>("/api/control"),
  pause: (duration: string | null, reason = "") =>
    request<Control>("/api/control/pause", json("POST", duration ? { duration, reason } : { reason })),
  resume: () => request<Control>("/api/control/resume", { method: "POST" }),
  setAuto: (enabled: boolean) => request<Control>("/api/control/auto", json("POST", { enabled })),
  setResetMessage: (enabled: boolean) => request<Control>("/api/control/reset-message", json("POST", { enabled })),
  setWhileActive: (enabled: boolean) => request<Control>("/api/control/while-active", json("POST", { enabled })),
  setParallel: (runs: number) => request<Control>("/api/control/parallel", json("POST", { runs })),
  telegram: () => request<Telegram>("/api/telegram"),
  telegramPair: () => request<PairCode>("/api/telegram/pair", { method: "POST" }),
  telegramUnpair: () => request<Telegram>("/api/telegram/pair", { method: "DELETE" }),
  setQuietHours: (spec: string | null) => request<Control>("/api/control/quiet-hours", json("PUT", { spec })),
  setHoliday: (body: S["HolidayIn"]) => request<Control>("/api/control/holiday", json("PUT", body)),
  clearHoliday: () => request<Control>("/api/control/holiday", { method: "DELETE" }),
  forecastContext: () => request<ForecastContext>("/api/forecast/context"),
  addDaysOff: (body: DayRange) => request<ForecastContext>("/api/forecast/days-off", json("POST", body)),
  removeDaysOff: (r: DayRange) =>
    request<ForecastContext>(`/api/forecast/days-off?first_day=${enc(r.first_day)}&last_day=${enc(r.last_day)}`, {
      method: "DELETE",
    }),
  refreshCalendar: () => request<ForecastContext>("/api/forecast/calendar/refresh", { method: "POST" }),
  telegramTest: () => request<TelegramTest>("/api/telegram/test", { method: "POST" }),
  runAction: (id: number, action: "stop" | "cancel" | "discard" | "undo") => request<Run>(`/api/runs/${id}/${action}`, { method: "POST" }),
  merge: (id: number, saveLocal = false) => request<Run>(`/api/runs/${id}/merge?save_local=${saveLocal}`, { method: "POST" }),
};
