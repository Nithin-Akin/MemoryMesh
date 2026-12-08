"""Log in to an existing tenant without exposing credentials in shell history."""

import getpass
import json
import os
import stat
import sys
from pathlib import Path

import httpx

API_ROOT = "http://127.0.0.1:8001"
SESSION_PATH = Path("/private/tmp/memorymesh-submission-session.json")


def main() -> int:
    previous_mode = None
    if SESSION_PATH.exists() or SESSION_PATH.is_symlink():
        previous = SESSION_PATH.lstat()
        if (
            not stat.S_ISREG(previous.st_mode)
            or previous.st_uid != os.getuid()
            or stat.S_IMODE(previous.st_mode) != 0o600
        ):
            print("Existing tenant session file is not a private regular file; refusing to use it.")
            return 1
        previous_mode = previous.st_mode

    tenant_slug = input("Tenant slug: ").strip()
    email = input("Owner email: ").strip()
    password = getpass.getpass("Owner password: ")
    client = httpx.Client(trust_env=False, timeout=15.0)
    try:
        response = client.post(
            f"{API_ROOT}/api/v1/auth/login",
            json={
                "email": email,
                "password": password,
                "tenant_slug": tenant_slug,
            },
        )
        if response.status_code != 200:
            print(f"Tenant authentication failed (HTTP {response.status_code}).")
            return 1
        token = response.json().get("access_token")
        if not isinstance(token, str) or not token:
            print("Tenant authentication response was incomplete.")
            return 1
    except httpx.HTTPError:
        print("Local authentication request failed; no credential details recorded.")
        return 1
    finally:
        password = ""
        client.close()

    SESSION_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_TRUNC if previous_mode is not None else os.O_EXCL
    fd = os.open(SESSION_PATH, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as session_file:
        json.dump({"access_token": token, "tenant_slug": tenant_slug}, session_file)
    print(f"Tenant login succeeded for '{tenant_slug}'.")
    print("Short-lived session stored outside the repository with mode 0600.")
    print("Do not display or share the session token.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
