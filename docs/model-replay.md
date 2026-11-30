# Optional model fallback replay

Point the command at an already running **Live API** console serving the shipped `demo-001` case. Configure `SCRUBVIEW_MODEL_ENABLED=true`, `SCRUBVIEW_MODEL` and `OPENAI_API_KEY` on the API server. The runner needs the existing `web` dependencies and Playwright Chromium; it starts a fresh browser session and submits eight synthetic commands.

From the repository root:

```sh
node web/tests/model-replay.mjs http://127.0.0.1:8080
```

`SCRUBVIEW_TEST_URL` can supply the URL instead. `SCRUBVIEW_BROWSER_CHANNEL` selects an installed Chromium channel.

The eight paraphrases cover Alpha/Beta focus, a signed slice step and orbit, a CT window, verbatim note capture, and numbered restore (one saved and one missing). The oracle compares the full persisted view, revision and report, including the evidence ID restored. The API does not expose raw model proposals: the measurement scores their observable effects. An incorrect write stops the run; any missed label exits nonzero.

p50 and p95 use nearest rank over **exact outcomes only**, from the browser's form submit to the console acknowledging that both the CT and mesh panels rendered the receipt's revision. They exclude typing and verification reads. API `unavailable` (including missing credentials or a transport failure) and `unsupported` (expected if fallback is disabled) are counted separately. With no exact outcomes the percentiles are `n/a`.

The runner was verified against a local fake Responses endpoint. A live-provider measurement requires rerunning it against a server configured for that provider; the browser cannot attest which upstream the server used.
