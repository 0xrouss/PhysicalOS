from fastapi.testclient import TestClient

from physical_os.app import create_app
from physical_os.storage import Settings, init_config


def test_operator_display_assets_are_local_and_contain_no_credentials(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    for address in ("127.0.0.1", "192.0.2.2"):
        with TestClient(create_app(settings), client=(address, 30000)) as client:
            for asset in ("/", "/operator.js", "/brand/physicalos-logo-dark.svg", "/brand/favicon.svg", "/favicon.ico"):
                response = client.get(asset)
                assert response.status_code == (200 if address == "127.0.0.1" else 403)
                assert settings.operator_token.encode() not in response.content
                assert settings.mcp_token.encode() not in response.content
                if response.status_code == 200:
                    assert response.headers["Cache-Control"] == "no-store"
                    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]



def test_dashboards_are_served_with_their_assets(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    with TestClient(create_app(settings), client=("127.0.0.1", 30000)) as client:
        for view in ("1", "2"):
            page = client.get(f"/dashboard/{view}")
            assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
            assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
            assert settings.operator_token.encode() not in page.content
            for asset in ("/dash/core.js", "/dash/models.js", "/dash/dash.js", "/dash/dash.css", f"/dash/d{view}.css"):
                assert asset.encode() in page.content
                response = client.get(asset)
                assert response.status_code == 200, asset
                assert response.headers["Cache-Control"] == "no-store"
        # Creating a rule by hand needs the operator token and a valid rule.
        assert client.post("/api/operator/rules", json={}).status_code == 401
        auth = {"Authorization": f"Bearer {settings.operator_token}"}
        response = client.post("/api/operator/rules", json={"then": [{"say": "hola"}]}, headers=auth)
        assert response.status_code == 422 and response.json()["error"]["code"] == "INVALID_ARGUMENT"
    with TestClient(create_app(settings), client=("192.0.2.2", 30000)) as client:
        assert client.get("/dashboard/1").status_code == 403
