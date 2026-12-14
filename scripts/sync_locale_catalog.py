"""Check that the English message-ID catalogs stay synchronized."""

from __future__ import annotations

import argparse
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CATALOG_ROOT = ROOT / "locale"

SERVER_IDS = {
    "English",
    "Español (Latinoamérica)",
    "Interface language",
    "Interface language: %(interface_language_label)s",
    "Sign in",
    "Use your SuperHarry account to continue.",
    "Please enter a correct username and password.",
    "Unsupported interface language.",
}

JAVASCRIPT_IDS = {
    "Interface language",
    "English",
    "Español (Latinoamérica)",
}


def message_ids(path: Path) -> set[str]:
    result = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("msgid "):
            value = line[len("msgid ") :].strip()
            if value.startswith('"') and value.endswith('"'):
                result.add(value[1:-1])
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    arguments = parser.parse_args()

    errors = []
    for locale in ("es", "es-419"):
        server = CATALOG_ROOT / locale / "LC_MESSAGES" / "django.po"
        javascript = CATALOG_ROOT / locale / "LC_MESSAGES" / "djangojs.po"
        server_ids = message_ids(server)
        javascript_ids = message_ids(javascript)
        missing_server = SERVER_IDS - server_ids
        missing_javascript = JAVASCRIPT_IDS - javascript_ids
        if missing_server:
            errors.append(f"{server}: missing {sorted(missing_server)}")
        if missing_javascript:
            errors.append(f"{javascript}: missing {sorted(missing_javascript)}")
        for compiled in (
            CATALOG_ROOT / locale / "LC_MESSAGES" / "django.mo",
            CATALOG_ROOT / locale / "LC_MESSAGES" / "djangojs.mo",
        ):
            if not compiled.exists():
                errors.append(f"{compiled}: missing compiled catalog")

    if errors:
        print("\n".join(errors))
        return 1
    print("Locale catalogs synchronized")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
