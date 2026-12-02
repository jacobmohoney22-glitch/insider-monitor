from __future__ import annotations

import time
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter, Retry

BROWSER_UA = "Mozilla/5.0 (compatible; stock-analysis/1.0)"


class DeadlineExceeded(requests.RequestException):
    """The run's time budget is used up; callers treat this like any other fetch failure."""


class Deadline:
    def __init__(self, seconds: float, clock=time.monotonic):
        self._clock, self._end = clock, clock() + seconds

    def expired(self) -> bool:
        return self._clock() >= self._end

    def remaining(self) -> float:
        return max(0.0, self._end - self._clock())


class Http:
    """Polite client: SEC hosts get the identifying User-Agent and <10 req/s; others a browser-ish UA."""

    SEC_HOSTS = ("sec.gov",)

    def __init__(self, sec_user_agent: str, deadline: Deadline | None = None):
        self.sec_ua, self.deadline = sec_user_agent, deadline
        self._last: dict[str, float] = {}
        self.session = requests.Session()
        retries = Retry(total=2, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                        allowed_methods=("GET",))
        self.session.mount("https://", HTTPAdapter(max_retries=retries))

    def get(self, url: str, **kw) -> requests.Response:
        if self.deadline and self.deadline.expired():
            raise DeadlineExceeded("analysis time budget used up")
        host = urlparse(url).hostname or ""
        is_sec = host.endswith(self.SEC_HOSTS)
        gap = 0.15 if is_sec else 0.4
        wait = gap - (time.time() - self._last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.time()
        headers = {"User-Agent": self.sec_ua if is_sec else BROWSER_UA}
        headers.update(kw.pop("headers", {}))
        return self.session.get(url, headers=headers, timeout=(10, 30), **kw)
