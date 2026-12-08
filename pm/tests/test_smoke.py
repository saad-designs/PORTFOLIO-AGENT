import httpx
import respx

from pm.smoke import main

URL = "http://127.0.0.1:8001"


@respx.mock
def test_smoke_exits_nonzero_when_unhealthy(capsys):
    respx.get(f"{URL}/api/health").mock(return_value=httpx.Response(200, json={"status": "down"}))
    assert main(["--url", URL, "--timeout", "0.3", "--interval", "0.1"]) == 1
    assert "FAILED" in capsys.readouterr().out


@respx.mock
def test_smoke_degraded_is_success(capsys):
    respx.get(f"{URL}/api/health").mock(return_value=httpx.Response(200, json={"status": "degraded"}))
    assert main(["--url", URL, "--timeout", "5", "--interval", "0.1"]) == 0
    assert "degraded" in capsys.readouterr().out


@respx.mock
def test_smoke_recovers_after_connection_errors():
    route = respx.get(f"{URL}/api/health")
    route.side_effect = [httpx.ConnectError("refused"),
                         httpx.Response(200, json={"status": "ok"})]
    assert main(["--url", URL + "/", "--timeout", "5", "--interval", "0.05"]) == 0


@respx.mock
def test_smoke_http_error_status_fails():
    respx.get(f"{URL}/api/health").mock(return_value=httpx.Response(502))
    assert main(["--url", URL, "--timeout", "0.3", "--interval", "0.1"]) == 1
