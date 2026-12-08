"""Web job runner: lost jobs say so, and heavy jobs queue instead of running all at once."""

import threading
import time

from fastapi.testclient import TestClient

from godshot.web import app as web


def test_lost_job_says_server_restarted():
    r = TestClient(web.app).get("/api/job/doesnotexist")
    assert r.status_code == 404
    assert "job not found" in r.json()["detail"]
    assert "restarted" in r.json()["detail"]


def test_heavy_jobs_wait_for_a_slot(monkeypatch):
    monkeypatch.setattr(web, "_HEAVY_SLOTS", threading.BoundedSemaphore(1))
    gate = threading.Event()
    first = web._start_job("reshoot", "clip_a", lambda job: gate.wait(5))
    second = web._start_job("reshoot", "clip_b", lambda job: None)
    time.sleep(0.2)
    assert web.JOBS[second]["stage"] == "queued"
    assert web.JOBS[second]["status"] == "running"
    gate.set()
    for _ in range(50):
        if web.JOBS[second]["status"] == "done":
            break
        time.sleep(0.05)
    assert web.JOBS[first]["status"] == "done"
    assert web.JOBS[second]["status"] == "done"


def test_max_heavy_jobs_env(monkeypatch):
    monkeypatch.setenv("GODSHOT_MAX_HEAVY_JOBS", "3")
    assert web._max_heavy_jobs() == 3
    monkeypatch.setenv("GODSHOT_MAX_HEAVY_JOBS", "zero")
    assert web._max_heavy_jobs() == 2
