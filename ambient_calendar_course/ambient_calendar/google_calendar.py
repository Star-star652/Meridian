"""Minimal, local-credential Google Calendar projection.

This module never creates a calendar, sends invitations, or infers event times.
The local application remains the source of truth. A returned result means the
corresponding Google operation was acknowledged, not merely queued locally.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx


CALENDAR_API = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
APP_SCOPE = "https://www.googleapis.com/auth/calendar.app.created"


class GoogleCalendarError(RuntimeError):
    """An operation failed; the caller must retain its pending/error state."""


class GoogleCalendarConflict(GoogleCalendarError):
    """Google was edited or deleted independently; never silently overwrite it."""


def validate_calendar_id(calendar_id: str) -> str:
    """The prototype deliberately supports only dedicated secondary calendars."""
    calendar_id = str(calendar_id or "").strip()
    if not re.fullmatch(r"[^\s/@]+@group\.calendar\.google\.com", calendar_id):
        raise GoogleCalendarError(
            "Configure the dedicated secondary calendar ID returned by "
            "scripts/google_authorize.py; 'primary' and account email IDs are refused."
        )
    return calendar_id


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Atomic token replacement, owner-only permissions on POSIX systems."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".google-token-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class GoogleCalendar:
    def __init__(
        self,
        config: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.calendar_id = validate_calendar_id(config.get("calendar_id", ""))
        token_file = config.get("token_file")
        if not isinstance(token_file, (str, os.PathLike)) or not str(token_file).strip():
            raise GoogleCalendarError("Google Calendar token_file must be a local file path.")
        self.token_file = Path(token_file).expanduser()
        try:
            self.zone = ZoneInfo(str(config.get("timezone", "Asia/Shanghai")))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise GoogleCalendarError("Configure a valid IANA timezone, e.g. Asia/Shanghai.") from exc
        self.transport = transport
        self._lock = asyncio.Lock()

    @staticmethod
    def event_id(item: dict[str, Any]) -> str:
        item_id = str(item.get("id", ""))
        if not re.fullmatch(r"[0-9a-fA-F]{32}", item_id):
            raise GoogleCalendarError("Item id must contain exactly 32 hexadecimal characters.")
        generation = item.get("calendar_generation", 0)
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            raise GoogleCalendarError("calendar_generation must be a non-negative integer.")
        result = f"ac{item_id.lower()}g{generation}"
        if item.get("google_event_id") and item["google_event_id"] != result:
            raise GoogleCalendarConflict(
                "Stored Google event ID does not match this item's calendar generation."
            )
        return result

    def _read_token(self) -> dict[str, Any]:
        try:
            with self.token_file.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise GoogleCalendarError(
                "Cannot read the local Google token file. Run scripts/google_authorize.py."
            ) from exc
        if not isinstance(data, dict):
            raise GoogleCalendarError("Google token file must contain a JSON object.")
        if data.get("token_uri", TOKEN_URL) != TOKEN_URL:
            raise GoogleCalendarError("Only Google's official OAuth token endpoint is supported.")
        return data

    @staticmethod
    def _token_valid(data: dict[str, Any]) -> bool:
        if not isinstance(data.get("token"), str) or not data["token"]:
            return False
        expiry = data.get("expiry")
        if not expiry:
            # Imported credentials may omit expiry; a 401 still forces one refresh.
            return True
        try:
            expires_at = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            return expires_at > datetime.now(timezone.utc) + timedelta(seconds=60)
        except ValueError:
            return False

    async def _refresh(self, client: httpx.AsyncClient, data: dict[str, Any]) -> dict[str, Any]:
        keys = ("refresh_token", "client_id", "client_secret")
        if not all(isinstance(data.get(key), str) and data[key] for key in keys):
            raise GoogleCalendarError(
                "Google authorization expired and has no refresh credentials. "
                "Run scripts/google_authorize.py --reauthorize."
            )
        try:
            response = await client.post(
                TOKEN_URL,
                data={"grant_type": "refresh_token", **{key: data[key] for key in keys}},
            )
        except httpx.RequestError as exc:
            raise GoogleCalendarError("Google OAuth is unreachable; calendar sync remains pending.") from exc
        if response.status_code != 200:
            raise GoogleCalendarError(
                f"Google token refresh failed (HTTP {response.status_code}). "
                "Check connectivity or run scripts/google_authorize.py --reauthorize."
            )
        try:
            payload = response.json()
            token = payload["access_token"]
            expires_in = int(payload.get("expires_in", 3600))
            if not isinstance(token, str) or not token or expires_in <= 0:
                raise ValueError
        except (ValueError, KeyError, TypeError) as exc:
            raise GoogleCalendarError("Google returned an invalid token response.") from exc
        refreshed = dict(data)
        refreshed["token"] = token
        refreshed["expiry"] = (
            datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        ).isoformat()
        if payload.get("refresh_token"):
            refreshed["refresh_token"] = payload["refresh_token"]
        try:
            write_private_json(self.token_file, refreshed)
        except OSError as exc:
            raise GoogleCalendarError("Could not save refreshed Google credentials locally.") from exc
        return refreshed

    async def _request(
        self,
        client: httpx.AsyncClient,
        credentials: dict[str, Any],
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        extra_headers = kwargs.pop("headers", {})
        for attempt in range(2):
            try:
                response = await client.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {credentials['token']}", **extra_headers},
                    **kwargs,
                )
            except httpx.RequestError as exc:
                raise GoogleCalendarError(
                    "Google Calendar request did not complete. Keep sync pending and retry "
                    "with the same item ID; do not report success."
                ) from exc
            if response.status_code != 401 or attempt:
                return response
            refreshed = await self._refresh(client, credentials)
            credentials.clear()
            credentials.update(refreshed)
        raise AssertionError("unreachable")

    @staticmethod
    def _check(response: httpx.Response, operation: str, accepted: tuple[int, ...]) -> None:
        if response.status_code in accepted:
            return
        if response.status_code == 412:
            raise GoogleCalendarConflict(
                "Google Calendar changed after it was read. Review the conflict before retrying."
            )
        explanations = {
            401: "Authorization was rejected; reauthorize the local Google connection.",
            403: "Check Calendar API enablement, app-created scope, and access to the dedicated calendar.",
            404: "The calendar or event is absent or not accessible; verify the configured calendar ID.",
            410: "The event was deleted; a deliberate restore requires a new calendar_generation.",
            429: "Google rate-limited the request; leave it pending and retry later.",
        }
        explanation = explanations.get(response.status_code, "Leave sync pending/error and retry after resolving the failure.")
        raise GoogleCalendarError(f"Google Calendar {operation} failed (HTTP {response.status_code}). {explanation}")

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except ValueError as exc:
            raise GoogleCalendarError("Google Calendar returned invalid event JSON; sync is not confirmed.") from exc

    def _event_body(self, item: dict[str, Any]) -> dict[str, Any]:
        title = str(item.get("title", "")).strip()
        if not title:
            raise GoogleCalendarError("A Google event needs a non-empty title.")
        parsed: list[datetime] = []
        for key in ("start_at", "end_at"):
            try:
                value = datetime.fromisoformat(str(item.get(key, "")).replace("Z", "+00:00"))
                if value.tzinfo is None or value.utcoffset() is None:
                    raise ValueError
                parsed.append(value.astimezone(self.zone))
            except (ValueError, OverflowError) as exc:
                raise GoogleCalendarError(
                    f"{key} must be an explicit ISO 8601 timestamp with UTC offset. "
                    "Tasks without a known event interval stay local."
                ) from exc
        if parsed[1] <= parsed[0]:
            raise GoogleCalendarError("Event end_at must be later than start_at.")
        return {
            "summary": title,
            "description": f"Meridian · local item {item['id']}",
            "start": {"dateTime": parsed[0].isoformat(), "timeZone": str(self.zone)},
            "end": {"dateTime": parsed[1].isoformat(), "timeZone": str(self.zone)},
            "visibility": "private",
            "reminders": {"useDefault": False},
            "extendedProperties": {"private": {
                "ambient_item_id": str(item["id"]).lower(),
                "ambient_generation": str(item.get("calendar_generation", 0)),
            }},
        }

    @staticmethod
    def _owned(resource: dict[str, Any], item: dict[str, Any], event_id: str) -> None:
        if resource.get("id") != event_id:
            raise GoogleCalendarConflict("Google returned a different event ID; refusing to modify it.")
        marker = resource.get("extendedProperties", {}).get("private", {})
        if (marker.get("ambient_item_id") != str(item["id"]).lower()
                or marker.get("ambient_generation") != str(item.get("calendar_generation", 0))):
            raise GoogleCalendarConflict("The Google event lacks this item's ownership marker; refusing to modify it.")
        if resource.get("attendees"):
            raise GoogleCalendarConflict("The managed event now has guests; this prototype never modifies invitations.")

    @staticmethod
    def _result(resource: dict[str, Any], event_id: str) -> dict[str, Any]:
        if resource.get("id") != event_id or resource.get("status") == "cancelled":
            raise GoogleCalendarError("Google did not confirm an active event with the expected ID.")
        if not isinstance(resource.get("etag"), str) or not resource["etag"]:
            raise GoogleCalendarError("Google omitted the active event etag; sync cannot be safely confirmed.")
        return {"event_id": event_id, "event_url": resource.get("htmlLink"), "etag": resource.get("etag")}

    @staticmethod
    def _same_projection(resource: dict[str, Any], body: dict[str, Any]) -> bool:
        """Recognize a previous successful PATCH whose HTTP response was lost."""
        for field in ("summary", "description", "visibility", "reminders"):
            if resource.get(field) != body.get(field):
                return False
        for field in ("start", "end"):
            try:
                actual = datetime.fromisoformat(resource[field]["dateTime"].replace("Z", "+00:00"))
                wanted = datetime.fromisoformat(body[field]["dateTime"].replace("Z", "+00:00"))
            except (KeyError, TypeError, ValueError):
                return False
            if actual != wanted or resource[field].get("timeZone") != body[field]["timeZone"]:
                return False
        return True

    async def sync_item(self, item: dict[str, Any]) -> dict[str, Any]:
        event_id = self.event_id(item)
        status = item.get("status", "active")
        if status not in ("active", "cancelled", "completed", "needs_clarification"):
            raise GoogleCalendarError("Unsupported item status for Calendar sync.")
        is_delete = status in ("cancelled", "completed", "needs_clarification")
        body = None if is_delete else self._event_body(item)
        collection = f"{CALENDAR_API}/calendars/{quote(self.calendar_id, safe='')}/events"
        event_url = f"{collection}/{event_id}"
        async with self._lock, httpx.AsyncClient(
            transport=self.transport, timeout=20.0, follow_redirects=False
        ) as client:
            credentials = self._read_token()
            if not self._token_valid(credentials):
                credentials = await self._refresh(client, credentials)

            # An insert with a client-generated ID is safe after a lost response:
            # a 409 leads to a read/conditional patch, never to a second event.
            if not is_delete and not item.get("google_event_id"):
                response = await self._request(
                    client, credentials, "POST", collection,
                    json={"id": event_id, **body}, params={"sendUpdates": "none"},
                )
                if response.status_code in (200, 201):
                    return self._result(self._json(response), event_id)
                if response.status_code != 409:
                    self._check(response, "insert", (200, 201))

            response = await self._request(client, credentials, "GET", event_url)
            if is_delete and response.status_code in (404, 410):
                return {"event_id": event_id, "event_url": None, "etag": None}
            self._check(response, "read", (200,))
            resource = self._json(response)
            if resource.get("id") != event_id:
                raise GoogleCalendarConflict("Google returned a different event ID.")
            if resource.get("status") == "cancelled":
                if is_delete:
                    return {"event_id": event_id, "event_url": None, "etag": resource.get("etag")}
                raise GoogleCalendarConflict(
                    "This Google event is a deletion tombstone. Explicitly restore using a new calendar_generation."
                )
            self._owned(resource, item, event_id)
            if not is_delete and self._same_projection(resource, body):
                return self._result(resource, event_id)
            expected_etag = item.get("google_etag") or item.get("etag")
            current_etag = resource.get("etag")
            if expected_etag and expected_etag != current_etag:
                raise GoogleCalendarConflict("The Google event was edited independently; local changes were not applied.")
            if not current_etag:
                raise GoogleCalendarError("Google omitted the event etag; refusing an unguarded modification.")
            response = await self._request(
                client, credentials, "DELETE" if is_delete else "PATCH", event_url,
                headers={"If-Match": current_etag},
                params={"sendUpdates": "none"},
                **({} if is_delete else {"json": body}),
            )
            self._check(response, "delete" if is_delete else "update", (200, 204, 404, 410) if is_delete else (200,))
            if is_delete:
                return {"event_id": event_id, "event_url": None, "etag": None}
            return self._result(self._json(response), event_id)
