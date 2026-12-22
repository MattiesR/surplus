import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type PairCode } from "../api/client";
import { phoneStatus, testSent } from "../lib/phone";

/** Telegram on the phone (ADR 0026): status, a one-time pairing code, a test message, unpair. */
export function PhoneCard() {
  const qc = useQueryClient();
  const tg = useQuery({ queryKey: ["telegram"], queryFn: api.telegram, refetchInterval: 15_000 });
  const [code, setCode] = useState<PairCode | null>(null);
  const pair = useMutation({ mutationFn: api.telegramPair, onSuccess: setCode });
  const test = useMutation({ mutationFn: api.telegramTest });
  const unpair = useMutation({
    mutationFn: api.telegramUnpair,
    onSuccess: (data) => {
      setCode(null);
      test.reset();
      qc.setQueryData(["telegram"], data);
    },
  });
  const t = tg.data;
  const error = pair.error ?? unpair.error;
  return (
    <section className="card p-4" aria-labelledby="phone-title">
      <h2 id="phone-title" className="mb-2 text-sm font-medium muted">
        Phone (Telegram)
      </h2>
      {t && <p className="text-sm">{phoneStatus(t)}</p>}
      {t?.token_set && !t.paired && (
        <div className="mt-2">
          <button type="button" className="btn" disabled={pair.isPending} onClick={() => pair.mutate()}>
            {code ? "New code" : "Get a pairing code"}
          </button>
          {code && (
            <p className="mt-2 text-sm">
              Send <code>/pair {code.code}</code> to your bot before{" "}
              {new Date(code.expires_at).toLocaleTimeString()}.
            </p>
          )}
        </div>
      )}
      {t && (
        <div className="mt-2 flex flex-wrap gap-2">
          {/* Always offered: without a token or a paired chat, the server's answer says what is missing. */}
          <button type="button" className="btn" disabled={test.isPending} onClick={() => test.mutate()}>
            {test.isPending ? "Sending…" : "Send a test message"}
          </button>
          {t.paired && (
            <button type="button" className="btn" disabled={unpair.isPending} onClick={() => unpair.mutate()}>
              Unpair
            </button>
          )}
        </div>
      )}
      {test.data && (
        <p className="mt-2 text-sm" role="status">
          {testSent(test.data)}
        </p>
      )}
      {test.error && (
        <p className="mt-2 text-sm" role="alert">
          <span aria-hidden>▲</span> {test.error.message}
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
