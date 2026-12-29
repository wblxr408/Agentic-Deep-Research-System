from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import config


def test_provider_catalog_offers_agnes_pro_without_changing_the_first_choice():
    app = FastAPI()
    app.include_router(config.router)
    app.dependency_overrides[config.require_principal] = lambda: object()

    with TestClient(app) as client:
        response = client.get("/api/v1/config/llm/providers")

    assert response.status_code == 200
    agnes = next(p for p in response.json()["providers"] if p["id"] == "agnes")
    choices = agnes["models"]
    assert choices[0]["id"] == "agnes-3.0-flash"
    assert [m["id"] for m in choices if m["name"] == "Agnes 3.0 Pro"] == ["agnes-3.0-pro"]
