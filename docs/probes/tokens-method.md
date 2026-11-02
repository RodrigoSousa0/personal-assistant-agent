# Token estimator probe: method (S0a, AD-30 section 4)

`john probe tokens --out docs/probes` compares the application's token estimate with the prompt
token count Ollama reports. It needs the real model, so only the integration owner runs it. This
file describes the method; it holds no results. The report the probe writes is dated
(`tokens-<date>.json`) and describes one machine at one moment.

## What it sends

Eleven fixed synthetic texts (EN, PT, FR, DE, ES, NL, RU, AR, ZH, JA and an emoji string), each
the same short reminder-and-meeting request, so counts differ by script and not by topic. Each text
is sent twice through `/v1/chat/completions`, the route the application uses: once alone, once
with one fixed tool schema. Every request starts with a fresh "Probe id" number, because Ollama
reports only the tokens it newly evaluated and a cached prefix would hide the real count. Thinking
is off and `max_tokens` is 1.

## What it records

Per case: the estimated cost by class, the estimate (default weights, no calibration), Ollama's
`prompt_tokens`, their ratio and whether the estimate was too low. The summary gives the number of
undercounts, the largest and mean ratio and the factors that calibrating on these cases would set
(`suggested_factors`). The report holds counts only, never the text, and the probe never changes
the application's own persisted calibration (`token_calibration.json` in the data folder) unless
the owner passes `--apply-calibration`, which keeps the suggested factors (clamped to 1.0 to 2.0,
the framing to 1.5). That is the one way a calibration is written at once; a chat turn needs three
consistent shortfalls. `john doctor` shows what is stored and `john doctor --reset-calibration`
deletes it.

## How to read it

- An undercount means the estimate for that script is too low. Adopt the suggested factor, or
  raise the starting weight in `pa.agents.tokens`.
- The tool-schema cases show what the schema and the template's tool preamble really cost, and so
  whether `TOOLS_OVERHEAD` is right. Comparing a request with and without a native output schema
  (the `response_format` case, to be added if it matters) settles whether Ollama puts that schema
  in the prompt or only in its grammar.
- The same cases through native `/api/chat` answer the open risk in AD-30 section 7 (tool calling
  over `/v1`); that comparison is not part of this probe.

## Offline tests

`tests/unit/test_token_probe.py` runs the probe against a fake Ollama: the requests pass the
application's own admission guard, the comparison and the suggested factors are computed as
described, and the report carries no text.
