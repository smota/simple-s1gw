import json
import os
import urllib.error
import urllib.request

import pytest

from conftest import CHOICE_REPLY, NOUL_REPLY, J
from simple_s1gw.config import ConfigError, load_config, load_env_file

REQ = {
    "model": "d3-flash",
    "state": "README typo fix",
    "questions": {"tier": {"type": "noul", "criteria": {"capable": "needs a strong model"}}},
}


def post(base, body, path="/v1/systemone"):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return r.status, json.loads(r.read())


def records(log):
    with open(log, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_alias_routing_returns_upstream_body(upstream, gateway):
    a, b = upstream(reply=NOUL_REPLY), upstream(reply=CHOICE_REPLY)
    base, _ = gateway([J("d3", a.url, model="d3-flash"), J("munito", b.url, model="decider-b")], aliases={"auto": "munito"})
    status, body = post(base, {**REQ, "model": "auto"})
    assert status == 200 and body == CHOICE_REPLY
    assert len(a.calls) == 0 and len(b.calls) == 1
    assert b.calls[0]["body"]["model"] == "decider-b"  # model rewritten to the judge's own


def test_route_by_model_and_judge_hint(upstream, gateway):
    a, b = upstream(), upstream(reply=CHOICE_REPLY)
    base, _ = gateway([J("d3", a.url, model="d3-flash"), J("munito", b.url, model="decider-b")])
    assert post(base, {**REQ, "model": "decider-b"})[1] == CHOICE_REPLY
    assert post(base, {**REQ, "model": "other", "judge": "d3"})[1] == NOUL_REPLY
    assert "judge" not in a.calls[0]["body"]  # gateway hint is not forwarded


def test_fallback_on_5xx(upstream, gateway):
    bad, good = upstream(status=503), upstream(reply=CHOICE_REPLY)
    base, log = gateway([J("d3", bad.url), J("munito", good.url)])
    status, body = post(base, {**REQ, "judge": "d3"})
    assert status == 200 and body == CHOICE_REPLY
    rec = records(log)[0]
    assert rec["judge"] == "munito" and rec["path"] == ["d3:HTTP 503", "munito:ok"]


def test_fallback_on_timeout(upstream, gateway):
    slow, good = upstream(delay=1.0), upstream()
    base, log = gateway([J("slow", slow.url, timeout_s=0.2), J("good", good.url)])
    status, _ = post(base, {**REQ, "judge": "slow"})
    assert status == 200
    assert records(log)[0]["path"] == ["slow:timeout", "good:ok"]


def test_all_down_returns_json_error(upstream, gateway):
    a, b = upstream(status=500), upstream(status=502)
    base, log = gateway([J("a", a.url), J("b", b.url)])
    status, body = post(base, REQ)
    assert status == 502
    assert body["error"]["code"] == "all_judges_failed"
    assert body["error"]["path"] == ["a:HTTP 500", "b:HTTP 502"]
    assert records(log)[0]["judge"] is None


def test_client_error_does_not_fall_back(upstream, gateway):
    bad, good = upstream(status=400), upstream()
    base, _ = gateway([J("a", bad.url), J("b", good.url)])
    status, _ = post(base, REQ)
    assert status == 502 and len(good.calls) == 0


def test_key_header_injection(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url, api_key="sk-test-123")])
    post(base, REQ)
    assert a.calls[0]["auth"] == "Bearer sk-test-123"


def test_no_key_no_auth_header(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url)])
    post(base, REQ)
    assert a.calls[0]["auth"] is None


def test_log_record_shape_has_no_text_or_keys(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url, api_key="sk-secret-999")])
    post(base, {**REQ, "state": "private words"})
    raw = open(log, encoding="utf-8").read()
    assert "private words" not in raw and "sk-secret-999" not in raw
    rec = json.loads(raw)
    assert set(rec) == {"ts", "id", "requested_model", "requested_judge", "judge", "path", "upstream_status", "latency_ms"}
    assert rec["requested_model"] == "d3-flash" and rec["judge"] == "a" and rec["upstream_status"] == 200
    assert isinstance(rec["latency_ms"], float)


def test_log_text_opt_in(upstream, gateway):
    a = upstream()
    base, log = gateway([J("a", a.url)], log_text=True)
    post(base, REQ)
    assert records(log)[0]["request"]["state"] == "README typo fix"


def test_bad_requests(upstream, gateway):
    a = upstream()
    base, _ = gateway([J("a", a.url)])
    req = urllib.request.Request(base + "/v1/systemone", data=b"not json", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 400
    assert post(base, REQ, path="/nope")[0] == 404


def test_health_and_stats(upstream, gateway):
    ok, bad = upstream(), upstream(status=500)
    base, _ = gateway([J("bad", bad.url), J("ok", ok.url)])
    assert get(base, "/health")[1]["status"] == "ok"
    post(base, REQ)
    post(base, REQ)
    stats = get(base, "/stats")[1]
    assert stats["requests"] == 2 and stats["failed"] == 0
    assert stats["judges"]["bad"]["error"] == 2 and stats["judges"]["ok"]["ok"] == 2
    assert stats["judges"]["ok"]["avg_ms"] >= 0


def test_load_config_and_env(tmp_path):
    env = tmp_path / "s1gw.env"
    env.write_text("# c\nMUNITO_API_KEY='abc'\nexport OTHER=xyz\n", encoding="utf-8")
    if os.name != "nt":
        env.chmod(0o600)
    cfg = tmp_path / "c.toml"
    cfg.write_text(
        'fallback = ["d3", "munito"]\n[aliases]\nauto = "d3"\n'
        '[judges.d3]\nurl = "http://127.0.0.1:1/x"\nmodel = "d3-flash"\n'
        '[judges.munito]\nurl = "https://example.invalid/s1"\napi_key_env = "MUNITO_API_KEY"\ntimeout_s = 2\n',
        encoding="utf-8",
    )
    c = load_config(cfg, load_env_file(env))
    assert c.judges["munito"].api_key == "abc" and c.judges["munito"].timeout_s == 2.0
    assert c.order("auto") == ["d3", "munito"] and c.order("d3-flash") == ["d3", "munito"]
    assert c.order("munito") == ["munito", "d3"]


def test_config_rejects_unknown_judge(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('fallback = ["x"]\n[judges.a]\nurl = "http://127.0.0.1:1"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(cfg)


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
