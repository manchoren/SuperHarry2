import re
import tomllib
from pathlib import Path
import yaml


SKILLS_DIRECTORY = Path(__file__).with_name("skills")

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
                declaration = dict(item)
                declaration.pop("name", None)
                declaration.pop("operation", None)
            else:
                raise ValueError("Operation declarations must be names or objects.")
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
                raise ValueError("Operation names must be safe.")
            if name in declarations:
                raise ValueError("Operation declarations must be unique.")
            declarations[name] = declaration
        return declarations
    if isinstance(raw, dict):
        for name, declaration in raw.items():
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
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


def load_skill_operation_guidance(name, operation):
    if name in HIDDEN_DOCUMENT_ALIASES:
        name, fixed_operation = DOCUMENT_FAMILY_ALIASES[name]
        if operation not in ("", fixed_operation):
            raise ValueError("The skill alias conflicts with the requested operation.")
        operation = fixed_operation
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
        raise ValueError("Invalid skill name.")
    if not isinstance(operation, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", operation):
        raise ValueError("Specify one declared operation.")
    path = repository_path(SKILLS_DIRECTORY, name)
    from .models import VmSkill
    if path.is_file() and VmSkill.objects.filter(name=name).exists():
        raise ValueError("The skill name conflicts with a local skill.")
    if not path.is_file():
        from .skill_lifecycle import preparation_status
        from django.db.models import Q

        skill = VmSkill.objects.filter(
            Q(owner__profile__isnull=True) | Q(owner__profile__deletion_pending=False),
            name=name,
        ).first()
        if skill is None or preparation_status(skill) != "Prepared":
            raise ValueError("Guidance is unavailable for this skill.")
        declaration = normalize_operation_declarations(skill.operations).get(operation)
        if declaration is None:
            raise ValueError("The requested operation is not declared.")
        reference = declaration.get("guidance") or skill.references.get(operation)
        if (not isinstance(reference, str) or not reference or "\\" in reference
                or ":" in reference or "\x00" in reference or reference.startswith("/")
                or any(part in ("", ".", "..") for part in reference.split("/"))):
            raise ValueError("The declared guidance reference is unsafe.")
        content = skill.files.get(reference)
        if not isinstance(content, str):
            raise ValueError("The declared guidance reference is unavailable.")
        return {"status": "guidance", "skill": name, "operation": operation,
                "instructions": skill.instructions[:4000], "guidance": content[:16384]}
    if path.name != "SKILL.md" or not path.is_file():
        raise ValueError("Guidance is unavailable for this skill.")
    try:
        definition = parse_definition(path)
    except (OSError, UnicodeError, ValueError, KeyError):
        raise ValueError("Skill guidance declarations are invalid.") from None
    declaration = definition["operations"].get(operation)
    if declaration is None:
        raise ValueError("The requested operation is not declared.")
    reference = declaration.get("guidance") or definition["references"].get(operation)
    if not isinstance(reference, str) or not reference:
        raise ValueError("The operation has no declared guidance reference.")
    if "\\" in reference or ":" in reference or "\x00" in reference:
        raise ValueError("The declared guidance reference is unsafe.")
    reference_path = (path.parent / reference).resolve()
    skill_root = path.parent.resolve()
    if reference_path.parent != skill_root and skill_root not in reference_path.parents:
        raise ValueError("The declared guidance reference is outside the skill.")
    if not reference_path.is_file():
        raise ValueError("The declared guidance reference is unavailable.")
    try:
        text = reference_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ValueError("The declared guidance reference is unavailable.") from None
    if len(text) > 16 * 1024:
        text = text[:16 * 1024] + "\n[truncated]"
    shared = definition["instructions"]
    if len(shared) > 4000:
        shared = shared[:4000] + "\n[truncated]"
    return {
        "status": "guidance",
        "skill": name,
        "operation": operation,
        "instructions": shared,
        "guidance": text,
    }


def text_skill(prompt):
    parts = prompt.split(maxsplit=1)
    if not parts or not re.fullmatch(r"/[a-z][a-z0-9-]{0,47}", parts[0]):
        return None
    name = parts[0][1:]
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
    if len(parts) < 2:
        raise ValueError(f"Enter text after /{name}.")
    return definition["instructions"], parts[1]
