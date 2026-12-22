/** The installed app (ADR 0035): service worker, install prompt and notifications of this device. */
import { api } from "../api/client";

type InstallPrompt = Event & { prompt: () => Promise<unknown> };
let installPrompt: InstallPrompt | null = null;

export function registerApp(): void {
  if (!("serviceWorker" in navigator) || import.meta.env.DEV) return;
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    installPrompt = e as InstallPrompt;
    window.dispatchEvent(new Event("surplus:installable"));
  });
  void navigator.serviceWorker.register("/sw.js").catch(() => undefined);
}

export const canInstall = (): boolean => installPrompt !== null;

export async function install(): Promise<void> {
  const prompt = installPrompt;
  installPrompt = null; // the browser accepts each prompt once
  await prompt?.prompt();
}

export type PushState = "unsupported" | "ios-install" | "blocked" | "off" | "on";

/** Why notifications can or cannot be turned on here. iPhones allow them only from the Home Screen app. */
export function pushSupport(ua: string, standalone: boolean, hasPush: boolean, permission: string): PushState | null {
  if (/iPhone|iPad/.test(ua) && !standalone) return "ios-install";
  if (!hasPush) return "unsupported";
  return permission === "denied" ? "blocked" : null;
}

export const isStandalone = (): boolean => window.matchMedia("(display-mode: standalone)").matches;

export async function pushState(): Promise<PushState> {
  const hasPush = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const why = pushSupport(navigator.userAgent, isStandalone(), hasPush, hasPush ? Notification.permission : "");
  if (why) return why;
  const reg = await navigator.serviceWorker.getRegistration();
  return (await reg?.pushManager.getSubscription()) ? "on" : "off";
}

export function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
  const raw = atob(base64url.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

/** Call from a tap: browsers only ask for permission then. Also re-sends an existing subscription to the server. */
export async function turnOnPush(): Promise<void> {
  if ((await Notification.requestPermission()) !== "granted") {
    throw new Error("Notifications are blocked. Allow them for Surplus in your phone's settings.");
  }
  const { public_key } = await api.pushKey();
  const reg = await navigator.serviceWorker.ready;
  const old = await reg.pushManager.getSubscription();
  await old?.unsubscribe();
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(public_key) });
  const { endpoint, keys } = sub.toJSON();
  try {
    await api.pushSubscribe({ endpoint: endpoint!, p256dh: keys!.p256dh!, auth: keys!.auth! });
  } catch (err) {
    await sub.unsubscribe(); // never show "on" for a device the server does not know
    throw err;
  }
}

export async function turnOffPush(): Promise<void> {
  const reg = await navigator.serviceWorker.getRegistration();
  const sub = await reg?.pushManager.getSubscription();
  if (!sub) return;
  await api.pushUnsubscribe(sub.endpoint);
  await sub.unsubscribe();
}

/** A pasted sign-in link or bare code → the code, or null. */
export function signInCode(text: string): string | null {
  const t = text.trim();
  return /[?&]code=([\w-]+)/.exec(t)?.[1] ?? (/^[\w-]{20,128}$/.test(t) ? t : null);
}
