"""
HTTP client for the private endpoints of Cumplo's API.

It only knows about requests and responses. It can log in, read and invest, and it must never be able to move money in
any other way.

"""

from collections.abc import Callable
from http import HTTPMethod, HTTPStatus
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any
from uuid import uuid4

import httpx
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_random_exponential
from tenacity.wait import wait_base

from cumplo_accountant.ports import (
    LoginRejectedError,
    SessionExpiredError,
    SourceBlockedError,
    SourceFormatError,
    SourceUnavailableError,
)
from cumplo_accountant.utils.constants import CUMPLO_CLIENT_KEY, CUMPLO_CLIENT_NAME

COOKIE = "bff_session"
INVEST_PATH = "/investments/CL"
MAX_ATTEMPTS = 3
TIMEOUT = httpx.Timeout(30, connect=5)
DEFAULT_WAIT = wait_random_exponential(multiplier=0.5, max=5)


def identify(name: str, key: str) -> dict[str, str]:
    """Build the headers that tell Cumplo who is asking."""
    return {"User-Agent": name} | ({"X-Client-Key": key} if key else {})


def build_http(host: str, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """
    Build the connection to Cumplo.

    It never remembers cookies, because it's shared by everybody and one person's session would reach another's request.

    """
    cookies = CookieJar(DefaultCookiePolicy(allowed_domains=[]))
    return httpx.Client(base_url=host, timeout=TIMEOUT, cookies=cookies, follow_redirects=False, transport=transport)


class CumploClient:
    """Client for the private endpoints of Cumplo's API."""

    def __init__(self, http: httpx.Client, wait: wait_base = DEFAULT_WAIT) -> None:
        self._http = http
        self._wait = wait

    def login(self, email: str, password: str) -> str:
        """Log in with a single request, and return the session."""
        response = self._send(HTTPMethod.POST, "/auth/login", json={"identifier": email, "password": password})
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            raise LoginRejectedError("The login was rejected")

        self._check(response, "login")
        if not (session := response.cookies.get(COOKIE)):
            raise SourceFormatError("The login answered without a session")
        return session

    def get(self, name: str, path: str, session: str, params: dict[str, str | int] | None = None) -> Any:
        """
        Read something, trying again when the failure may be temporary.

        The name describes the request in logs and errors, because the path contains personal data.

        """
        return self._retry(self._read_once, name, HTTPMethod.GET, path, session, params=params)

    def simulate(self, path: str, session: str, payload: dict[str, Any]) -> Any:
        """Simulate an investment, which changes nothing at Cumplo although it's a POST."""
        return self._retry(self._read_once, "simulation", HTTPMethod.POST, path, session, json={"data": payload})

    def _retry(self, read: Callable[..., Any], *args: Any, **options: Any) -> Any:
        """Read something, trying again when the failure may be temporary."""
        retrying = Retrying(
            retry=retry_if_exception_type(SourceUnavailableError),
            stop=stop_after_attempt(MAX_ATTEMPTS),
            wait=self._wait,
            reraise=True,
        )
        return retrying(read, *args, **options)

    def invest(self, session: str, payload: dict[str, Any]) -> httpx.Response:
        """
        Invest, with a single request.

        It must never be repeated, whatever the answer is. Cumplo isn't known to detect duplicates.

        """
        headers = {"Cookie": f"{COOKIE}={session}"}
        return self._send(HTTPMethod.POST, f"/inversionistas{INVEST_PATH}", headers=headers, json={"data": payload})

    def _read_once(self, name: str, method: HTTPMethod, path: str, session: str, **options: Any) -> Any:
        """Make a single reading."""
        headers = {"Cookie": f"{COOKIE}={session}"}
        response = self._send(method, f"/inversionistas{path}", headers=headers, **options)
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            raise SessionExpiredError(f"{name} needs a new login")

        self._check(response, name)
        try:
            return response.json()
        except ValueError:
            raise SourceFormatError(f"{name} answered without valid JSON") from None

    def _send(
        self, method: HTTPMethod, path: str, headers: dict[str, str] | None = None, **options: Any
    ) -> httpx.Response:
        """Send a request that says who is asking."""
        common = identify(CUMPLO_CLIENT_NAME, CUMPLO_CLIENT_KEY) | {"X-Request-ID": str(uuid4())}
        try:
            return self._http.request(method, path, headers=common | (headers or {}), **options)
        except httpx.HTTPError as error:
            # NOTE: Without the original error, because it holds the request with its secrets
            raise SourceUnavailableError(f"The request failed: {type(error).__name__}") from None

    @staticmethod
    def _check(response: httpx.Response, name: str) -> None:
        """Raise the error that corresponds to an unsuccessful answer."""
        description = f"{name} answered {response.status_code}"
        if response.status_code == HTTPStatus.FORBIDDEN:
            raise SourceBlockedError(description)
        if response.status_code == HTTPStatus.TOO_MANY_REQUESTS or response.is_server_error:
            raise SourceUnavailableError(description)
        if not response.is_success:
            raise SourceFormatError(description)
