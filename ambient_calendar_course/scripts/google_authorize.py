#!/usr/bin/env python3
"""Authorize on the user's computer and create/reuse one dedicated calendar.

Optional setup dependency: python -m pip install google-auth-oauthlib httpx
No credentials or authorization URLs are printed. Do not run this script inside
a shared remote terminal: its loopback OAuth callback belongs on your computer.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ambient_calendar.google_calendar import (  # noqa: E402
    APP_SCOPE, CALENDAR_API, GoogleCalendarError, TOKEN_URL,
    validate_calendar_id, write_private_json,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Google Calendar authorization for Meridian")
    parser.add_argument("--client-secrets", required=True, type=Path, help="Desktop OAuth client JSON downloaded from Google Cloud")
    parser.add_argument("--token-file", type=Path, default=Path("data/google_token.json"))
    parser.add_argument("--calendar-name", default="Meridian")
    parser.add_argument("--timezone", default="Asia/Shanghai")
    parser.add_argument("--calendar-id", help="Reuse an already-created secondary calendar; no new calendar is created")
    parser.add_argument("--reauthorize", action="store_true", help="Repeat consent without discarding the previously-created calendar ID")
    args = parser.parse_args()
    try:
        ZoneInfo(args.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        parser.error("--timezone must be an IANA timezone such as Asia/Shanghai")
    if not args.calendar_name.strip():
        parser.error("--calendar-name cannot be empty")
    try:
        import httpx
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print("Install the optional authorization dependency: python -m pip install google-auth-oauthlib httpx", file=sys.stderr)
        return 2

    token_path = args.token_file.expanduser().resolve()
    previous: dict = {}
    if token_path.exists():
        try:
            previous = json.loads(token_path.read_text(encoding="utf-8"))
            if not isinstance(previous, dict):
                raise ValueError
        except (OSError, ValueError):
            print("The existing token file cannot be read. Preserve it and choose a new --token-file, or repair it locally.", file=sys.stderr)
            return 2
    credentials = None
    if previous and not args.reauthorize:
        try:
            credentials = Credentials.from_authorized_user_info(previous, scopes=[APP_SCOPE])
            if not credentials.valid and credentials.refresh_token:
                credentials.refresh(Request())
        except Exception:
            print("Existing authorization could not refresh. Repeat with --reauthorize; no token details were printed.", file=sys.stderr)
            return 2
    if credentials is None or not credentials.valid:
        try:
            client_data = json.loads(args.client_secrets.expanduser().read_text(encoding="utf-8"))
            installed = client_data.get("installed", {})
            if not installed or installed.get("token_uri") != TOKEN_URL:
                print("Use a Google Desktop app OAuth client JSON, not a web/server client.", file=sys.stderr)
                return 2
            flow = InstalledAppFlow.from_client_config(client_data, [APP_SCOPE])
            credentials = flow.run_local_server(
                host="127.0.0.1", port=0, open_browser=True,
                authorization_prompt_message="Opening your browser for Google Calendar consent.",
                success_message="Authorization finished. You can close this browser tab.",
                access_type="offline", prompt="consent",
            )
        except Exception:
            print("Google authorization did not finish. Check your Desktop OAuth client, test-user access, and local browser.", file=sys.stderr)
            return 2
    if not credentials.refresh_token:
        print("Google did not issue a refresh token. Repeat with --reauthorize and grant offline access.", file=sys.stderr)
        return 2
    saved = json.loads(credentials.to_json())
    for key in ("ambient_calendar_id", "ambient_calendar_creation_pending"):
        if key in previous:
            saved[key] = previous[key]
    try:
        write_private_json(token_path, saved)
    except OSError:
        print("Could not save credentials locally. No calendar was created.", file=sys.stderr)
        return 2

    calendar_id = args.calendar_id or saved.get("ambient_calendar_id")
    if not calendar_id and saved.get("ambient_calendar_creation_pending"):
        print(
            "An earlier calendar-creation request had an uncertain result. Check Google Calendar settings; "
            "if it exists, rerun with --calendar-id using that calendar's ID. "
            "Do not retry creation blindly. If no calendar exists, remove only "
            "ambient_calendar_creation_pending from the token JSON locally and rerun.",
            file=sys.stderr,
        )
        return 2
    try:
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            headers = {"Authorization": f"Bearer {credentials.token}"}
            if calendar_id:
                from urllib.parse import quote
                calendar_id = validate_calendar_id(calendar_id)
                response = client.get(f"{CALENDAR_API}/calendars/{quote(calendar_id, safe='')}", headers=headers)
                if response.status_code != 200:
                    print(f"Existing calendar could not be verified (HTTP {response.status_code}). Check Calendar API and access; no calendar was created.", file=sys.stderr)
                    return 2
            else:
                saved["ambient_calendar_creation_pending"] = True
                write_private_json(token_path, saved)
                response = client.post(
                    f"{CALENDAR_API}/calendars", headers=headers,
                    json={"summary": args.calendar_name.strip(), "timeZone": args.timezone,
                          "description": "Meridian 的专用日历。"},
                )
                if response.status_code not in (200, 201):
                    if 400 <= response.status_code < 500:
                        saved.pop("ambient_calendar_creation_pending", None)
                        write_private_json(token_path, saved)
                    print(f"Calendar creation was not confirmed (HTTP {response.status_code}). Verify Calendar API enablement and OAuth permission.", file=sys.stderr)
                    return 2
                calendar_id = validate_calendar_id(response.json().get("id", ""))
        saved["ambient_calendar_id"] = calendar_id
        saved.pop("ambient_calendar_creation_pending", None)
        write_private_json(token_path, saved)
    except GoogleCalendarError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (httpx.RequestError, ValueError, OSError):
        print("The calendar operation or local save could not be confirmed. Check Google Calendar before rerunning; credentials were not printed.", file=sys.stderr)
        return 2
    print(json.dumps({
        "token_file": str(token_path),
        "calendar_id": calendar_id,
        "timezone": args.timezone,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
