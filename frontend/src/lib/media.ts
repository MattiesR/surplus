import type { Media } from "../api/client";

export type MediaKind = "image" | "video" | "page" | "document" | "text";

const KINDS: Record<string, MediaKind> = {
  mp4: "video", webm: "video", mov: "video", html: "page", pdf: "document", txt: "text", md: "text",
};

/** The server only keeps fixed lists of types (`MEDIA_TYPES`, and `TYPES` for reference files); all the others are images. */
export const mediaKind = (file: string): MediaKind => KINDS[file.split(".").pop()!.toLowerCase()] ?? "image";

export const mediaUrl = (run: number, file: string): string => `/api/runs/${run}/media/${encodeURIComponent(file)}`;

/** The files of a question: those of the question itself, and those of each option in the order of `options`. */
export function splitMedia(media: Media[], options: string[]): { general: Media[]; perOption: Media[][] } {
  return {
    general: media.filter((m) => !m.option || !options.includes(m.option)),
    perOption: options.map((o) => media.filter((m) => m.option === o)),
  };
}
