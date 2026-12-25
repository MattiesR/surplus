# 0052 — The runner image records its Containerfile

- Status: accepted · Date: 2026-12-25 · Task: T-161

## Context
A change in `runner-image/` reaches agents only after `surplus runner build`. Nothing said when that was needed: `surplus doctor` only
checked that the image exists.

## Options
1. **Compare dates**: the image's creation date with the Containerfile's file time. A clone or checkout sets new file times, so an
   up-to-date image would look old. A rebuild that finds everything in the cache keeps the old creation date, so the warning could stay.
2. **Compare content**: the build puts a hash of the Containerfile on the image, and the check compares it with the current file.

## Decision
Option 2.

1. `surplus runner build` adds the label `org.surplus.containerfile=sha256:…`. Podman adds it as a last step, so the cached layers are
   still used.
2. `surplus doctor` warns when the hash differs. It is a warning, not a failure: runs still work with the old image.
3. An image without the label was built by an older Surplus or by hand. The doctor cannot know its age, says so, and asks for one rebuild.
4. An image built with `--containerfile <own file>` gets the value `custom` and is never called out of date.

## Consequences
- Everyone sees the warning once, until their next rebuild.
- A changed comment in the Containerfile also counts as a change. The rebuild then comes from the cache.
- Newer Debian packages, Node or uv are not noticed: the hash covers only the Containerfile.
- Nothing changes in how containers run: same mounts, user, capabilities and network.
