/** Dictation through the browser's own speech recognition (ADR 0036). */
import { useEffect, useRef, useState } from "react";

type Recognition = {
  lang: string;
  interimResults: boolean;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

function recognizer(): (new () => Recognition) | undefined {
  const w = window as unknown as Record<string, (new () => Recognition) | undefined>;
  return w.SpeechRecognition ?? w.webkitSpeechRecognition;
}

/** Add spoken words after what was typed, with one space and nothing else changed. */
export function joinSpeech(before: string, spoken: string): string {
  const said = spoken.trim();
  if (!said) return before;
  return before && !/\s$/.test(before) ? `${before} ${said}` : before + said;
}

/** What to do when dictation does not work here. iPhone apps from the Home Screen often refuse it. */
export function speechProblem(error: string): string | null {
  if (error === "aborted") return null;
  if (error === "no-speech") return "Nothing heard. Tap the microphone and speak.";
  if (error === "not-allowed") return "The microphone is blocked. Allow it for Surplus, or use the microphone on your keyboard.";
  return "Tap the microphone on your keyboard to speak.";
}

export function useSpeech(value: string, onChange: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const rec = useRef<Recognition | null>(null);
  const change = useRef(onChange);
  change.current = onChange;
  useEffect(() => () => rec.current?.abort(), []);
  // Sent while still listening: late words must not fill the emptied box again.
  useEffect(() => {
    if (!value) rec.current?.abort();
  }, [value]);

  const toggle = (): boolean => {
    if (listening) {
      rec.current?.stop();
      return true;
    }
    const Rec = recognizer();
    if (!Rec) {
      setProblem(speechProblem("unsupported"));
      return false;
    }
    const r = new Rec();
    rec.current = r;
    r.lang = navigator.language;
    r.interimResults = true;
    r.onresult = (e) => change.current(joinSpeech(value, Array.from(e.results, (x) => x[0]!.transcript).join("")));
    r.onerror = (e) => setProblem(speechProblem(e.error));
    r.onend = () => setListening(false);
    setProblem(null);
    try {
      r.start();
      setListening(true);
      return true;
    } catch {
      setProblem(speechProblem("unsupported"));
      return false;
    }
  };
  return { listening, problem, toggle, stop: () => rec.current?.abort() };
}
