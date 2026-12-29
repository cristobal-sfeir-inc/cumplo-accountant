"""Tests for how the service identifies itself to Cumplo."""

import httpx

from cumplo_accountant.integrations.cumplo.client import CumploClient, build_http, identify


def test_the_key_is_sent_only_when_there_is_one() -> None:
    assert identify("cumplo-alerts", "abc") == {"User-Agent": "cumplo-alerts", "X-Client-Key": "abc"}
    assert identify("cumplo-alerts", "") == {"User-Agent": "cumplo-alerts"}


def test_a_reading_never_claims_to_come_from_the_site() -> None:
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    CumploClient(build_http("https://cumplo.test", httpx.MockTransport(answer))).get("balance", "/x", "session")

    headers = requests[0].headers
    assert headers["User-Agent"] == "cumplo-alerts"
    assert not {"origin", "referer", "x-request-origin"} & set(headers)
