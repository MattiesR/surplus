import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { api, type Media } from "../api/client";
import { mediaKind, mediaUrl } from "../lib/media";

/** Covers the whole window until it is closed (button, Escape or the phone's back gesture). */
function FullScreen({ label, onClose, children }: { label: string; onClose: () => void; children: ReactNode }) {
  const box = useRef<HTMLDialogElement>(null);
  useEffect(() => box.current?.showModal(), []);
  return (
    <dialog ref={box} className="viewer" aria-label={label} onClose={onClose}>
      <div className="viewer-bar">
        <p className="min-w-0 flex-1 break-words text-sm">{label}</p>
        <button type="button" className="btn btn-big" onClick={() => box.current?.close()}>
          Close
        </button>
      </div>
      <div className="viewer-body">{children}</div>
    </dialog>
  );
}

const RUN_FILES = "Files of old runs are deleted after 90 days.";

function Missing({ file, hint = RUN_FILES }: { file: string; hint?: string }) {
  return (
    <p className="break-words text-sm muted">
      <span aria-hidden>▲</span> {file} is missing or cannot be shown. {hint}
    </p>
  );
}

/** `hint`: what to say when the file cannot be shown, for files that are not from a run. */
interface Shown {
  url: string;
  file: string;
  label: string;
  hint?: string;
}

export function Picture({ url, file, label, hint }: Shown) {
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  if (failed) return <Missing file={file} hint={hint} />;
  return (
    <>
      <button type="button" className="media-open" title="Open full screen" onClick={() => setOpen(true)}>
        <img src={url} alt={label} loading="lazy" onError={() => setFailed(true)} />
      </button>
      {open && (
        <FullScreen label={label} onClose={() => setOpen(false)}>
          <img src={url} alt={label} />
        </FullScreen>
      )}
    </>
  );
}

export function Video({ url, file, label, hint }: Shown) {
  const [failed, setFailed] = useState(false);
  if (failed) return <Missing file={file} hint={hint} />;
  // Never `autoPlay`: a video must not make a sound before the user starts it.
  return <video src={url} controls playsInline preload="metadata" aria-label={label} onError={() => setFailed(true)} />;
}

/** An agent's page (ADR 0056): never add `allow-same-origin`, or it could use the dashboard as the user. */
const Page = ({ url, label }: { url: string; label: string }) => (
  <iframe src={url} title={label} sandbox="allow-scripts" referrerPolicy="no-referrer" loading="lazy" />
);

/** A frame or a link does not tell when its file is gone, so ask first. */
function PageOrDocument({ url, file, label }: Shown) {
  const [open, setOpen] = useState(false);
  const there = useQuery({ queryKey: ["media", url], queryFn: () => api.mediaExists(url), retry: false });
  if (there.data === false || (there.error && !there.data)) return <Missing file={file} />;
  if (!there.data) return <p className="text-sm muted">Loading…</p>;
  if (mediaKind(file) === "document") {
    return (
      <a className="btn inline-block" href={url} target="_blank" rel="noreferrer" aria-label={`Open PDF: ${label}`}>
        Open PDF
      </a>
    );
  }
  return (
    <>
      <Page url={url} label={label} />
      <button type="button" className="btn mt-2" aria-label={`Full screen: ${label}`} onClick={() => setOpen(true)}>
        Full screen
      </button>
      {open && (
        <FullScreen label={label} onClose={() => setOpen(false)}>
          <Page url={url} label={label} />
        </FullScreen>
      )}
    </>
  );
}

function Item({ run, item }: { run: number; item: Media }) {
  const props = { url: mediaUrl(run, item.file), file: item.file, label: item.caption || item.file };
  const kind = mediaKind(item.file);
  return (
    <figure className="media">
      {kind === "image" ? <Picture {...props} /> : kind === "video" ? <Video {...props} /> : <PageOrDocument {...props} />}
      <figcaption className="mt-1 break-words text-xs muted">{props.label}</figcaption>
    </figure>
  );
}

/** Files a run handed over, next to each other where there is room. Nothing at all when there are none. */
export function MediaList({ run, items }: { run: number; items: Media[] }) {
  if (items.length === 0) return null;
  return (
    <div className="media-grid">
      {items.map((m, i) => (
        <Item key={`${i}-${m.file}`} run={run} item={m} />
      ))}
    </div>
  );
}
