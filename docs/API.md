# API reference

The gateway (`secure_hermes/app.py`) listens on port 8787 (`SH_PORT`) and the portal (`secure_hermes/portal/app.py`) on port 8080 (`SH_PORTAL_PORT`); the portal always binds to 127.0.0.1, and the gateway binds to 127.0.0.1 unless `SH_HOST` names another address. The gateway is OpenAI-compatible (interface I4 of the architecture), and the portal API is a backend-for-frontend used by the classic page and by Open WebUI's pipe.

## Authentication and sessions

Both services read the key from the `Authorization: Bearer <key>` header and compare it in constant time. There are three kinds of key:

| Key | Setting | Accepted by |
|---|---|---|
| Runtime key | `SH_GATEWAY_KEYS` (comma-separated; the gateway does not start without one) | Gateway: `/v1/...`, `/s/{session}/v1/...` and `/admin/sessions/...` |
| Operator key | `SH_ADMIN_KEYS` (comma-separated; must not contain a runtime key) | Gateway: `POST /admin/kill-switch/reset` and `GET /admin/audit/export` only |
| Portal service key | `SH_PORTAL_SERVICE_KEY` (empty: off) | Portal: any call that names a `user` |

- A runtime key is refused on the operator endpoints (403 `SH_FORBIDDEN`), and so is a missing key. With `SH_ADMIN_KEYS` unset they answer 403 `SH_ADMIN_DISABLED`. An operator key is not a runtime key, so the other gateway endpoints answer it with 401.
- `GET /healthz`, `GET /readyz` and `GET /metrics` on the gateway ask for no key.
- The portal asks for no key unless a call names a `user`; such a call without the service key gets 401. The portal calls the gateway with the first key of `SH_GATEWAY_KEYS` and Hermes with `SH_HERMES_API_KEY`; neither is sent to the browser.
- The portal refuses a request whose `Host` header is not `127.0.0.1`, `localhost`, `[::1]` or a name in `SH_PORTAL_HOSTS` (421). A request other than GET, HEAD or OPTIONS is refused with 403 when its `Origin` does not name the same host and port as `Host`, or when it carries `Sec-Fetch-Site: cross-site`.

**Gateway session id.** A chat request must name a session: 1 to 100 characters of `A-Z a-z 0-9 _ . : -`. It is taken, in this order, from the `X-SH-Session` header, from the path (`/s/<id>/v1/...`), or from the query string (`?sh_session=<id>`). Without a valid id the answer is 400 `SH_SESSION_REQUIRED`.

- The id is scoped by the key: the gateway's internal id is `<owner>:<id>`, where `<owner>` is `k` plus the first 10 hex digits of the key's SHA-256. Two keys that name the same id have different sessions, and `/admin/sessions/{id}/...` reads only the caller's own.
- An id from the header is used as given. An id from the path or the query string is a runtime-level id and is split per conversation: `<id>.c<hash>` when a system message carries `[[SH-CONV:<conversation>]]`, otherwise `<id>.<hash of the first user message>`, or `<id>.a<random>` when there is no user message.
- `/admin/sessions/{id}/...` accepts 1 to 128 characters of the same alphabet and returns the session `<id>` together with its sub-sessions `<id>.…`.

**Markers.** The portal writes markers into the system message it sends to Hermes; the gateway reads `[[SH-CONV:…]]` and `[[SH-USER:…]]` only in `system` and `developer` messages and removes them before anything else reads the messages.

- `[[SH-CONV:<id>]]` (1 to 64 letters, digits or hyphens) names the conversation.
- `[[SH-USER:<id>]]` (6 to 32 lowercase letters or digits) names the signed-in user. The gateway then confines the turn's file tools to `users/<id>/` in the workspace and counts the admission budget per key and user. Open WebUI's pipe does not write the marker itself: it sends `user` (`u` plus 15 hex digits of the SHA-256 of `user:<Open WebUI user id>`) and `conversation` to the portal with the service key, and the portal writes the markers, with `<user>-<conversation>` as the conversation.
- `[[SH-LOCAL-ONLY]]` in a `user` or `system` message marks the turn as Sovereign; the portal adds it when `sovereign` is set.

## Gateway endpoints

| Method | Path | Key | Request | Success response | Errors |
|---|---|---|---|---|---|
| GET | `/healthz` | none | none | 200 `{"status": "ok"}` | none |
| GET | `/readyz` | none | none | 200 `{"ready": true, "mode": "live" \| "offline-simulated", "checks": {...}}` | 503 with the same body when `ner`, `policy` or `local_model` is false |
| GET | `/metrics` | none | none | 200 Prometheus text (`text/plain; version=0.0.4`) | none |
| GET | `/v1/models` | runtime | none | 200 `{"object": "list", "data": [{"id": "secure-hermes", "object": "model", "owned_by": "secure-hermes"}]}` | 401 |
| GET | `/s/{session}/v1/models` | runtime | alias of `/v1/models` | as above | 401 |
| POST | `/v1/chat/completions` | runtime | JSON body and a session id (see below) | 200 `chat.completion` object, or an SSE stream when `stream` is true | 400, 401, 403, 413, 415, 422, 429, 500, 502, 503 (see below and "Errors") |
| POST | `/s/{session}/v1/chat/completions` | runtime | alias; the session id is the path segment | as above | as above |
| POST | `/v1/documents` | runtime | `multipart/form-data` (see below) | 200 `{"documents": [...]}`; 202 `{"doc_id", "job_id", "status": "queued"}` in asynchronous mode | 400, 401, 409, 413, 422, 429, 503 |
| GET | `/v1/documents/{doc_id}` | runtime | none | 200 `{"doc_id", "job_id", "status": "queued" \| "running"}` or `{..., "status": "ready", "document": {...}}` | 401; 404 `SH_DOC_NOT_FOUND`; 410 `SH_DOC_EXPIRED`; the document's own error status with `"status": "blocked"` |
| GET | `/admin/sessions/{id}/requests` | runtime | query `since` (Unix time, default 0) | 200 `{"session_id", "requests": [...]}` | 400 `SH_SESSION_REQUIRED`, 401 |
| GET | `/admin/sessions/{id}/thinking` | runtime | query `since` | 200 `{"session_id", "thinking": [{"request_id", "ts", "text", "done"}]}` | 400 `SH_SESSION_REQUIRED`, 401 |
| POST | `/admin/sessions/{id}/review` | runtime | JSON `{"message", "verdict", "requests"?, "answer_sha256"?}` | 200 `{"verdict": "draft", "requests": n}` or `{"verdict": "<recorded>"}` | 400 `SH_BAD_REQUEST`, 400 `SH_SESSION_REQUIRED`, 401, 404 `SH_NOT_FOUND` |
| POST | `/admin/kill-switch/reset` | operator | none | 200 `{"kill_switch_tripped": false}` | 403 `SH_ADMIN_DISABLED`, 403 `SH_FORBIDDEN` |
| GET | `/admin/audit/export` | operator | query `since` (default 0), `after_id` (default 0), `limit` (1 to 5000, default 1000) | 200 `application/x-ndjson`: one audit event per line, then `{"chain_ok", "count"}` | 400 `SH_BAD_LIMIT`, 403 `SH_ADMIN_DISABLED`, 403 `SH_FORBIDDEN` |

Each entry of `requests` is a content-free receipt: `request_id`, `session_id`, `created_at`, `level`, `level_source`, `decision`, `reason`, `model`, `error_code`, `masked_spans` (count per type), `input_tokens`, `output_tokens`, `cost_usd`, `attempts`, `states`, `duration_ms`, `review`, and `sent_to_cloud` (the masked text that left, kept in memory only, or null).

For a review, `message` is the answer's id (1 to 128 characters) and `answer_sha256` is 64 lowercase hex digits. The verdict `draft` needs `requests` (1 to 64 request ids) and `answer_sha256`. The other verdicts are `approved`, `edited`, `local_requested` and `rejected`; approving text whose hash differs from the draft's is recorded as `edited`.

### `POST /v1/chat/completions`

Request headers: `Authorization`; `X-SH-Session` (optional when the id is in the path or the query string); `X-SH-Turn` (optional turn id, used to link a retry to the attempt it repeats; without it the turn is identified by a digest of its messages); `traceparent` and `tracestate` (optional, W3C trace context).

Request fields the gateway reads:

| Field | Rule |
|---|---|
| `messages` | Required, a non-empty list. Each message is an object whose `role` is `system`, `developer`, `user`, `assistant` or `tool`; a `tool` message needs `tool_call_id`. `content` is a string, null or a list of parts. Part types: `text`, `input_text`, and the attachment types `image_url`, `input_image`, `image`, `file`, `input_file`. Assistant `tool_calls` must be a list of function calls with a function name. |
| `tools` | Optional list of function tools; each needs `function.name`. Tools the policy does not allow at the turn's level are not passed on. |
| `stream` | When true the answer is an SSE stream. |
| `stream_options.include_usage` | When true the stream ends with a usage chunk. |
| `max_completion_tokens`, `max_tokens` | Optional; the first one set is used, capped at the policy's `max_output_tokens`. A value that is not a number means the cap. |

`model` and every other field are ignored. Attachments travel inside `messages` as base64 data URLs or bare base64 and are read into text locally; an `http(s)` link or a `file_id` is refused (422 `SH_REMOTE_ATTACHMENT`).

Every successful response, streamed or not, carries three headers: `x-sh-request-id`, `x-sh-lane` (`cloud` or `local`) and `x-sh-level` (`OPEN`, `CONFIDENTIAL`, `SENSITIVE` or `SECRET`). The full receipt of the call is read from `GET /admin/sessions/{id}/requests`.

**Not streamed.** A `chat.completion` object: `id` is `chatcmpl-<request id>`; `model` is `secure-hermes/cloud:<route>` or `secure-hermes/local:<model>`; `choices[0]` holds `message` (`role`, `content` or null, `refusal: null`, `tool_calls` when there are any, and `reasoning_content` when the model returned a reasoning summary), `finish_reason` and `logprobs: null`; `usage` holds `prompt_tokens`, `completion_tokens` and `total_tokens`. If the cloud model fails after its first token the answer is 502 with `type: "provider_error"`, `retryable: true` and the provider cause as `code` (for example `timeout`, `network`, `stream_error`, `http_429`).

**Streamed.** `text/event-stream` of `chat.completion.chunk` objects:

1. A first chunk with `delta: {"role": "assistant", "content": ""}`.
2. Chunks with `delta.content`, `delta.reasoning_content`, or `delta.tool_calls` (one whole call per chunk, with `index`, `id`, `type: "function"` and `function.name` and `function.arguments`).
3. A last chunk with an empty `delta` and the `finish_reason`. Its `model` names the model that answered; earlier chunks say `secure-hermes`.
4. With `include_usage`, a chunk with `choices: []` and `usage`.
5. `data: [DONE]`.

An error before the first event is an ordinary HTTP error. A failure after the stream has started is sent as a `data: {"error": {...}}` frame, followed by `data: [DONE]`.

### `POST /v1/documents`

Reads uploaded files into labelled text on the gateway host. The caller puts the returned text into the conversation.

- **Synchronous (default).** Multipart field `files`, repeated once per file. Each file may be up to `attachments.max_bytes`, and the first `max_files` files are read. The answer is 200 `{"documents": [...]}` with one entry per file: the summary (`name`, `kind`, `kind_label`, `size`, `pages`, `unit`, `label`, `label_source`, `level`, `elements`, `images_read`, `parts`, `chars`, `warnings`) plus `text`, or `{"name", "error": {"code", "message"}}` for a file that was refused. A refused file does not change the HTTP status. Files after the first `max_files` get the error `SH_DOC_TOO_MANY`. No file at all is 400 `SH_NO_FILES`.
- **Asynchronous.** `?mode=async` or the header `Prefer: respond-async`. Exactly one file, in the field `file` or `files` (otherwise 400 `SH_ONE_FILE`). The session comes from `X-SH-Session` or the form field `session_id` and is optional. The answer is 202 `{"doc_id", "job_id", "status": "queued"}` with a `Location: /v1/documents/<doc_id>` header. The same file in the same session while it is queued, running or ready is 409 `SH_DOC_DUPLICATE`, with the existing `doc_id`, `job_id` and `status` beside `error`. Poll `GET /v1/documents/{doc_id}`; `document` has the same fields as a synchronous entry.
- **Sovereign.** With the header `X-SH-Sovereign: 1` (or `true`) the files are read with the on-device model's document service, always synchronously; without an on-device model the answer is 503 `SH_LOCAL_ONLY_UNAVAILABLE`.

## Portal endpoints

Errors of the portal are FastAPI's `{"detail": "<message>"}`, not the gateway's envelope.

| Method | Path | Key | Request | Success response | Errors |
|---|---|---|---|---|---|
| GET | `/` | none | none | the page (`index.html`) | none |
| GET | `/static/{name}` | none | `portal.css` or `portal.js` | the file | 404 |
| GET | `/api/health` | none | none | 200 `{"session", "gateway": <the gateway's /readyz body, or {"ready": false}>, "hermes": true \| false}` | none |
| GET | `/api/service/hello` | none | query `nonce`: 32 to 128 lowercase hex characters | 200 `{"service": "secure-hermes-portal", "proof"}`; `proof` is the hex HMAC-SHA256 of `secure-hermes-portal:<nonce>` under the service key | 422 bad nonce; 503 no service key configured |
| GET | `/api/models` | none | none | 200 `{"cloud": [names], "local", "local_provider", "cloud_provider"}` from `config/models.json` | none |
| GET | `/api/receipts` | service key if `user` | query `conversation` (required), `user`, `since` | 200, the gateway's `{"session_id", "requests"}` for that conversation | 401, 422, 502 |
| GET | `/api/thinking` | service key if `user` | query `conversation` (required), `user`, `since` | 200, the gateway's `{"session_id", "thinking"}` | 401, 422, 502 |
| POST | `/api/review` | service key if `user` | JSON `{"conversation", "message", "verdict", "user"?, "requests"?, "answer_sha256"?}` | 200, the gateway's review answer | 400 not a JSON object; 400 and 404 with the gateway's message; 401, 422, 502 |
| POST | `/api/upload` | none | multipart field `files` (at most 10, each at most 50 MiB); optional field `sovereign` (`1` or `true`) | 200, the gateway's `{"documents": [...]}` | 400 no files; 413 too many or too large; 502; 503 Sovereign without an on-device model |
| POST | `/api/chat` | service key if `user` | JSON (see below) | 200 SSE stream | 400 not JSON; 401; 413 message too long; 422 |
| GET | `/api/library` | service key if `user` | query `user` (optional) | 200 `{"items": [{"name", "path", "format", "size", "created_at", "url"}]}`, newest first, at most 500 | 401, 422 |
| GET | `/api/library/file` | service key if `user` | query `path` (required), `user` (optional) | 200, the file as a download | 401, 404, 422 |

Without `user` the Library is the agent's workspace without its `users/` folder; with `user` it is `users/<user>/`. Hidden files are never listed or served.

### `POST /api/chat`

| Field | Rule |
|---|---|
| `messages` | Required: 1 to 60 turns, each `{"role": "user" \| "assistant", "content": "<string>"}`, at most 150,000 characters per message, the last one from the user. The portal adds its own system message. |
| `mode` | `"chat"` selects the direct-answer prompt; any other value, or none, selects the agent prompt. |
| `sovereign` | When true the portal adds `[[SH-LOCAL-ONLY]]` to the system message. |
| `user` | Optional; 6 to 32 lowercase letters or digits. Needs the service key. |
| `conversation` | 1 to 64 letters, digits or hyphens; at most 47 characters when `user` is given. Required when `user` is given. |
| `inline` | When true and a conversation is named, the stream also carries the restored thinking, the receipts and the files written. |

There is no attachment field: files go to `POST /api/upload`, and the client puts the returned `text` into the message.

The stream is a sequence of `data: <JSON>` events: `{"started": <Unix time>}` first; `{"delta": "<text>"}`; `{"tool": {"tool", "emoji", "label", "toolCallId", "status"}, "ts"}` for each tool step of Hermes; `{"error": "<message>"}` (with `detail` when Hermes answered with an HTTP error); with `inline`, `{"thinking": {"request_id", "delta", "done"}}` during the turn and `{"receipts": [...]}` and, if files were written, `{"files": [{"name", "path", "size"}]}` at its end; `{"done": true}` last. A turn that ends without text and without an error gets an `error` event that says why. Failures of Hermes or the gateway after the request was accepted arrive as `error` events, not as an HTTP status.

## Errors

The gateway answers every error it raises with this envelope (here: a request without a valid runtime key, HTTP 401):

```json
{
  "error": {
    "type": "authentication_error",
    "code": "SH_UNAUTHORIZED",
    "retryable": false,
    "request_id": null,
    "message": "invalid gateway key",
    "param": null
  }
}
```

- `type` is one of `authentication_error`, `permission_error`, `invalid_request_error`, `rate_limit_error`, `policy_block`, `provider_error` or `server_error`.
- `request_id` is set for errors raised once the request has an id, and null before that (key, session, body and admission errors).
- A 429 also carries a `Retry-After` header in whole seconds.
- Errors of the asynchronous document endpoints have no `request_id`, and may carry `doc_id`, `job_id` and `status` beside `error`.
- An unknown path, a wrong method or an invalid query parameter is answered by FastAPI itself with `{"detail": ...}` (404, 405, 422).

| Code | HTTP status | When |
|---|---|---|
| `SH_UNAUTHORIZED` | 401 | No runtime key, or a wrong one. |
| `SH_FORBIDDEN` | 403 | An operator endpoint called without an operator key. |
| `SH_ADMIN_DISABLED` | 403 | An operator endpoint called while `SH_ADMIN_KEYS` is empty. |
| `SH_SESSION_REQUIRED` | 400 | No session id, or an invalid one (chat, `/admin/sessions/{id}/...`, asynchronous upload). |
| `SH_BODY_TOO_LARGE` | 413 | The chat request body is over 100 MiB; it is refused unread. |
| `SH_BAD_JSON` | 400 | The chat body is not JSON, not valid Unicode, nested too deep, or not an object. |
| `SH_BAD_MESSAGES` | 400 | `messages` is not a list, or a message, content part or tool call has the wrong shape. |
| `SH_BAD_TOOLS` | 400 | `tools` is not a list of function tools. |
| `SH_BAD_ATTACHMENT` | 400 | An attachment part in `messages` is malformed or not valid base64. |
| `SH_REMOTE_ATTACHMENT` | 422 | An attachment part is a remote link or an uploaded-file id. |
| `SH_BUSY` | 429 | The in-flight limit is still reached after the wait. `retryable: true`. |
| `SH_RATE_LIMITED` | 429 | The caller is over its calls-per-minute limit. `retryable: true`. |
| `SH_TOOL_LIMIT` | 422 | More tool-call rounds since the last user message than `max_tool_iterations`. |
| `SH_INPUT_TOO_LARGE` | 413 | The call is estimated at more than `max_input_tokens`, before or after masking. |
| `SH_POLICY_BLOCK` | 403 | The policy decision for the request is to block it. |
| `SH_LOCAL_ONLY_UNAVAILABLE` | 503 | The turn, or a Sovereign upload, may only be handled locally and no local model that may do so is available. |
| `SH_INTERNAL` | 500 | An unhandled error in the gateway. Also the error of a queued document whose reading failed unexpectedly. |
| `SH_BAD_REQUEST` | 400 | A review body is not a JSON object or one of its fields is invalid. |
| `SH_NOT_FOUND` | 404 | A review verdict for an answer with no draft in this session. |
| `SH_BAD_LIMIT` | 400 | `limit` of the audit export is outside 1 to 5000. |
| `SH_DOCS_DISABLED` | 503 | The document service is not configured. |
| `SH_NO_FILES` | 400 | A synchronous upload without a file in `files`. |
| `SH_ONE_FILE` | 400 | An asynchronous upload without exactly one file. |
| `SH_DOC_DUPLICATE` | 409 | Asynchronous upload of a file already queued, running or ready in the same session. |
| `SH_DOC_NOT_FOUND` | 404 | Unknown `doc_id`, or another caller's. |
| `SH_DOC_EXPIRED` | 410 | The gateway restarted after the upload, so the queued document or its result can no longer be opened. |
| `SH_DOC_TOO_MANY` | none (per-file error in a 200) | A file after the first `max_files` of a synchronous upload. |
| `SH_DOC_TOO_LARGE` | 413 | A file over `max_bytes`, or a compressed file or archive that expands beyond the size limit. |
| `SH_DOC_TOO_MANY_PAGES` | 413 | A PDF with more pages than `max_pages`. |
| `SH_DOC_EMPTY` | 422 | An empty file. |
| `SH_DOC_TYPE_UNKNOWN` | 415 | A file type that is not recognised. |
| `SH_DOC_TYPE_REFUSED` | 415 | An executable program, or a RAR or 7z archive. |
| `SH_DOC_ENCRYPTED` | 422 | A password-protected file. |
| `SH_DOC_UNREADABLE` | 422 | A damaged file, or one that could not be converted or decoded. |
| `SH_DOC_CONVERTER_MISSING` | 415 | The file type needs LibreOffice, which is not installed. |
| `SH_MEDIA_CONVERTER_MISSING` | 415 | Audio or video, and ffmpeg is not installed. |
| `SH_TRANSCRIBER_UNAVAILABLE` | 503 | Local speech transcription is not available. |
| `SH_DOC_SCANNER_UNAVAILABLE` | 503 | A malware scanner is configured and does not answer; the file is not read. |
| `SH_DOC_MALWARE` | 403 | The malware scanner found a signature. |
| `SH_DOC_PARSER_FAILED` | 422 | The isolated reader crashed, exited or returned a malformed result. |
| `SH_DOC_PARSE_TIMEOUT` | 422 | Reading the file took longer than the parse timeout. |

The codes from `SH_DOC_TOO_LARGE` down are the errors of one file. Their status is the HTTP status when the file is an attachment inside a chat request (type `invalid_request_error`) and when a queued document is polled (`"status": "blocked"`); in a synchronous upload they appear as the file's `error` in a 200 answer.

## Limits

| Limit | Value | Changed by |
|---|---|---|
| Chat and document requests in progress at once, all callers | 32; a streamed answer counts until it ends or the client disconnects | `admission.max_in_flight` in `config/policy.json` |
| Wait for a free slot before 429 `SH_BUSY` | 10 s (`Retry-After: 1`) | `admission.busy_wait_s` (0 to 60) |
| Chat and document requests per key, and per signed-in user for chat, in any 60 s window | 120; over it 429 `SH_RATE_LIMITED` at once, with `Retry-After` set to the seconds until the window frees a place | `admission.per_principal_per_minute` |
| Chat request body | 100 MiB | constant `MAX_CHAT_BODY` in `secure_hermes/app.py` (twice the default file limit) |
| Input of one model call | 24,000 estimated tokens | `max_input_tokens` |
| Output of one model call | 4,096 tokens | `max_output_tokens` |
| Tool-call rounds per turn | 8; at the limit the turn gets one last call in which no tool call is passed on | `max_tool_iterations` |
| Size of one uploaded or attached file | 52,428,800 bytes (50 MiB) | `attachments.max_bytes` |
| Files per synchronous upload | 10 | `attachments.max_files` (not set in the shipped policy; default in `Limits`) |
| PDF pages; unpacked size of an archive | 200; 200 MiB | `attachments.max_pages`; `attachments.max_unpacked_bytes` |
| Reading time of one queued document | 120 s | `SH_DOC_PARSE_TIMEOUT_S` |
| Queued documents and their results | deleted after 24 hours (then 404), and unreadable once the gateway restarts (then 410) | constant `TTL_S` in `secure_hermes/attachments/jobs.py` |
| Audit export | 1 to 5000 events per call | constant `EXPORT_MAX` in `secure_hermes/app.py` |
| Portal `/api/chat` | 60 messages; 150,000 characters per message | constants `MAX_MESSAGES`, `MAX_CHARS` in `secure_hermes/portal/app.py` |
| Portal `/api/upload` | 10 files; 50 MiB per file | constants `MAX_FILES`, `MAX_UPLOAD` (the defaults of `Limits`, not the policy's values) |

The policy file is read again when it changes, so the `admission`, `attachments` and token limits apply without a restart. A request refused by admission control does no work and does not use up the caller's budget. The other keys under `attachments` (OCR pages, images, table rows and cells, archive members, media seconds, text characters) bound what is read from a file, not what is accepted.

The gateway also serves FastAPI's generated OpenAPI document at `/docs` and `/openapi.json` (and ReDoc at `/redoc`), without a key. The portal serves none of the three.
