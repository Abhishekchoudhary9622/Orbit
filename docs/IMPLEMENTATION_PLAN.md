# Implementation plan

## Product objective

Build a desktop agent that hears a spoken instruction, observes the current Windows screen, proposes the next UI action, and executes validated actions while perception, listening, inference, and execution run independently.

The latency goal is **under one second for the fast path where the speech transcript is ready and the model emits an early action**. It is a target to measure, not a guarantee. Voice activity detection, transcription, model/network response, desktop capture, and approval gates all contribute to end-to-end latency.

## Milestones and acceptance criteria

### 1. Local observation and audio

- [x] Screen capture at configurable FPS, default 30.
- [x] Latest-frame-wins storage, bounded frame history, and change-triggered events.
- [x] Microphone stream using a callback-to-async queue.
- [x] Local Faster-Whisper transcription with updated intent versions.
- [ ] Verify default microphone and capture quality on the target Windows machine.
- [ ] Measure screen capture overhead and audio-to-transcript latency.

### 2. Concurrent multimodal inference

- [x] Model provider configuration stored only in backend environment variables.
- [x] Screenshot + latest voice instruction sent as one multimodal request.
- [x] Streaming JSON parser extracts one complete action object without waiting for the full response.
- [x] New intent versions cancel in-flight generations.
- [x] Model is asked for one next action, then the screen is observed again.
- [ ] Verify selected model/provider supports image input + streaming + JSON mode.
- [ ] Measure time-to-first-action vs full-response latency on the target network.

### 3. Safe desktop execution

- [x] Bounded set of supported operations: click, scroll, text entry, simple key press, and allowlisted hotkeys.
- [x] Confidence threshold, source-frame age, intent-version, and target-region validation.
- [x] Manual approval is the default.
- [x] Text entry, key presses, hotkeys, and risk-labelled operations always require approval.
- [x] Optional safe auto mode is limited to low-risk clicks and scrolls.
- [x] PyAutoGUI fail-safe remains enabled.
- [ ] Run action tests only in a disposable browser profile.
- [ ] Add task-specific post-action verification and action-success scoring.

### 4. Performance and reliability

- [x] Runtime events for time-to-first-action, model stream duration, execution time, voice-to-action, and perception-to-action.
- [x] Sequential full-response vs streaming-first-action benchmark harness.
- [ ] Add a stable benchmark task suite and repeat each task at least 20 times.
- [ ] Report median, p95, success rate, false-action rate, stale-action rejection rate, and token usage.
- [ ] Test mid-sentence instruction replacement and screen mutations during model generation.
- [ ] Test high-load conditions and verify old frames are dropped, not queued.

### 5. Submission polish

- [ ] Prepare architecture diagram and setup walkthrough.
- [ ] Record a 5–7 minute demo on a clean Windows desktop.
- [ ] Include an honest benchmark table with model, hardware, provider region, network, and sample count.
- [ ] Document failure cases, limitations, and safety controls.
- [ ] Share repository, demo video, and benchmark findings with Scogo AI.

## Initial demo scenario

1. Open an empty browser tab in a disposable browser profile.
2. Resume the agent.
3. Say: "Click the address bar."
4. Review the pending click in the dashboard and approve it.
5. Confirm the browser focus changed and a fresh screenshot is captured.
6. Say: "Search for Scogo AI." Review the proposed text-entry action and approve it.
7. Confirm the query was entered and inspect the latency telemetry.
8. Repeat with safe auto disabled and enabled, using only benign navigation actions.

## Definition of done for a credible internship submission

- The voice-to-action loop works on a Windows machine.
- The demo shows a real desktop, not a simulated screenshot or mocked response.
- The same task is run against the sequential baseline and concurrent stream path.
- The report separates transcription, model first-action, model completion, validation, and OS execution time.
- The report includes mistakes and limitations rather than only the best latency sample.
