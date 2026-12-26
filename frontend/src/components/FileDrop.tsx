import { type DragEvent, useEffect, useRef, useState } from "react";
import type { ReferenceLimits } from "../api/client";
import { accepted, fileSize, pasted, typeNames } from "../lib/references";

const hasFiles = (t: DataTransfer | null): boolean => !!t && [...t.types].includes("Files");
const editable = (t: EventTarget | null): boolean =>
  t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));

/**
 * Add files by drag and drop, with the file picker, by pasting a screenshot anywhere on the page, or with a phone's camera.
 * Show only one at a time: each one listens to the whole page.
 */
export function FileDrop({
  label,
  limits,
  onFiles,
}: {
  label: string;
  limits: ReferenceLimits | undefined;
  onFiles: (files: File[]) => void;
}) {
  const zone = useRef<HTMLDivElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const camera = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const latest = useRef(onFiles);
  useEffect(() => {
    latest.current = onFiles;
  });

  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const files = [...(e.clipboardData?.files ?? [])];
      if (files.length === 0 || e.defaultPrevented) return;
      // In a text field, copied text comes first; and a picture pasted into the chat is not meant for this list.
      if (editable(e.target) && (e.clipboardData!.types.includes("text/plain") || !isNear(e.target as Element, zone.current))) return;
      e.preventDefault();
      latest.current(pasted(files));
    };
    // A file dropped next to the box would replace the dashboard by that file.
    const onDrag = (e: globalThis.DragEvent) => {
      if (!hasFiles(e.dataTransfer) || zone.current?.contains(e.target as Node)) return;
      e.preventDefault();
      e.dataTransfer!.dropEffect = "none";
    };
    document.addEventListener("paste", onPaste);
    window.addEventListener("dragover", onDrag);
    window.addEventListener("drop", onDrag);
    return () => {
      document.removeEventListener("paste", onPaste);
      window.removeEventListener("dragover", onDrag);
      window.removeEventListener("drop", onDrag);
    };
  }, []);

  const drag = (e: DragEvent) => {
    if (!hasFiles(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = "copy";
    setOver(true);
  };
  const input = (ref: typeof picker, name: string, accept: string | undefined, capture: boolean) => (
    <input
      ref={ref}
      type="file"
      hidden
      aria-label={name}
      accept={accept}
      multiple={!capture}
      capture={capture ? "environment" : undefined}
      onChange={(e) => {
        const files = [...(e.target.files ?? [])];
        e.target.value = ""; // so that the same file can be chosen again
        if (files.length > 0) onFiles(files);
      }}
    />
  );

  return (
    <div
      ref={zone}
      role="group"
      aria-label={label}
      className="file-drop"
      data-over={over || undefined}
      onDragEnter={drag}
      onDragOver={drag}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false);
      }}
      onDrop={(e) => {
        setOver(false);
        if (!hasFiles(e.dataTransfer)) return;
        e.preventDefault();
        e.stopPropagation();
        const files = [...e.dataTransfer.files];
        if (files.length > 0) onFiles(files);
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn" onClick={() => picker.current?.click()}>
          Choose files
        </button>
        <button type="button" className="btn touch-only" onClick={() => camera.current?.click()}>
          Take a photo
        </button>
        <span className="mouse-only text-sm muted">or drop them here, or paste a screenshot</span>
      </div>
      {limits && (
        <p className="mt-2 text-xs muted">
          {typeNames(limits)}. Images and PDF up to {fileSize(limits.file_bytes[".png"] ?? 0)}, video up to{" "}
          {fileSize(limits.file_bytes[".mp4"] ?? 0)}.
        </p>
      )}
      {input(picker, "Choose files", limits && accepted(limits), false)}
      {input(camera, "Take a photo", "image/jpeg,image/png", true)}
    </div>
  );
}

/** Whether a field belongs to the same list of files, for example a note. */
const isNear = (field: Element, zone: HTMLElement | null): boolean =>
  !!zone && field.closest("[data-files]") !== null && field.closest("[data-files]") === zone.closest("[data-files]");
