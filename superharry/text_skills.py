import re
import tomllib
from pathlib import Path
import yaml


SKILLS_DIRECTORY = Path(__file__).with_name("skills")

LOWER_ASCII = "abcdefghijklmnopqrstuvwxyz"
UPPER_ASCII = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
DIGITS = "0123456789"


def _safe_skill_name(name):
    return (
        isinstance(name, str)
        and 1 <= len(name) <= 48
        and all(character in LOWER_ASCII + UPPER_ASCII + DIGITS + "_-" for character in name)
    )


def _safe_operation_name(name):
    return (
        isinstance(name, str)
        and 1 <= len(name) <= 64
        and name[0] in LOWER_ASCII
        and all(character in LOWER_ASCII + DIGITS + "_-" for character in name)
    )

HIDDEN_DOCUMENT_ALIASES = frozenset({
    "read-pdf",
    "create-pdf",
    "read-docx",
    "create-docx",
    "read-xlsx",
    "create-xlsx",
})

DOCUMENT_FAMILY_ALIASES = {
    "read-pdf": ("pdf", "read"),
    "create-pdf": ("pdf", "create"),
    "read-docx": ("docx", "read"),
    "create-docx": ("docx", "create"),
    "read-xlsx": ("xlsx", "read"),
    "create-xlsx": ("xlsx", "create"),
}


def normalize_operation_declarations(raw):
    if raw is None:
        return {}
    declarations = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                name = item
                declaration = {}
            elif isinstance(item, dict):
                name = item.get("name") or item.get("operation")
                if (
                    isinstance(item.get("name"), str)
                    and isinstance(item.get("operation"), str)
                    and item["name"] != item["operation"]
                ):
                    raise ValueError("Operation declarations have conflicting names.")
                declaration = dict(item)
                declaration.pop("name", None)
                declaration.pop("operation", None)
            else:
                raise ValueError("Operation declarations must be names or objects.")
            if not _safe_operation_name(name):
                raise ValueError("Operation names must be safe.")
            if name in declarations:
                raise ValueError("Operation declarations must be unique.")
            declarations[name] = declaration
        return declarations
    if isinstance(raw, dict):
        for name, declaration in raw.items():
            if not _safe_operation_name(name):
                raise ValueError("Operation names must be safe.")
            if not isinstance(declaration, dict):
                raise ValueError("Operation declarations must be objects.")
            if name in declarations:
                raise ValueError("Operation declarations must be unique.")
            declarations[name] = declaration
        return declarations
    raise ValueError("Operation declarations must be a list or object.")


def repository_path(root, name):
    modern = root / name / "SKILL.md"
    legacy = root / f"{name}.md"
    return modern if modern.is_file() else legacy


def repository_definitions(root):
    names = {path.stem for path in root.glob("*.md")}
    names.update(path.parent.name for path in root.glob("*/SKILL.md"))
    return {name: repository_path(root, name) for name in sorted(names)}


def parse_definition(path):
    definition = path.read_text(encoding="utf-8")
    if len(definition) > 256 * 1024:
        raise ValueError("Skill definition is too large.")
    if path.name == "SKILL.md":
        prefix, metadata, instructions = definition.split("---", 2)
        try:
            manifest = yaml.safe_load(metadata)
        except yaml.YAMLError:
            raise ValueError("Invalid skill metadata.") from None
        if not isinstance(manifest, dict) or manifest.get("name") != path.parent.name:
            raise ValueError("Invalid skill metadata.")
        purpose = manifest.get("description")
        allowed = manifest.get("allowed-tools", [])
        operations = normalize_operation_declarations(manifest.get("operations"))
        references = manifest.get("references", {})
        handlers = manifest.get("handlers", {})
    else:
        prefix, metadata, instructions = definition.split("+++", 2)
        manifest = tomllib.loads(metadata)
        purpose = manifest.get("purpose")
        allowed = manifest.get("allowed_tools")
        operations = normalize_operation_declarations(manifest.get("operations"))
        references = manifest.get("references", {})
        handlers = manifest.get("handlers", {})
    if prefix.strip() or not isinstance(purpose, str) or not purpose.strip() or not instructions.strip():
        raise ValueError("Invalid skill definition.")
    if not isinstance(allowed, list) or any(not isinstance(tool, str) for tool in allowed):
        raise ValueError("Invalid skill tool declarations.")
    if not isinstance(references, dict) or any(
        not isinstance(name, str) or not isinstance(reference, str)
        for name, reference in references.items()
    ):
        raise ValueError("Invalid skill guidance references.")
    if not isinstance(handlers, dict) or any(
        not isinstance(name, str) or not isinstance(handler, str)
        for name, handler in handlers.items()
    ):
        raise ValueError("Invalid skill handlers.")
    for name, declaration in operations.items():
        handler = declaration.get("handler")
        if handler is not None and not isinstance(handler, str):
            raise ValueError("Invalid operation handler.")
        if not isinstance(declaration.get("payload", {}), dict):
            raise ValueError("Invalid operation payload declaration.")
        if not isinstance(declaration.get("file_selection", {}), dict):
            raise ValueError("Invalid operation file selection.")
        guidance = declaration.get("guidance")
        if guidance is not None and not isinstance(guidance, str):
            raise ValueError("Invalid operation guidance reference.")
    return {
        "triggers": manifest.get("triggers", {}),
        "purpose": purpose,
        "allowed_tools": allowed,
        "instructions": instructions.strip(),
        "operations": operations,
        "references": references,
        "handlers": handlers,
    }


def executable_handler_names(files):
    if not isinstance(files, dict):
        return set()
    return {
        name
        for name in files
        if isinstance(name, str)
        and name.lower().endswith(".py")
    }


def _safe_guidance_reference(reference):
    if not isinstance(reference, str) or not reference or len(reference) > 1024:
        raise ValueError("The operation has no valid declared guidance reference.")
    if "\\" in reference or ":" in reference or "\x00" in reference or reference.startswith("/"):
        raise ValueError("The declared guidance reference is unsafe.")
    parts = reference.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("The declared guidance reference is unsafe.")
    if any(
        "license" in part.casefold()
        or "licence" in part.casefold()
        or "upstream" in part.casefold()
        or "notice" in part.casefold()
        or "copyright" in part.casefold()
        for part in parts
    ):
        raise ValueError("Excluded guidance resource.")
    return parts


def _has_excluded_resource(text):
    lowered = text.casefold()
    return (
        any(marker in lowered for marker in (
            "upstream-skill.md",
            "upstream original",
            "license.txt",
            "license.md",
            "mit license",
            "apache license",
            "gnu general public license",
            "licensed under",
            "complete terms in license",
            "copyright",
            "license:",
            "licence:",
            "bsd license",
            "mozilla public license",
            "creative commons",
            "license",
            "licence",
            "gpl",
            "unrelated upstream",
        ))
    )


def _guidance_text(text):
    if not isinstance(text, str):
        raise ValueError("The declared guidance reference is unavailable.")
    if _has_excluded_resource(text):
        raise ValueError("The declared guidance reference contains an excluded resource.")
    if len(text) > 16 * 1024:
        marker = "\n[truncated]"
        text = text[:16 * 1024 - len(marker)] + marker
    return text


def _shared_instructions(text):
    if not isinstance(text, str):
        raise ValueError("Skill guidance declarations are invalid.")
    if _has_excluded_resource(text):
        raise ValueError("Skill shared instructions contain an excluded resource.")
    if len(text) > 4000:
        marker = "\n[truncated]"
        text = text[:4000 - len(marker)] + marker
    return text


def _validate_operation_declaration(operation, declaration, handlers):
    if not isinstance(declaration, dict):
        raise ValueError("The requested operation declaration is invalid.")
    if "description" in declaration and (
        not isinstance(declaration["description"], str)
        or not declaration["description"].strip()
    ):
        raise ValueError("The requested operation description is invalid.")
    handler = declaration.get("handler")
    if handler is not None and (
        not isinstance(handler, str)
        or (handler != operation and handler not in handlers)
    ):
        raise ValueError("The requested operation handler is ineligible.")
    payload = declaration.get("payload", {})
    if not isinstance(payload, dict):
        raise ValueError("The requested operation payload declaration is invalid.")
    allowed = payload.get("allowed")
    required = payload.get("required")
    if allowed is not None and (
        not isinstance(allowed, list)
        or not all(isinstance(field, str) for field in allowed)
    ):
        raise ValueError("The requested operation payload declaration is invalid.")
    if required is not None and (
        not isinstance(required, list)
        or not all(isinstance(field, str) for field in required)
    ):
        raise ValueError("The requested operation payload declaration is invalid.")
    if allowed is not None and required is not None:
        outside_allowed = set(required) - set(allowed)
        if outside_allowed:
            raise ValueError("The requested operation payload declaration is invalid.")
    integer_limits = {
        "text_max_length": 20000,
        "title_max_length": 200,
        "sheets_max_count": 5,
        "rows_max_count": 1000,
        "values_max_count": 30,
        "sheet_max_count": 5,
        "row_max_count": 1000,
        "column_max_count": 30,
    }
    for key, maximum in integer_limits.items():
        if key in payload and (
            type(payload[key]) is not int
            or payload[key] < 0
            or payload[key] > maximum
        ):
            raise ValueError("The requested operation payload declaration is invalid.")
    if "text_encoding" in payload and not isinstance(payload["text_encoding"], str):
        raise ValueError("The requested operation payload declaration is invalid.")
    if "filename_suffix" in payload and (
        not isinstance(payload["filename_suffix"], str)
        or not payload["filename_suffix"].startswith(".")
        or "/" in payload["filename_suffix"]
        or "\\" in payload["filename_suffix"]
    ):
        raise ValueError("The requested operation payload declaration is invalid.")
    file_selection = declaration.get("file_selection", {})
    if not isinstance(file_selection, dict):
        raise ValueError("The requested operation file selection declaration is invalid.")
    count = file_selection.get("count")
    if count is not None and (
        type(count) is not int or count < 0 or count > 5
    ):
        raise ValueError("The requested operation file selection declaration is invalid.")
    formats = file_selection.get("formats")
    if formats is not None and (
        not isinstance(formats, list)
        or not formats
        or not all(isinstance(value, str) and value for value in formats)
    ):
        raise ValueError("The requested operation file selection declaration is invalid.")
    guidance = declaration.get("guidance")
    if guidance is not None:
        _safe_guidance_reference(guidance)


def load_skill_operation_guidance(name, operation, owner=None):
    if not _safe_skill_name(name):
        raise ValueError("Invalid skill name.")
    if name in HIDDEN_DOCUMENT_ALIASES:
        name, fixed_operation = DOCUMENT_FAMILY_ALIASES[name]
        if operation not in ("", fixed_operation):
            raise ValueError("The skill alias conflicts with the requested operation.")
        operation = fixed_operation
    if not _safe_skill_name(name):
        raise ValueError("Invalid skill name.")
    if not _safe_operation_name(operation):
        raise ValueError("Specify one declared operation.")

    from django.db import DatabaseError
    from .models import VmSkill

    try:
        local_skill = VmSkill.objects.filter(name=name).first()
    except DatabaseError:
        local_skill = None

    path = repository_path(SKILLS_DIRECTORY, name)
    if path.name == "SKILL.md" and path.is_file():
        if local_skill is not None:
            raise ValueError("The skill name is conflicting.")
        try:
            definition = parse_definition(path)
        except (OSError, UnicodeError, ValueError, KeyError):
            raise ValueError("Skill guidance declarations are invalid.") from None
        allowed = definition["allowed_tools"]
        runnable = (
            allowed == ["isolated-python"] and (path.parent / "main.py").is_file()
            or name == "playwright" and allowed == ["isolated-browser"] and (path.parent / "main.mjs").is_file()
            or name == "convert" and allowed == ["isolated-office-converter"] and (path.parent / "main.py").is_file()
        )
        if not runnable:
            raise ValueError("The skill has no eligible operation runtime.")
        if name == "playwright" and operation == "default" and not definition["operations"]:
            return {
                "status": "guidance", "skill": name, "operation": operation,
                "instructions": _shared_instructions(
                    definition["instructions"].partition("\n\nThis skill is adapted")[0]
                ),
                "guidance": "",
            }
        declaration = definition["operations"].get(operation)
        if declaration is None:
            raise ValueError("The requested operation is not declared.")
        _validate_operation_declaration(
            operation,
            declaration,
            set(definition["handlers"]) | {operation},
        )
        reference = declaration.get("guidance") or definition["references"].get(operation)
        guidance = ""
        if isinstance(reference, str) and reference:
            _safe_guidance_reference(reference)
            reference_path = (path.parent / reference).resolve()
            skill_root = path.parent.resolve()
            if not (reference_path == skill_root or skill_root in reference_path.parents):
                raise ValueError("The declared guidance reference is outside the skill.")
            if not reference_path.is_file():
                raise ValueError("The declared guidance reference is unavailable.")
            try:
                text = reference_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                raise ValueError("The declared guidance reference is unavailable.") from None
            guidance = _guidance_text(text)
        return {
            "status": "guidance",
            "skill": name,
            "operation": operation,
            "instructions": _shared_instructions(definition["instructions"]),
            "guidance": guidance,
        }

    if local_skill is not None:
        from .skill_lifecycle import definition_fingerprint, preparation_status
        if not local_skill.owner.is_active:
            raise ValueError("The skill owner is inactive.")
        profile = getattr(local_skill.owner, "profile", None)
        if profile is not None and profile.deletion_pending:
            raise ValueError("The skill is not eligible because its owner is being removed.")

        try:
            declarations = normalize_operation_declarations(local_skill.operations)
        except ValueError:
            raise ValueError("Skill guidance declarations are invalid.") from None
        declaration = declarations.get(operation)
        if declaration is None:
            raise ValueError("The requested operation is not declared.")
        preparation = getattr(local_skill, "preparation", None)
        if preparation is None:
            raise ValueError("The skill is not prepared.")
        if preparation.fingerprint != definition_fingerprint(local_skill):
            raise ValueError("The skill preparation is stale.")
        if preparation_status(local_skill) != "Prepared":
            raise ValueError("The skill is not eligible to run.")
        files = local_skill.files if isinstance(local_skill.files, dict) else {}
        handlers = executable_handler_names(files) | {operation}
        _validate_operation_declaration(operation, declaration, handlers)
        reference = declaration.get("guidance") or (
            local_skill.references.get(operation)
            if isinstance(local_skill.references, dict)
            else None
        )
        guidance = ""
        if isinstance(reference, str) and reference:
            _safe_guidance_reference(reference)
            if reference not in files or not isinstance(files[reference], str):
                raise ValueError("The declared guidance reference is unavailable.")
            guidance = _guidance_text(files[reference])
        return {
            "status": "guidance",
            "skill": name,
            "operation": operation,
            "instructions": _shared_instructions(local_skill.instructions),
            "guidance": guidance,
        }

    raise ValueError("Guidance is unavailable for this skill.")


def clock_reading():
    from zoneinfo import ZoneInfo

    from django.conf import settings
    from django.utils import timezone

    zone = ZoneInfo(settings.TIME_ZONE)
    now = timezone.now().astimezone(zone).isoformat(timespec="seconds")
    return f"{now} ({zone.key})"


def text_skill(prompt):
    parts = prompt.split(maxsplit=1)
    if not parts or not parts[0].startswith("/"):
        return None
    name = parts[0][1:]
    if not (1 <= len(name) <= 48 and name[0] in LOWER_ASCII and all(character in LOWER_ASCII + DIGITS + "-" for character in name)):
        return None
    from .models import VmSkill
    if VmSkill.objects.filter(name=name).exists():
        raise ValueError("This skill name conflicts with a VM skill.")
    try:
        definition = parse_definition(repository_path(SKILLS_DIRECTORY, name))
    except FileNotFoundError:
        raise ValueError("Unknown text skill.") from None
    except (OSError, UnicodeError):
        raise ValueError("The text skill is unavailable.") from None
    if definition["allowed_tools"] != []:
        return None
    if name == "clock":
        question = parts[1] if len(parts) > 1 else "What time is it?"
        return f"{definition['instructions']}\n{clock_reading()}", question
    if len(parts) < 2:
        raise ValueError(f"Enter text after /{name}.")
    return definition["instructions"], parts[1]
