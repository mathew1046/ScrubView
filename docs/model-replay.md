# OpenAI command replay

Point the runner at a **Live API** console serving the shipped `demo-001` case. Set `OPENAI_API_KEY` on the API server to use OpenAI first for submitted text; the model defaults to `gpt-6-luna`. If you change a running Compose stack's settings, run `docker compose up -d --no-deps --force-recreate api`. The runner needs only the console URL, the existing `web` dependencies and Playwright Chromium. It starts a fresh browser session and submits eight synthetic commands.

From the repository root:

```sh
node web/tests/model-replay.mjs http://127.0.0.1:8080
```

`SCRUBVIEW_TEST_URL` can supply the URL instead. `SCRUBVIEW_BROWSER_CHANNEL` selects an installed Chromium channel.

The eight paraphrases cover Alpha/Beta focus, a signed slice step and orbit, a CT window, verbatim note capture, and numbered restore (one saved and one missing). The oracle compares the full persisted view, revision and report, including the evidence ID restored. The API does not expose raw model proposals: the measurement scores their observable effects. An incorrect write stops the run; any missed label exits nonzero.

p50 and p95 use nearest rank over **exact outcomes only**, from the browser's form submit to the console acknowledging that both the CT and mesh panels rendered the receipt's revision. They exclude typing and verification reads. With no exact outcomes the percentiles are `n/a`.

The runner counts the API's final `applied`, `clarify`, `unavailable` and `unsupported` outcomes. With no key or with `SCRUBVIEW_MODEL_ENABLED=false`, only the local parser runs; the paraphrases are intended for a model-enabled server. Connection errors, timeouts and rate limits also allow local parsing of supported forms. A refusal, clarification, malformed output or ungrounded proposal cannot apply an operation.

The recorded replay used a local Responses API test double. To measure your live provider, rerun against an API configured for it. The browser cannot attest which interpreter handled a command.
