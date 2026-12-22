# Connecting APIs

PRISM connects to two kinds of API. Both are set up under **Settings** by an administrator, need no code, and are optional.

- **Model connections** let a language model explain results and find claims in documents.
- **Data sources** import records straight from the system that holds them.

Credentials are encrypted in the database and never shown again. To keep them in a secret manager instead, put them in an
environment variable and give its name; it must end in `_API_KEY`, `_TOKEN` or `_SECRET`.

## Model connections

| Format | Works with |
|---|---|
| OpenAI-compatible (Chat Completions) | OpenAI, Azure OpenAI, Mistral, Groq, OpenRouter, Ollama, vLLM, LM Studio, LiteLLM and most gateways |
| OpenAI Responses | OpenAI |
| Anthropic Messages | Anthropic |
| Google Gemini | Google AI Studio |
| Custom JSON API | Anything else that takes and returns JSON |

Choose the service, enter the key and the model name, save, and press **Test**. The test sends one small real request,
which your provider may bill. Model names change often, so PRISM does not suggest any; after saving, **List available
models** asks the service.

PRISM asks for JSON in the strictest way a server supports: JSON Schema, then JSON mode, then plain instructions. It then
checks the answer itself, asks once for a correction, and reports a failure rather than guessing.

### Any other API

Pick **Custom JSON API** and describe the request. For a service that takes `{"engine": ..., "text": ...}` and answers
`{"output": [{"content": "..."}]}`:

- Base URL: the full address of the endpoint
- Request body: `{"engine": "{{model}}", "text": "{{system}}\n\n{{prompt}}"}`
- Where the answer is in the reply: `output.0.content`
- Header for the key and word before the key: for example `X-Token` and nothing

`{{schema}}` inserts the JSON Schema for services that support one, and `{{max_output_tokens}}` the token limit.

### What a model sees

Sent: the project title and objective, claims, check results, file and column names, and up to 8,000 characters of each document and code file.
Never sent: rows of data, identifiers found in data, or credentials.

A model cannot change a result. Statements that cite no evidence and quotes that are not in the document are removed, and
the page says how many.

## Data sources

Any HTTP API that returns JSON, CSV or text. An example, for an experiment tracker that answers
`{"items": [{"patient": {"id": "p1"}, "set": "train"}, ...], "next": "..."}`:

| Setting | Value |
|---|---|
| URL | `https://tracker.example.org/runs/{{run_id}}/assignments` |
| Sign-in | Bearer token |
| Where the list of records is | `items` |
| Columns | `group_id` from `patient.id`, `split` from `set` |
| Paging | Next link in the reply, at `next` |

PRISM asks for `run_id` at each import. It follows page numbers, offsets, cursors, next links and `Link` headers, up to
the page limit you set, and says so if it stopped early. The imported file records where it came from and when.

A reply that is one JSON object, such as a run summary with `reported_metrics`, is imported as a JSON file.

## Using PRISM's own API

Everything in the interface is available under `/api/v1`. Create a token under **Settings > Your account**. The complete
reference is under **Settings > API reference**.

```bash
api=https://prism.example.org/api/v1
auth="Authorization: Bearer $PRISM_TOKEN"

project=$(curl -sf -H "$auth" -H "Content-Type: application/json" \
  -d '{"title": "Nightly validation"}' $api/projects | jq -r .id)
curl -sf -H "$auth" -F file=@predictions.csv $api/projects/$project/files
curl -sf -H "$auth" -F file=@report.json $api/projects/$project/files

audit=$(curl -sf -H "$auth" -H "Content-Type: application/json" -d '{}' $api/projects/$project/audits | jq -r .id)
until curl -sf -H "$auth" $api/audits/$audit | jq -e '.status | IN("completed", "failed", "cancelled")' >/dev/null; do sleep 1; done
curl -sf -H "$auth" $api/audits/$audit | jq -r .verdict
```

`verdict` is `contradicted`, `needs_review`, `no_contradiction_found` or `insufficient_evidence`, so a pipeline can stop
a release on the first one.
