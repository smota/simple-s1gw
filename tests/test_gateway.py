import http.client
import json
import os
import urllib.error
import urllib.request

import pytest

import simple_s1gw.gateway as gw
from conftest import CHOICE_REPLY, NOUL_REPLY, J
from simple_s1gw.config import ConfigError, load_config, load_env_file

REQ = {
    "model": "local-decider",
    "state": "README typo fix",
    "questions": {"tier": {"type": "noul", "criteria": {"capable": "needs a strong model"}}},
}


def post(base, body, path="/v1/systemone", with_headers=False):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            out = (r.status, json.loads(r.read()))
            return out + (r.headers,) if with_headers else out
    except urllib.error.HTTPError as e:
        out = (e.code, json.loads(e.read()))
        return out + (e.headers,) if with_headers else out


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return r.status, json.loads(r.read())


def records(log):
    with open(log, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def two(upstream, gateway, a_kw=None, b_kw=None, **gkw):
    a, b = upstream(**(a_kw or {})), upstream(**({"reply": CHOICE_REPLY} | (b_kw or {})))
    base, log = gateway(
        [J("local", a.url, model="local-decider"), J("remote", b.url, model="remote-decider")],
        aliases={"auto": "local"},
        **gkw,
    )
    return a, b, base, log


def test_alias_routing_returns_upstream_body(upstream, gateway):
    a, b = upstream(reply=NOUL_REPLY), upstream(reply=CHOICE_REPLY)
    base, _ = gateway([J("local", a.url, model="local-decider"), J("remote", b.url, model="remote-decider")], aliases={"auto": "remote"})
    status, body, headers = post(base, {**REQ, "model": "auto"}, with_headers=True)
    assert status == 200 and body == CHOICE_REPLY
    assert headers["X-S1GW-Judge"] == "remote"
    assert len(a.calls) == 0 and b.calls[0]["body"]["model"] == "remote-decider"


def test_route_by_model_and_judge_hint(upstream, gateway):
    a, b, base, _ = two(upstream, gateway)
    assert post(base, {**REQ, "model": "remote-decider"})[1] == CHOICE_REPLY
    status, body, headers = post(base, {**REQ, "model": "remote-decider", "judge": "local"}, with_headers=True)
    assert body == NOUL_REPLY and headers["X-S1GW-Judge"] == "local"
    assert "judge" not in a.calls[0]["body"]  # gateway hint is not forwarded


def test_explicit_judge_never_falls_back(upstream, gateway):
    a, b, base, log = two(upstream, gateway, a_kw={"status": 503})
    status, body = post(base, {**REQ, "judge": "local"})
    assert status == 502 and body["error"]["path"] == ["local:HTTP 503"]
    assert len(b.calls) == 0
    status, _ = post(base, {**REQ, "model": "local-decider"})  # explicit by model id too
    assert status == 502 and len(b.calls) == 0
    assert records(log)[0]["judge"] is None


def test_unknown_judge_is_400(upstream, gateway):
    a, b, base, _ = two(upstream, gateway)
    for body in ({**REQ, "judge": "nope"}, {**REQ, "model": "nope"}):
        status, out = post(base, body)
        assert status == 400 and out["error"]["code"] == "unknown_judge"
    assert not a.calls and not b.calls


def test_non_string_hint_is_400(upstream, gateway):
    a, b, base, _ = two(upstream, gateway)
    for body in ({**REQ, "judge": 5}, {**REQ, "model": ["x"]}, {**REQ, "judge": {"a": 1}}):
        assert post(base, body)[0] == 400


def test_alias_falls_back_on_5xx_and_reports_judge(upstream, gateway):
    a, b, base, log = two(upstream, gateway, a_kw={"status": 503})
    status, body, headers = post(base, {**REQ, "model": "auto"}, with_headers=True)
    assert status == 200 and body == CHOICE_REPLY and headers["X-S1GW-Judge"] == "remote"
    rec = records(log)[0]
    assert rec["judge"] == "remote" and rec["path"] == ["local:HTTP 503", "remote:ok"]


@pytest.mark.parametrize("code", [408, 429])
def test_alias_falls_back_on_408_429(upstream, gateway, code):
    a, b, base, _ = two(upstream, gateway, a_kw={"status": code})
    assert post(base, {**REQ, "model": "auto"})[1] == CHOICE_REPLY


def test_alias_falls_back_on_non_json(upstream, gateway):
    a, b, base, log = two(upstream, gateway, a_kw={"raw": b"HTTP/1.0 200 OK\r\nContent-Length: 4\r\n\r\nnope"})
    assert post(base, {**REQ, "model": "auto"})[1] == CHOICE_REPLY
    assert records(log)[0]["path"][0] == "local:invalid JSON"


def test_alias_falls_back_on_timeout(upstream, gateway):
    slow, good = upstream(delay=1.0), upstream(reply=CHOICE_REPLY)
    base, log = gateway([J("slow", slow.url, timeout_s=0.2), J("good", good.url)], aliases={"auto": "slow"})
    assert post(base, {**REQ, "model": "auto"})[0] == 200
    assert records(log)[0]["path"] == ["slow:timeout", "good:ok"]


def test_all_down_returns_json_error(upstream, gateway):
    a, b = upstream(status=500), upstream(status=502)
    base, log = gateway([J("a", a.url), J("b", b.url)])
    status, body = post(base, {k: v for k, v in REQ.items() if k != "model"})  # no hint: fallback order
    assert status == 502 and body["error"]["code"] == "all_judges_failed"
    assert body["error"]["path"] == ["a:HTTP 500", "b:HTTP 502"]
    assert records(log)[0]["judge"] is None


def test_client_error_does_not_fall_back(upstream, gateway):
    bad, good = upstream(status=400), upstream()
    base, _ = gateway([J("a", bad.url), J("b", good.url)], aliases={"auto": "a"})
    assert post(base, {**REQ, "model": "auto"})[0] == 502 and len(good.calls) == 0


def test_deadline_stops_fallback(upstream, gateway):
    slow, good = upstream(delay=0.6), upstream()
    base, log = gateway([J("slow", slow.url, timeout_s=5), J("good", good.url)], aliases={"auto": "slow"}, deadline_s=0.3)
    status, body = post(base, {**REQ, "model": "auto"})
    assert status == 502 and len(good.calls) == 0
    assert body["error"]["path"][0] == "slow:timeout" and "deadline" in body["error"]["path"][1]
    assert records(log)[0]["latency_ms"] < 600


def test_redirect_is_not_followed(upstream, gateway):
    target = upstream()
    redirector = upstream(status=302, headers={"Location": target.url})
    good = upstream(reply=CHOICE_REPLY)
    base, log = gateway([J("r", redirector.url, api_key="sk-test-123"), J("g", good.url)], aliases={"auto": "r"})
    status, body = post(base, {**REQ, "model": "auto"})
    assert status == 200 and body == CHOICE_REPLY
    assert target.calls == []  # nothing, so no key, reached the redirect target
    assert records(log)[0]["path"][0] == "r:HTTP 302"


def test_protocol_errors_are_upstream_failures(upstream, gateway):
    bad_status = upstream(raw=b"garbage\r\n\r\n")
    short = upstream(raw=b"HTTP/1.0 200 OK\r\nContent-Length: 100\r\n\r\nshort")
    deep = upstream(raw=b"HTTP/1.0 200 OK\r\n\r\n" + b"[" * 200000)
    good = upstream(reply=CHOICE_REPLY)
    base, log = gateway(
        [J("a", bad_status.url), J("b", short.url), J("c", deep.url), J("d", good.url)], aliases={"auto": "a"}, deadline_s=5
    )
    assert post(base, {**REQ, "model": "auto"})[1] == CHOICE_REPLY
    path = records(log)[0]["path"]
    assert path[0].startswith("a:protocol") and path[1].startswith("b:protocol") and path[2] == "c:invalid JSON"


def test_internal_error_is_a_generic_500(upstream, gateway, monkeypatch):
    a, b, base, _ = two(upstream, gateway)

    def boom(*args, **kwargs):
        raise RuntimeError("secret detail sk-xyz")

    monkeypatch.setattr(gw, "call_judge", boom)
    status, body = post(base, {**REQ, "model": "auto"})
    assert status == 500 and body["error"] == {"code": "internal_error", "message": "RuntimeError"}


def test_key_header_injection_and_no_leaks(upstream, gateway):
    a = upstream(status=500)
    base, log = gateway([J("a", a.url, api_key="sk-test-123")])
    status, body = post(base, {**REQ, "model": "a"})
    assert a.calls[0]["auth"] == "Bearer sk-test-123"
    assert "sk-test-123" not in json.dumps(body)
    assert "sk-test-123" not in json.dumps(get(base, "/stats")[1])
    assert "sk-test-123" not in open(log, encoding="utf-8").read()


def test_no_key_no_auth_header(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url)])
    post(base, {**REQ, "model": "a"})
    assert a.calls[0]["auth"] is None


def test_log_record_shape_has_no_text_or_keys(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url, api_key="sk-secret-999")])
    post(base, {**REQ, "state": "private words", "model": "a" })
    raw = open(log, encoding="utf-8").read()
    assert "private words" not in raw and "sk-secret-999" not in raw
    rec = json.loads(raw)
    assert set(rec) == {"ts", "id", "requested_model", "requested_judge", "judge", "path", "upstream_status", "latency_ms"}
    assert rec["judge"] == "a" and rec["upstream_status"] == 200 and isinstance(rec["latency_ms"], float)


def test_control_is_stripped_and_task_id_is_logged(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url)], log_text=True)
    assert post(base, {**REQ, "model": "a", "control": {"task_id": "home-42"}})[0] == 200
    assert "control" not in a.calls[0]["body"]
    rec = records(log)[0]
    assert rec["task_id"] == "home-42"
    assert "control" not in rec["request"]


def test_bench_control_skips_the_decision_log(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url)])
    assert post(base, {**REQ, "model": "a", "control": {"bench": True}})[0] == 200
    assert not os.path.exists(log) or records(log) == []


def test_task_id_is_absent_when_control_is_omitted(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url)])
    post(base, {**REQ, "model": "a"})
    assert "task_id" not in records(log)[0]


def test_control_must_be_an_object(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url)])
    status, body = post(base, {**REQ, "model": "a", "control": "task-1"})
    assert status == 400 and body["error"]["code"] == "bad_request"


def test_log_truncates_requested_model(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url)], aliases={"x" * 300: "a"})
    post(base, {**REQ, "model": "x" * 300})
    assert len(records(log)[0]["requested_model"]) == 128


def test_log_text_opt_in_and_private_file(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url)], log_text=True)
    post(base, {**REQ, "model": "a"})
    assert records(log)[0]["request"]["state"] == "README typo fix"
    if os.name != "nt":
        assert os.stat(log).st_mode & 0o077 == 0


def test_bad_requests(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url)])
    req = urllib.request.Request(base + "/v1/systemone", data=b"not json", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 400
    assert post(base, REQ, path="/nope")[0] == 404


def test_oversized_body_is_413(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url)])
    conn = http.client.HTTPConnection(base.removeprefix("http://"), timeout=10)
    conn.putrequest("POST", "/v1/systemone")
    conn.putheader("Content-Length", str(10**9))
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 413 and json.loads(resp.read())["error"]["code"] == "too_large"
    conn.close()


def test_health_and_stats(upstream, gateway):
    ok, bad = upstream(), upstream(status=500)
    base, _ = gateway([J("bad", bad.url), J("ok", ok.url)])
    assert get(base, "/health")[1]["status"] == "ok"
    nohint = {k: v for k, v in REQ.items() if k != "model"}
    post(base, nohint)
    post(base, nohint)
    stats = get(base, "/stats")[1]
    assert stats["requests"] == 2 and stats["failed"] == 0
    assert stats["judges"]["bad"]["error"] == 2 and stats["judges"]["ok"]["ok"] == 2


def write_cfg(tmp_path, body):
    cfg = tmp_path / "c.toml"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def test_load_config_and_env(tmp_path):
    env = tmp_path / "s1gw.env"
    env.write_text("# c\nREMOTE_API_KEY='abc'\nexport OTHER=xyz\n", encoding="utf-8")
    if os.name != "nt":
        env.chmod(0o600)
    cfg = write_cfg(
        tmp_path,
        'fallback = ["local", "remote"]\ndeadline_s = 3\n[aliases]\nauto = "remote"\n'
        '[judges.local]\nurl = "http://127.0.0.1:1/x"\nmodel = "local-decider"\n'
        '[judges.remote]\nurl = "https://example.invalid/s1"\napi_key_env = "REMOTE_API_KEY"\ntimeout_s = 2\n',
    )
    c = load_config(cfg, load_env_file(env))
    assert c.judges["remote"].api_key == "abc" and c.judges["remote"].timeout_s == 2.0 and c.deadline_s == 3.0
    assert c.plan({"model": "auto"}) == (["remote", "local"], False)
    assert c.plan({"model": "local-decider"}) == (["local"], True)
    assert c.plan({}) == (["local", "remote"], False)


@pytest.mark.parametrize(
    "body",
    [
        'fallback = ["x"]\n[judges.a]\nurl = "http://127.0.0.1:1"\n',
        '[judges.a]\nurl = "file:///etc/passwd"\n',
        '[judges.a]\nurl = "http://127.0.0.1:1"\ntimeout_s = 0\n',
        'deadline_s = 0\n[judges.a]\nurl = "http://127.0.0.1:1"\n',
        'fallback = []\n[judges.a]\nurl = "http://127.0.0.1:1"\n',
    ],
)
def test_config_rejects_bad_values(tmp_path, body):
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, body))


@pytest.mark.skipif(os.name == "nt", reason="permission bits are POSIX only")
def test_env_file_world_readable_refused(tmp_path):
    env = tmp_path / "s1gw.env"
    env.write_text("K=v\n", encoding="utf-8")
    env.chmod(0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        load_env_file(env)
    env.chmod(0o600)
    assert load_env_file(env) == {"K": "v"}


@pytest.mark.skipif(os.name != "nt", reason="Windows skips the permission check")
def test_env_file_permission_check_skipped_on_windows(tmp_path):
    env = tmp_path / "s1gw.env"
    env.write_text("K=v\n", encoding="utf-8")
    assert load_env_file(env) == {"K": "v"}
