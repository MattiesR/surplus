# 0052 — The run prompt explains videos when the task names one

- Status: accepted · Date: 2026-12-25 · Task: T-160 · Replaces point 4 of ADR 0051 (ffmpeg in the runner image)

## Context
The runner image has ffmpeg, but nothing tells an agent that it needs it: Claude opens images and not video. The text was to come
together with reference files. Tasks still have no list of reference files, but a task can already name a video in the project.

## Decision
1. A task has a video when its title, acceptance or notes name a video file (`prompt.names_video`, pure). A bare extension
   (".mp4 uploads"), a pattern (`*.mp4`) and a web address on the `.mov` domain do not count.
2. Only then the task part of the prompt gets a short section: read the length, make one overview image of 12 frames, take
   single frames where detail is needed, keep them in `/tmp`, commit none.
3. The prompt does not repeat the file name. File names may have spaces, so a name cut out of plain text could be wrong.
4. If the video or ffmpeg is missing (not committed, or an image from before T-139), or the sound matters, the agent says so and
   does not guess.

## Consequences
- Other tasks have the same prompt as before; tasks with a video get about 13 lines more.
- A task that names a video for another reason ("delete old.mp4") gets the section too. That costs a few hundred tokens.
- A video on a site without a file name in its address, such as YouTube, is not recognised.
- When tasks get a list of reference files, `names_video` must look at that list as well.
