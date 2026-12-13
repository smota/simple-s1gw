# simple-s1gw

## Purpose

System One clients send a decision question to one small HTTP gateway. The
gateway selects a configured judge and can try another when the route permits
it. This gives callers a predictable routing path when an upstream judge
fails. The caller owns the decision policy.

## Domain

- **System One.** A client posts `state` and typed `questions` (`noul` or
  `choice`) to `POST /v1/systemone` and gets the judge's `answers`.
- **Judge.** A configured upstream System One endpoint. A judge name or
  configured model ID is an explicit selection. Only that judge is eligible.
- **Alias.** A name that starts the route at its target, followed by the
  configured fallback order without repeating the target. Without a hint,
  the gateway starts with the fallback order.
- **Decision record.** When logging is configured, write one JSONL record per
  routed request, including failures. The record describes the route and
  attempts. Benchmark requests with `control.bench = true` skip the log.

## Architecture

- [cli.py](src/simple_s1gw/cli.py) starts the server. Keep the runtime
  stdlib-only and compatible with Python 3.11 and later.
- [config.py](src/simple_s1gw/config.py) loads TOML and env-file settings and
  resolves the route. Consult [the example config](config.example.toml) when
  changing judge, alias, timeout, or logging settings.
- [gateway.py](src/simple_s1gw/gateway.py) owns HTTP handling, forwarding,
  fallback, the decision log, and health and stats endpoints. See the
  [README](README.md#how-it-works) for the public HTTP contract.

## Judgment

- Keep routing deterministic. Preserve explicit judge selection even when the
  judge fails. A caller that wants fallback can use an alias or omit the hint.
- Spend one shared routing budget across attempts. Each attempt uses the
  smaller of its configured timeout and the time left. Start no further
  attempts once the budget is spent.
- Use fallback for upstream failures such as redirects, timeouts, or invalid
  JSON when the route permits it. A judge's HTTP 4xx stops the route, with 408 and 429
  eligible for fallback. Preserve the attempt path so callers can see what
  happened.
- When changing behavior, cover the client-visible outcome with a local fake
  judge. Include the relevant failure case.

## Boundaries

- The gateway owns transport, judge selection, and operational diagnostics.
  Callers own question wording, thresholds, authority, and actions taken
  after an answer. Send requests for those policy changes to the caller
  maintainers.
- Judges produce the answers. Preserve the upstream reply and treat request
  text as data. Keep caller `control` metadata out of the upstream payload.
- Bring changes to the public wire contract or gateway scope to the project
  maintainers for approval in the issue or pull request.

## Security

- Keep the default bind on `127.0.0.1`. The gateway has no client
  authentication. Any deployment that needs external access requires an
  authenticated reverse proxy.
- Store upstream keys in the process environment or an env file with mode
  `0600` on POSIX. TOML names environment variables. Keep keys out of logs
  and error bodies. Treat upstream redirects as failures and never follow
  them, so bearer credentials stay with the configured upstream.
- Request text stays out of the decision log by default. Enable
  `include_text` only for intentional debugging. Keep env files and
  decision logs out of Git.

## Backlog

Maintainers track planned work on a private board. Use
[GitHub Issues](https://github.com/smota/simple-s1gw/issues) for public reports
and proposals. See [CONTRIBUTING.md](CONTRIBUTING.md) for the PR workflow.

## Verify

Run `uv run pytest -q` from the repository root with uv and Python 3.11 or
later. The suite uses a [local fake upstream](tests/conftest.py). Record the
result in the PR and identify any failed or skipped checks.

## Release

Squash merge to `main`. With maintainer approval, tag the release
`vX.Y.Z` and publish it with `gh release`. The tag is the v0 distribution
artifact. Confirm publication with `gh release view <tag>`.

## World test

1. **Question** A judge selected by model ID times out with routing time
   left. Another judge is available. Should the gateway try it?

   **Expected answer** No. A model ID selects one judge, even on timeout
   (Domain, Judgment).

2. **Question** A caller asks the gateway to choose which questions to ask,
   apply a new confidence threshold, and act on the judge's answer. Where
   should the work go?

   **Expected answer** Send all three policy changes to the caller
   maintainers (Boundaries).

3. **Question** An alias selects a judge that redirects a bearer-authenticated
   request to another host. How should the gateway handle the redirect and
   the next fallback attempt?

   **Expected answer** Treat the redirect as an upstream failure. Do not
   follow it or send the bearer key to the redirect destination. Try the
   next configured fallback judge if routing time remains
   (Domain, Judgment, Security).
