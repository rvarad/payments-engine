def test_healthz_returns_200(client):
    assert client.get("/healthz").status_code == 200
