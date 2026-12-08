"""Authenticate locally without putting owner credentials in shell history."""

import getpass
import json
import os
import stat
import sys
from pathlib import Path

import httpx
from app.core.config import settings

SESSION_PATH = Path("/private/tmp/memorymesh-owner-session.json")
API_ROOT = "http://127.0.0.1:8001"


def main() -> int:
    previous_mode = None
    if SESSION_PATH.exists() or SESSION_PATH.is_symlink():
        previous = SESSION_PATH.lstat()
        if (
            not stat.S_ISREG(previous.st_mode)
            or previous.st_uid != os.getuid()
            or stat.S_IMODE(previous.st_mode) != 0o600
        ):
            print("Existing local session file is not a private regular file; refusing to use it.")
            return 1
        previous_mode = previous.st_mode

    email = input("Owner email: ").strip()
    password = getpass.getpass("Owner password: ")
    client = httpx.Client(trust_env=False, timeout=15.0)
    try:
        owner_login = client.post(
            f"{API_ROOT}/api/v1/auth/login",
            json={
                "email": email,
                "password": password,
                "tenant_slug": settings.demo_tenant_slug,
            },
        )
        if owner_login.status_code != 200:
            print(f"Owner authentication failed (HTTP {owner_login.status_code}).")
            return 1
        owner_token = owner_login.json().get("access_token")
        if not isinstance(owner_token, str) or not owner_token:
            print("Owner authentication response was incomplete.")
            return 1

        tenant_response = client.post(
            f"{API_ROOT}/api/v1/tenants",
            headers={
                "Authorization": f"Bearer {owner_token}",
                "Idempotency-Key": "memorymesh-final-acceptance-tenant-v1",
            },
            json={"name": "MemoryMesh Final Acceptance Demo"},
        )
        if tenant_response.status_code not in {200, 201}:
            print(
                "Isolated tenant creation failed "
                f"(HTTP {tenant_response.status_code})."
            )
            return 1
        tenant = tenant_response.json()

        tenant_login = client.post(
            f"{API_ROOT}/api/v1/auth/login",
            json={
                "email": email,
                "password": password,
                "tenant_slug": tenant["slug"],
            },
        )
        if tenant_login.status_code != 200:
            print(
                "Isolated tenant authentication failed "
                f"(HTTP {tenant_login.status_code})."
            )
            return 1
        tenant_token = tenant_login.json().get("access_token")
        if not isinstance(tenant_token, str) or not tenant_token:
            print("Isolated tenant authentication response was incomplete.")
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
        json.dump(
            {
                "demo_access_token": owner_token,
                "acceptance_access_token": tenant_token,
                "acceptance_tenant_id": tenant["tenant_id"],
                "acceptance_tenant_slug": tenant["slug"],
            },
            session_file,
        )
    print("Owner authenticated and isolated demo tenant prepared through the API.")
    print(f"Acceptance tenant slug: {tenant['slug']}")
    print("A short-lived local session was saved with mode 0600.")
    print("Tell Codex ‘ready’ to continue; do not copy or display either token.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
