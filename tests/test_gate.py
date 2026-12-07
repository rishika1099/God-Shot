"""Password gate: off by default, blocks everything but /login and /health when GODSHOT_PASSWORD is set."""

from fastapi.testclient import TestClient

from godshot.web.app import app


def test_gate_off_without_password(monkeypatch):
    monkeypatch.delenv("GODSHOT_PASSWORD", raising=False)
    c = TestClient(app)
    assert c.get("/api/status").status_code == 200


def test_gate_blocks_and_lets_in(monkeypatch):
    monkeypatch.setenv("GODSHOT_PASSWORD", "open sesame")
    c = TestClient(app, base_url="https://testserver")
    assert c.get("/health").status_code == 200
    assert c.get("/api/status").status_code == 401
    r = c.get("/static/index.html", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    form = {"content-type": "application/x-www-form-urlencoded"}
    bad = c.post("/login", content="password=nope&next=/", headers=form)
    assert bad.status_code == 401
    ok = c.post(
        "/login",
        content="password=open+sesame&next=//evil.example",
        headers=form,
        follow_redirects=False,
    )
    assert ok.status_code == 303 and ok.headers["location"] == "/"
    assert c.get("/api/status").status_code == 200


def test_second_job_for_same_clip_joins_the_running_one():
    import threading

    from godshot.web import app as web

    release = threading.Event()
    first = web._start_job("reshoot", "clip_x", lambda job: release.wait(5))
    second = web._start_job("reshoot", "clip_x", lambda job: None)
    other = web._start_job("reshoot", "clip_y", lambda job: None)
    assert second == first and other != first
    release.set()
