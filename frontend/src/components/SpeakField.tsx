import { type KeyboardEvent, type Ref, useImperativeHandle, useRef } from "react";
import { useSpeech } from "../lib/speech";

/** A text box you can also talk to. Without speech recognition it points to the keyboard's own microphone. */
export function SpeakField(props: {
  id: string;
  label: string;
  value: string;
  onChange: (text: string) => void;
  placeholder: string;
  maxLength: number;
  rows?: number;
  onKeyDown?: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
  ref?: Ref<HTMLTextAreaElement>;
}) {
  const field = useRef<HTMLTextAreaElement>(null);
  useImperativeHandle(props.ref, () => field.current!);
  const speech = useSpeech(props.value, (t) => props.onChange(t.slice(0, props.maxLength)));
  return (
    <div>
      <label htmlFor={props.id} className="sr-only">
        {props.label}
      </label>
      <div className="relative">
        <textarea
          id={props.id}
          ref={field}
          className="field w-full resize-none text-sm"
          style={{ paddingRight: "3.25rem" }}
          rows={props.rows ?? 3}
          placeholder={speech.listening ? "Listening…" : props.placeholder}
          value={props.value}
          maxLength={props.maxLength}
          onChange={(e) => {
            speech.stop(); // typing wins over words still being recognised
            props.onChange(e.target.value);
          }}
          onKeyDown={props.onKeyDown}
        />
        <button
          type="button"
          className="mic"
          aria-pressed={speech.listening}
          aria-label={speech.listening ? "Stop listening" : "Speak"}
          onClick={() => {
            if (!speech.toggle()) field.current?.focus();
          }}
        >
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <rect x="9" y="3" width="6" height="11" rx="3" />
            <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
          </svg>
        </button>
      </div>
      {speech.problem && (
        <p className="mt-1 text-xs muted" role="status">
          {speech.problem}
        </p>
      )}
    </div>
  );
}
