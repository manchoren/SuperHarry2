"""Generate the Django UI catalog from the canonical development catalog."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "ui-components" / "index.html"
TARGET = ROOT / "superharry" / "templates" / "ui_component_catalog.html"


def render_template() -> str:
    source = SOURCE.read_text(encoding="utf-8")
    return (
        "{% load static %}\n"
        + source.replace(
            'href="../../superharry/static/superharry/components.css"',
            'href="{% static \'superharry/components.css\' %}"',
        ).replace(
            'href="../../superharry/static/superharry/file-history.css"',
            'href="{% static \'superharry/file-history.css\' %}"',
        ).replace(
            'href="../../superharry/static/superharry/vendor/fontawesome-icons.svg#puzzle-piece"',
            'href="{% static \'superharry/vendor/fontawesome-icons.svg\' %}#puzzle-piece"',
        ).replace(
            'href="../../superharry/static/superharry/vendor/fontawesome-icons.svg#brain"',
            'href="{% static \'superharry/vendor/fontawesome-icons.svg\' %}#brain"',
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail when the generated application catalog is out of date.",
    )
    arguments = parser.parse_args()
    rendered = render_template()

    if arguments.check:
        if not TARGET.exists() or TARGET.read_text(encoding="utf-8") != rendered:
            print(
                f"{TARGET.relative_to(ROOT)} is out of date; run "
                "python scripts/sync_ui_catalog.py",
                file=sys.stderr,
            )
            return 1
        return 0

    TARGET.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
