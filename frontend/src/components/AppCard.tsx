import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { canInstall, install, isStandalone, pushState, type PushState, turnOffPush, turnOnPush } from "../lib/app";

const TEXT: Record<PushState, string> = {
  unsupported: "This browser cannot show notifications.",
  "ios-install": "On an iPhone or iPad: tap Share → Add to Home Screen, open Surplus from there, and turn notifications on.",
  blocked: "Notifications are blocked. Allow them for Surplus in this device's settings.",
  off: "Get a notification when a run is ready, an agent has a question, something fails, or a chat answer is done.",
  on: "Notifications are on for this device.",
};

/** The installed app (ADR 0035): install it, turn on notifications, sign in another copy. */
export function AppCard() {
  const qc = useQueryClient();
  const [installable, setInstallable] = useState(canInstall);
  useEffect(() => {
    const on = () => setInstallable(true);
    window.addEventListener("surplus:installable", on);
    return () => window.removeEventListener("surplus:installable", on);
  }, []);
  const state = useQuery({ queryKey: ["push-state"], queryFn: pushState });
  const refresh = () => void qc.invalidateQueries({ queryKey: ["push-state"] });
  const toggle = useMutation({ mutationFn: (on: boolean) => (on ? turnOnPush() : turnOffPush()), onSettled: refresh });
  const test = useMutation({ mutationFn: api.pushTest });
  const code = useMutation({ mutationFn: api.signInCode });
  const s = state.data;
  const error = toggle.error ?? test.error ?? code.error;
  return (
    <section className="card p-4" aria-labelledby="app-title">
      <h2 id="app-title" className="mb-2 text-sm font-medium muted">
        App and notifications
      </h2>
      {s && <p className="text-sm">{TEXT[s]}</p>}
      <div className="mt-2 flex flex-wrap gap-2">
        {installable && !isStandalone() && (
          <button type="button" className="btn" onClick={() => void install().finally(() => setInstallable(canInstall()))}>
            Install the app
          </button>
        )}
        {(s === "off" || s === "on") && (
          <button type="button" className="btn" disabled={toggle.isPending} onClick={() => toggle.mutate(s === "off")}>
            {s === "off" ? "Turn on notifications" : "Turn off"}
          </button>
        )}
        {s === "on" && (
          <button type="button" className="btn" disabled={test.isPending} onClick={() => test.mutate()}>
            Send a test
          </button>
        )}
        {s === "ios-install" && (
          <button type="button" className="btn" disabled={code.isPending} onClick={() => code.mutate()}>
            Get a sign-in code for the app
          </button>
        )}
      </div>
      {code.data && (
        <p className="mt-2 text-sm">
          If the app asks you to sign in, paste this within 5 minutes:{" "}
          <code className="break-all select-all">{code.data.code}</code>{" "}
          <button type="button" className="btn" onClick={() => void navigator.clipboard.writeText(code.data.code)}>
            Copy
          </button>
        </p>
      )}
      {test.isSuccess && (
        <p className="mt-2 text-sm" role="status">
          Sent.
        </p>
      )}
      {error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {error.message}
        </p>
      )}
    </section>
  );
}
