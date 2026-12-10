# simple-s1gw

**A small System One gateway.** Clients send one standard System One request; the gateway picks a judge, falls back to the next one when it fails, and logs the decision. Python 3.11+, no runtime dependencies.

## Quickstart

```bash
uv run simple-s1gw --config config.example.toml --env-file ~/.config/simple-s1gw/s1gw.env --port 8012
curl -s http://127.0.0.1:8012/v1/systemone -H 'Content-Type: application/json' -d '{
  "model": "auto",
  "state": "README typo fix",
  "questions": {"tier": {"type": "noul", "criteria": {"capable": "needs a strong model"}}}
}'
```

## How it works

```mermaid
flowchart LR
  C[Client] --> G[simple-s1gw]
  G --> A[Judge 1]
  G -.->|on failure| B[Judge 2]
  G --> L[(JSONL log)]
```

The client posts to the gateway. The gateway tries judge 1 and, on failure, judge 2. It writes one log line either way.

- **Routing.** The gateway reads the optional `judge` field, then `model`. Either may be a judge name, an alias (`auto`) or a judge's configured `model`. No match means the fallback order starts at the top.
- **Forwarding.** The body goes to the upstream unchanged, except that `judge` is removed and `model` is set to the chosen judge's configured `model` (when set).
- **Fallback.** A 5xx, 408, 429, timeout, connection error or non-JSON reply moves to the next judge in `fallback`. Other 4xx replies stop: the request is wrong, not the judge. If every judge fails, the gateway returns `502` with `{"error": {"code": "all_judges_failed", "path": [...]}}`.
- **Timeouts.** Per judge, `timeout_s`, with `default_timeout_s` as default.
- **Log.** One JSON line per request: `ts`, `id`, `requested_model`, `requested_judge`, `judge`, `path`, `upstream_status`, `latency_ms`. No request text and no keys unless `[log] include_text = true`.
- **Endpoints.** `POST /v1/systemone`, `GET /health`, `GET /stats` (counts and latency per judge since start).

## Config

See [`config.example.toml`](config.example.toml). Judges, aliases and fallback order live in TOML. Keys live in an env file, referenced by name:

```toml
[judges.remote]
url = "https://judge.example.com/v1/systemone"
api_key_env = "REMOTE_API_KEY"
```

```bash
# ~/.config/simple-s1gw/s1gw.env   (chmod 600)
REMOTE_API_KEY=replace-me
```

Pass the file with `--env-file` or `SIMPLE_S1GW_ENV_FILE`. The gateway sends the key as `Authorization: Bearer <key>`.

## Security notes

- Binds `127.0.0.1` by default. There is no client authentication: do not expose the port. Put a reverse proxy with auth in front if you must.
- On POSIX the gateway refuses an env file that group or others can read. The check is skipped on Windows.
- Keys never appear in logs or error bodies.
- Request text is untrusted data. The gateway forwards it and does not interpret it.

## Develop

```bash
uv run pytest -q
```

MIT licensed. See [CONTRIBUTING.md](CONTRIBUTING.md).
