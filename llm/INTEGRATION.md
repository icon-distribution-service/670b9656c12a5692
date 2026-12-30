# Keeping the offline AI fast inside Singularity

Not wired in yet.

## Loading
- Load nothing at app start. Call `createLLM` the first time the AI page opens, or when the app has been idle for a while and the files are already cached.
- Offer the first download (about 200 MB, then about 350 MB for the upgrade) as a choice, not a surprise.
- Ask for `navigator.storage.persist()` so the browser does not evict the weights.
- Show the chat box at once and queue the first message until the model is ready.

## Staying smooth
- Keep the model in its worker (already done).
- Unload it when a game, a cloud stream or GeForce NOW starts, since both need the GPU and memory. Reload on return to the AI page.
- Unload after some minutes of the AI page being hidden.
- Paint streamed text at most once per frame with `requestAnimationFrame`, appending instead of re-rendering the chat.
- Keep the context short: the last few turns plus a short system prompt. Reply speed drops as context grows.
- Pause the asteroid background while the model is generating.

## Single-file build and isolated mode
- Cache Storage and WebGPU need a real secure origin. A blob or sandboxed `srcdoc` frame may have neither, so run `createLLM` in the top page and talk to the frame with messages.
- Pass the current games repo name from `Assets/gdata.json` as `createLLM({ games })`.
- Import `sg-llm.js` as bundled text through a blob URL, so it works offline.

## Smarter without a bigger model
- Give it small facts about Singularity and retrieve only the relevant ones per question.
- Answer fixed things (open a page, find a game, change a setting) with plain code, not the model.
- Fall back to the online AI for hard questions when a connection exists.
