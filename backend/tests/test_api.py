"""Integration tests for the dashboard API: authentication, role scoping, secrets never exposed."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from anchorline.api.app import create_app
from anchorline.database.models import Family, Opportunity
from tests.conftest import open_position


@pytest.fixture()
def client(sim):
    return TestClient(create_app())


def login(c, user, pw):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_health_and_auth_required(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/ready").json()["environment"] == "SIMULATION"
    assert client.get("/api/head/overview").status_code == 401
    assert client.get("/api/head/overview", headers={"Authorization": "Bearer forged.token"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "karthik", "password": "wrong"}).status_code == 401


def test_role_matrix(client, sim):
    head = login(client, "karthik", "head-pass-123")
    exe = login(client, "anand", "exec-pass-123")
    fam = login(client, "family03", "family-pass-123")
    head_routes = ["/api/head/overview", "/api/head/intelligence", "/api/head/pipeline", "/api/head/portfolio",
                   "/api/head/risk", "/api/head/learning", "/api/head/email", "/api/head/costs", "/api/head/system",
                   "/api/families"]
    for r in head_routes:
        assert client.get(r, headers=head).status_code == 200, r
        assert client.get(r, headers=exe).status_code == 403, r
        assert client.get(r, headers=fam).status_code == 403, r
    assert client.get("/api/executive/summary", headers=exe).status_code == 200
    assert client.get("/api/executive/summary", headers=head).status_code == 200
    assert client.get("/api/executive/summary", headers=fam).status_code == 403
    me = client.get("/api/family/me", headers=fam).json()
    assert me["family"]["code"] == "F03" and me["sum_validated"] is True
    assert client.get("/api/family/me", headers=head).status_code == 403


def test_family_allocations_sum_exactly(client, sim):
    open_position(sim)
    sim.run("reconcile")
    head = login(client, "karthik", "head-pass-123")
    data = client.get("/api/families", headers=head).json()
    assert len(data["families"]) == 14 and data["sum_validated"] is True


def test_decision_inspector_full_trace(client, sim):
    open_position(sim)
    head = login(client, "karthik", "head-pass-123")
    opp = sim.s.execute(select(Opportunity)).scalars().first()
    d = client.get(f"/api/head/decision/{opp.opportunity_id}", headers=head).json()
    for k in ("event", "evidence", "agent_analyses", "proposals", "critic_reviews", "scores", "risk_checks",
              "order_intents", "broker_orders", "fills", "positions", "transitions", "audit"):
        assert d[k], k
    assert len({a["agent"] for a in d["agent_analyses"]}) >= 5  # research, financial, market, ai-risk, decision


def test_no_secrets_or_password_hashes_in_responses(client, sim):
    head = login(client, "karthik", "head-pass-123")
    blob = "".join(client.get(r, headers=head).text for r in
                   ["/api/head/overview", "/api/head/system", "/api/head/email", "/api/head/costs", "/api/auth/me"])
    for needle in ("test-secret-key-not-for-production", "scrypt$", "head-pass-123", "password_hash"):
        assert needle not in blob


def test_no_write_endpoints_for_trading_or_policy(client):
    paths = {r.path: getattr(r, "methods", set()) for r in client.app.routes}
    writable = [p for p, m in paths.items() if m and ({"POST", "PUT", "PATCH", "DELETE"} & m)]
    assert sorted(writable) == ["/api/auth/login", "/api/auth/view"]  # both only issue read-only sessions


def test_login_rate_limited(client):
    codes = [client.post("/api/auth/login", json={"username": "karthik", "password": "x"}).status_code for _ in range(12)]
    assert 429 in codes


def test_request_size_limit(client):
    r = client.post("/api/auth/login", content=b"x" * 70000, headers={"content-type": "application/json"})
    assert r.status_code == 413


def _view(c, view, family_id=None):
    r = c.post("/api/auth/view", json={"view": view, "family_id": family_id})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_open_view_sessions_keep_role_and_family_scoping(client, sim):
    fams = client.get("/api/auth/views").json()["families"]
    assert len(fams) == 14 and set(fams[0]) == {"family_id", "name"}
    head, exe = _view(client, "head"), _view(client, "executive")
    f1, f2 = fams[0]["family_id"], fams[1]["family_id"]
    fam = _view(client, "family", f1)
    assert client.get("/api/head/overview", headers=head).status_code == 200
    assert client.get("/api/head/overview", headers=exe).status_code == 403
    assert client.get("/api/head/overview", headers=fam).status_code == 403
    assert client.get("/api/executive/summary", headers=exe).status_code == 200
    assert client.get("/api/family/me", headers=fam).json()["family"]["display_name"] == fams[0]["name"]
    assert client.get(f"/api/family/{f2}", headers=fam).status_code == 403  # still cannot read another family
    assert client.post("/api/auth/view", json={"view": "family", "family_id": "fam_nope"}).status_code == 404
    assert client.post("/api/auth/view", json={"view": "family"}).status_code == 404
    assert client.post("/api/auth/view", json={"view": "admin"}).status_code == 422
    assert client.get("/api/head/overview").status_code == 401  # a token is still required on every data route


def test_open_view_can_be_disabled(client, sim, monkeypatch):
    from anchorline.core.config import get_settings
    monkeypatch.setattr(get_settings(), "OPEN_DASHBOARD_ACCESS", False)
    assert client.post("/api/auth/view", json={"view": "head"}).status_code == 404
    assert client.get("/api/auth/views").status_code == 404
