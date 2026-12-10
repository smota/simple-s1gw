# simple-s1gw

A small System One gateway for judge routing.

## Purpose

Accept a standard System One request, pick a judge by request `model` or alias, fall back on failure, enforce timeouts, log one JSONL record per request. Policy (which questions to ask, thresholds, authority) stays with the caller.

## Domain

System One: an HTTP API where a client posts `state` and typed `questions` (`noul` or `choice`) and gets `answers`. Judge: one upstream System One endpoint. Alias: a name that maps to a judge. Fallback order: the judge list tried when the first choice fails.

## Architecture

Python 3.11+, stdlib-only runtime. `src/simple_s1gw/config.py` loads TOML and the env file; `gateway.py` holds the HTTP handler, fallback loop, decision log and stats; `cli.py` is the entry point. Tests use a local fake upstream in `tests/conftest.py`.

## Verify

`uv run pytest -q`

## Backlog

Work is tracked on the home board in the private `smota/backlogs` repository. Open public issues here for external reports.

## Release

Trunk model: squash merge to `main`, then tag `vX.Y.Z` and publish with `gh release`. No packaged artifact beyond the tag in v0.

## Security

Binds `127.0.0.1` by default. Keys come only from an env file (0600 on POSIX) or the process environment and are never logged. The decision log omits request text unless `include_text` is set. Never commit env files or logs.
