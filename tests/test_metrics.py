"""GET /metrics in the Prometheus text format."""

from httpx import AsyncClient

from seesee import keys
from tests.conftest import create_test_app


async def test_metrics_need_a_credential(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header)
    assert (await client.get("/metrics")).status_code == 401
    headers = {"Authorization": f"Bearer {app['api_key']}"}
    assert (await client.get("/metrics", headers=headers)).status_code == 403


async def test_metrics_count_email_by_app_and_status(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    await create_test_app(client, admin_auth_header, name="Silent")
    for status in ("sent", "sent", 'odd"\n\\status'):
        await client.post(
            "/api/v1/log",
            json={"to": ["a@b.example"], "from": "c@d.example", "subject": "S", "status": status},
            headers={"Authorization": f"Bearer {app['api_key']}"},
        )
    _id, token = await keys.create_key(
        label="prometheus", app_id=None, scopes=["apps:read"], expires_at=None, created_by="test"
    )
    resp = await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
    lines = resp.text.splitlines()
    assert 'seesee_emails{app="test-app",status="sent"} 2' in lines
    assert 'seesee_emails{app="test-app",status="odd\\"\\n\\\\status"} 1' in lines
    assert "seesee_apps 2" in lines
    assert any(
        line.startswith('seesee_last_email_timestamp_seconds{app="test-app"} 1') for line in lines
    )
    assert not any("silent" in line for line in lines if "last_email" in line)
    assert "a@b.example" not in resp.text
