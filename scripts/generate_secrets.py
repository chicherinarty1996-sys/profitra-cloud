"""Generate local secrets for .env. Prints values; stores nothing."""

from __future__ import annotations

import secrets


def main() -> None:
    print("Copy these into your local, git-ignored .env (never into source code):")
    print()
    print(f"PROFITRA_API_TOKEN={secrets.token_urlsafe(32)}")
    print(f"PROFITRA_JWT_SECRET={secrets.token_urlsafe(32)}")
    print()
    print("Reminder: revoke and rotate any token that was ever shared or committed.")


if __name__ == "__main__":
    main()
