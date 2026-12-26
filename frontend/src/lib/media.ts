import type { Media } from "../api/client";

export type MediaKind = "image" | "video" | "page" | "document";

const KINDS: Record<string, MediaKind> = { mp4: "video", webm: "video", html: "page", pdf: "document" };

/** The server only keeps a fixed list of types (`MEDIA_TYPES`); all the others are images. */
export const mediaKind = (file: string): MediaKind => KINDS[file.split(".").pop()!.toLowerCase()] ?? "image";

export const mediaUrl = (run: number, file: string): string => `/api/runs/${run}/media/${encodeURIComponent(file)}`;

/** The files of a question: those of the question itself, and those of each option in the order of `options`. */
export function splitMedia(media: Media[], options: string[]): { general: Media[]; perOption: Media[][] } {
  return {
    general: media.filter((m) => !m.option || !options.includes(m.option)),
    perOption: options.map((o) => media.filter((m) => m.option === o)),
  };
}
