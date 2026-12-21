import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nba.web import ORIGIN, create_app


def test_local_only():
    with TestClient(create_app("test")) as client:
        assert client.get("/").status_code == 200
        for data in (
            {"case": "normal", "token": "test", "provider": "foundry"},
            {"case": "normal", "token": "x"},
        ):
            with client.websocket_connect("/api/ws/run", headers={"origin": ORIGIN}) as ws:
                ws.send_json(data)
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
        with client.websocket_connect("/api/ws/run", headers={"origin": ORIGIN}) as ws:
            ws.send_json({"case": "demo", "token": "test"})
            kinds = []
            while True:
                frame = ws.receive_json()
                kinds.append(frame["kind"])
                if frame["kind"] in ("result", "error"):
                    break
            assert set(kinds) == {"started", "event", "node_done", "result"}
            assert "103–91" in frame["result"]["final_brief"]
