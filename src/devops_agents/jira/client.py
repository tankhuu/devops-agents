"""Read-only Jira Cloud REST v3 client. Nothing here sends anything but GET."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from devops_agents.jira.adf import adf_to_markdown
from devops_agents.ticket_models import JiraTicket

KEY = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
FIELDS = ("summary", "description", "status", "issuetype", "priority", "labels", "components", "parent", "updated")
REQUIRED_ENV = ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")
PAGE_SIZE = 50
SEARCH_LIMIT = 200

GetJson = Callable[[str], Any]


class JiraError(Exception):
    """A Jira call failed. The message never contains credentials."""


class JiraClient:
    def __init__(self, base_url: str, get_json: GetJson):
        if not base_url.startswith("https://"):
            raise JiraError("JIRA_BASE_URL must start with https://")
        self.base_url = base_url.rstrip("/")
        self._get = get_json

    def search(self, jql: str, *, limit: int = SEARCH_LIMIT) -> list[dict]:
        issues: list[dict] = []
        token: str | None = None
        while True:
            params = {"jql": jql, "fields": ",".join(FIELDS), "maxResults": PAGE_SIZE}
            if token:
                params["nextPageToken"] = token
            page = self._get(f"{self.base_url}/rest/api/3/search/jql?{urllib.parse.urlencode(params)}")
            issues.extend(page.get("issues") or [])
            token = page.get("nextPageToken")
            if not token:
                return issues
            if len(issues) >= limit:
                raise JiraError(f"more than {limit} tickets match; narrow config/jira.yaml")

    def get_issue(self, key: str) -> dict:
        query = urllib.parse.urlencode({"fields": ",".join(FIELDS)})
        return self._get(f"{self.base_url}/rest/api/3/issue/{_key(key)}?{query}")

    def remote_links(self, key: str) -> tuple[str, ...]:
        links = self._get(f"{self.base_url}/rest/api/3/issue/{_key(key)}/remotelink") or []
        urls = ((link.get("object") or {}).get("url") for link in links)
        return tuple(url for url in urls if url)


def _key(key: str) -> str:
    if not KEY.fullmatch(key):
        raise JiraError(f"invalid ticket key: {key!r}")
    return key


def client_from_env(env: Mapping[str, str] | None = None) -> JiraClient:
    env = os.environ if env is None else env
    missing = [name for name in REQUIRED_ENV if not env.get(name)]
    if missing:
        raise JiraError(f"set these environment variables first: {', '.join(missing)}")
    raw = f"{env['JIRA_EMAIL']}:{env['JIRA_API_TOKEN']}".encode("utf-8")
    auth = "Basic " + base64.b64encode(raw).decode("ascii")
    return JiraClient(env["JIRA_BASE_URL"], lambda url: _http_get_json(url, auth))


def _http_get_json(url: str, auth: str, timeout: int = 30) -> Any:
    request = urllib.request.Request(url, headers={"Authorization": auth, "Accept": "application/json"})
    path = urllib.parse.urlsplit(url).path
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        hint = " (check JIRA_EMAIL and JIRA_API_TOKEN)" if exc.code in (401, 403) else ""
        raise JiraError(f"Jira returned HTTP {exc.code} for {path}{hint}") from None
    except urllib.error.URLError as exc:
        raise JiraError(f"cannot reach Jira: {exc.reason}") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise JiraError(f"Jira sent invalid JSON for {path}") from None


def parse_issue(payload: dict, remote_links: tuple[str, ...] = ()) -> JiraTicket:
    """Build a ticket from an issue payload. Raises ValueError for a type we do not handle, such as an Epic."""
    fields = payload.get("fields") or {}
    return JiraTicket(
        key=payload["key"],
        issue_type=(fields.get("issuetype") or {}).get("name", ""),
        summary=fields.get("summary") or "",
        description=adf_to_markdown(fields.get("description")),
        status=(fields.get("status") or {}).get("name", ""),
        updated_at=fields.get("updated") or "",
        priority=(fields.get("priority") or {}).get("name", ""),
        labels=tuple(fields.get("labels") or ()),
        components=tuple(item.get("name", "") for item in fields.get("components") or ()),
        parent_key=(fields.get("parent") or {}).get("key"),
        remote_links=remote_links,
    )
