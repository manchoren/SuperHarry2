"""Check that the English message-ID catalogs stay synchronized."""

from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CATALOG_ROOT = ROOT / "locale"

SERVER_IDS = {
    "English",
    "Español (Latinoamérica)",
    "Interface language",
    "Settings",
    "Profile",
    "Agent",
    "Accounts",
    "Find accounts you can manage. Passwords are never shown after they are set.",
    "Manage your profile, password, and agent guidance.",
    "Save profile",
    "Main navigation",
    "Application navigation",
    "Interface language: %(interface_language_label)s",
    "Sign in",
    "Use your SuperHarry account to continue.",
    "Please enter a correct username and password.",
    "Unsupported interface language.",
    "New chat",
    "Files",
    "Message",
    "Ask SuperHarry",
    "Compact context",
    "Attach files",
    "Skills",
    "Insert skill mention",
    "Search skills",
    "Model",
    "Search models",
    "Profile image",
    "Update image",
    "Remove image",
    "Cancel selection",
    "Choose a PNG or JPEG image. Maximum file size: %(size)s.",
    "Password",
    "Show passwords",
    "Change password",
    "SOUL.md contains general agent guidance. Application permissions and safeguards are enforced separately.",
    "Current repository-managed SOUL.md (read only)",
    "Save workspace limits",
    "Name or model ID",
    "All",
    "Available",
    "Disabled",
    "Select visible models",
    "Enable selected",
    "Disable selected",
    "No models found.",
    "Clear search",
    "Save availability",
    "Enabled %(count)d model.",
    "Enabled %(count)d models.",
    "Disabled %(count)d model.",
    "Disabled %(count)d models.",
    "Removed %(count)d favorite.",
    "Removed %(count)d favorites.",
    "Search by ID or label",
    "Cancelling…",
    "Cancel",
    "Send",
    "Conversation files",
    "Close",
    "Add files to Sources",
    "Add files",
    "Sources",
    "No sources yet.",
    "Results",
    "No results yet.",
    "Working",
    "No working files yet.",
    "Preview",
    "Download",
    "Partial result",
    "File preview",
    "Close preview",
    "Generated files with related names are grouped. Move a file to correct a group, or separate it into a new group.",
    "File",
    "Skill",
    "Updated",
    "Status",
    "Actions",
    "Date unavailable",
    "Complete",
    "Group for",
    "New separate group",
    "Move",
    "This group has no files.",
    "Review deletion of all versions in",
    "No generated files yet.",
    "What can we work on?",
    "Messages",
    "Scheduled tasks",
    "Conversation sidebar",
    "Toggle conversations",
    "Search conversations",
    "Search conversations (coming later)",
    "Hide conversations",
    "Delete conversation",
    "Delete conversation: %(title)s",
    "Active model",
    "Active model: %(model)s",
    "Available models",
    "Favorite model",
    "Add %(model)s to favorites",
    "Remove %(model)s from favorites",
    "Free",
    "Use saved memories in this conversation",
    "Incomplete reply",
    "Retry reply",
    "Context unknown",
    "Context capacity unknown",
    "Approximate context: %(used)s used, %(reserved)s reserved, %(capacity)s capacity",
    "Saved memories",
    "Only you can inspect and manage your saved memories.",
    "Add a memory",
    "Add memory",
    "Memory",
    "Actions",
    "View memory",
    "Memory details",
    "Saved memory",
    "Private to your account.",
    "Only your account can access this saved memory.",
    "Content",
    "Save memory",
    "Edit memory",
    "Delete memory?",
    "Delete memory",
    "This permanently removes the memory from your account.",
    "Cancel",
    "Schedules",
    "Review upcoming work and its latest result.",
    "Your scheduled tasks",
    "Task",
    "Scheduled task #%(schedule_id)s",
    "View details",
    "View details for scheduled task #%(schedule_id)s",
    "Task details",
    "Prompt",
    "Next execution",
    "None scheduled",
    "Repetition",
    "Once",
    "Latest result",
    "Latest execution",
    "Submitted or finished",
    "missed",
    "Needs user input",
    "Preferred model",
    "Conversation inputs",
    "Back",
    "Breadcrumb",
    "Execution details",
    "Pending user request",
    "Created by",
    "Details",
    "Created by scheduled task #%(schedule_id)s (run #%(run_id)s)",
}

JAVASCRIPT_IDS = {
    "Interface language",
    "English",
    "Español (Latinoamérica)",
    "Workspace limits could not be updated.",
    "Enabled 0 models.",
    "Disabled 0 models. Removed 0 favorites.",
    "The selected models could not be updated.",
    "Add %(model_id)s to favorites",
    "Remove %(model_id)s from favorites",
    "The model could not be updated.",
    "%(count)d selected",
    "0 selected",
    "1 selected",
    "Disable %(count)d selected model? Its saved favorites will be removed.",
    "Disable %(count)d selected models? Their saved favorites will be removed.",
    "Waiting for the model…",
    "Receiving reply…",
    "Assistant attempt cancelled.",
    "Reply complete.",
    "Files added.",
    "The upload could not be completed.",
    "Loading preview…",
    "Preview is not available for this file.",
    "Preview is unavailable for this file.",
    "Active model: %(route)s",
    "Approximate context: %(used)s used, %(reserved)s reserved, %(capacity)s capacity",
    "Context capacity unknown",
    "Context unknown",
    "Add %(model)s to favorites",
    "Remove %(model)s from favorites",
    "Delete conversation: %(title)s",
    "Delete conversation",
    "Permanently delete this conversation?",
    "Seen",
    "Seen just now",
    "Seen %(count)s y ago",
    "Seen %(count)s wk ago",
    "Seen %(count)s d ago",
    "Seen %(count)s h ago",
    "Seen %(count)s min ago",
}


def message_ids(path: Path) -> set[str]:
    result = set()
    lines = path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.startswith("msgid "):
            value = line[len("msgid ") :].strip()
            parts = [ast.literal_eval(value)] if value.startswith('"') else []
            continuation = index + 1
            while continuation < len(lines) and lines[continuation].startswith('"'):
                parts.append(ast.literal_eval(lines[continuation].strip()))
                continuation += 1
            if parts:
                message_id = "".join(parts)
                if message_id:
                    result.add(message_id)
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
