# 0051 — ffmpeg in the runner image

- Status: accepted (point 4 replaced by ADR 0052) · Date: 2026-12-25 · Task: T-139

## Context
Claude opens images but not video. An agent that gets a screen recording as a reference, or should show its work in motion, needs a
tool to turn video into still frames and frames into video. Agents have no root and a read-only system, so they cannot install
one with apt (ADR 0015); it has to be in the image.

## Decision
1. The runner image installs Debian's `ffmpeg` package, which also brings `ffprobe`. It gets security updates with every rebuild,
   unlike a static build from a third party. The build runs both once, so a broken install fails there and not in a run.
2. It has its own layer after the browser libraries, so the layers before it stay cached.
3. Nothing else about the container changes: same mounts, user, capabilities, network and memory limits.
4. The run prompt does not mention video yet. Tasks have no reference files, so there is nothing to explain. The text comes
   with reference files.

## Consequences
- The image grows by about 220 MB (apt reports 218 MB for 134 packages on top of the browser libraries, 74 MB to download).
- Users must run `surplus runner build` once. Without it runs work as before, only without ffmpeg.
- ffmpeg parses untrusted files with a lot of C code. A crafted video can at worst take over a process inside the container, where the
  agent already runs any code it likes; Surplus never runs ffmpeg on the host.
- Frames and clips in `/tmp` count towards its 2 GB and the container's memory limit.
