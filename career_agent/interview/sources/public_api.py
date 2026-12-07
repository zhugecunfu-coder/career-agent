"""Channel 1: official APIs and sources whose terms permit this use.

There is deliberately no scraping helper and no anti-bot handling. A source is refused
unless the team confirms its terms were reviewed. Hosts on the deny list must go
through manual import. A 403 or 429 is final: never retry harder or work around it.
"""

import json
from collections.abc import Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from ...contracts import AdapterError
from ..models import QuestionRecord
from .base import ComplianceError

# Conservative default deny list, not legal advice. I have not verified each site's
# current terms, so extend this list after reading them.
BLOCKED_HOSTS = frozenset({
    "glassdoor.com", "glassdoor.sg", "indeed.com", "linkedin.com", "teamblind.com",
})


def is_blocked(host: str) -> bool:
    host = host.lower()
    return any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_HOSTS)


Mapper = Callable[[object, str, str], Iterable[QuestionRecord]]


class PublicApiSource:
    def __init__(
        self,
        name: str,
        endpoint_template: str,  # e.g. "https://api.example.org/v1/questions?company={company}&role={role}"
        mapper: Mapper,  # turns the API payload into QuestionRecord objects with a SourceInfo
        *,
        terms_reviewed: bool,
        timeout: float = 10.0,
        opener=urlopen,
        user_agent: str = "SC6117-CareerAgent/0.1 (course project)",
    ) -> None:
        parsed = urlparse(endpoint_template)
        host = parsed.hostname or ""
        if is_blocked(host):
            raise ComplianceError(f"{host} does not allow automated collection. Use manual import.")
        if not terms_reviewed:
            raise ComplianceError("Confirm the source's terms allow this use (terms_reviewed=True).")
        if parsed.scheme != "https":
            raise ComplianceError("Only https sources are supported.")
        self.name = name
        self._template, self._host = endpoint_template, host
        self._mapper, self._timeout = mapper, timeout
        self._opener, self._user_agent = opener, user_agent

    def fetch(self, company: str, role: str) -> tuple[QuestionRecord, ...]:
        url = self._template.format(company=quote(company), role=quote(role))
        if urlparse(url).hostname != self._host:
            raise ComplianceError("The request URL left the approved host.")
        request = Request(url, headers={"User-Agent": self._user_agent, "Accept": "application/json"})
        try:
            with self._opener(request, timeout=self._timeout) as response:
                payload = json.load(response)
        except TimeoutError as error:
            raise TimeoutError(f"{self.name} timed out") from error
        except HTTPError as error:
            raise AdapterError(f"{self.name} refused the request ({error.code}); not retrying") from error
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise TimeoutError(f"{self.name} timed out") from error
            raise AdapterError(f"{self.name} is unreachable: {error.reason}") from error
        except (ValueError, UnicodeError) as error:
            raise AdapterError(f"{self.name} returned unreadable JSON") from error
        try:
            return tuple(self._mapper(payload, company, role))
        except (KeyError, TypeError, ValueError) as error:
            raise AdapterError(f"{self.name} returned an unexpected shape") from error