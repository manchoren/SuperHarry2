import html
import re
from urllib.parse import urlsplit


_SAFE_LINK_SCHEMES = {"http", "https", "mailto"}


def _decode_html_entities(value):
    cleaned = value
    for _ in range(3):
        decoded = html.unescape(cleaned)
        if decoded == cleaned:
            break
        cleaned = decoded
    return cleaned


def _safe_link(url):
    cleaned = _decode_html_entities(url.strip())
    if not cleaned or any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in cleaned):
        return None
    if cleaned.startswith("//") or "\\" in cleaned:
        return None
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return None
    if parts.scheme:
        if parts.scheme.lower() not in _SAFE_LINK_SCHEMES:
            return None
    return cleaned


def render_inline(source):
    escaped = html.escape(source, quote=False)
    code = []

    def save_code(match):
        value = html.escape(match.group(1), quote=False)
        code.append(f"<code>{value}</code>")
        return f"\x00CODE{len(code) - 1}\x00"

    escaped = re.sub(r"`([^`]+)`", save_code, escaped)
    escaped = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", lambda m: _link_inline(m.group(1), m.group(2)), escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"~~([^~]+)~~", r"<del>\1</del>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"<em>\1</em>", escaped)
    for index, value in enumerate(code):
        escaped = escaped.replace(f"\x00CODE{index}\x00", value)
    return escaped


def _link_inline(label, url):
    safe_url = _safe_link(url)
    if safe_url is None:
        return html.escape(label)
    return f'<a href="{html.escape(safe_url, quote=True)}" rel="noopener noreferrer">{render_inline(label)}</a>'


def render_assistant_markdown(source):
    if not isinstance(source, str):
        return ""
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    output = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("```"):
            language = line[3:].strip()
            index += 1
            code_lines = []
            while index < len(lines) and not lines[index].startswith("```"):
                code_lines.append(lines[index])
                index += 1
            if index < len(lines):
                index += 1
            classes = f' class="language-{html.escape(language, quote=True)}"' if language else ""
            output.append(f"<pre><code{classes}>{html.escape(chr(10).join(code_lines), quote=False)}</code></pre>")
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading:
            level = len(heading.group(1))
            output.append(f"<h{level}>{render_inline(heading.group(2))}</h{level}>")
            index += 1
            continue
        if re.match(r"^ {0,3}((\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$", line):
            output.append("<hr>")
            index += 1
            continue
        if line.startswith(">"):
            quote_lines = []
            while index < len(lines) and lines[index].startswith(">"):
                quote_lines.append(lines[index].lstrip(">").lstrip())
                index += 1
            output.append(f"<blockquote>{render_assistant_markdown(chr(10).join(quote_lines))}</blockquote>")
            continue
        list_match = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.+)$", line)
        if list_match:
            ordered = bool(re.match(r"\d+[.)]", list_match.group(2)))
            tag = "ol" if ordered else "ul"
            items = []
            while index < len(lines):
                item = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.+)$", lines[index])
                if not item:
                    break
                text = item.group(3)
                task = re.match(r"^\[([ xX])\]\s*(.*)$", text)
                if task:
                    checked = " checked" if task.group(1).lower() == "x" else ""
                    items.append(f'<li class="task-list-item"><input type="checkbox" disabled{checked}> {render_inline(task.group(2))}</li>')
                else:
                    items.append(f"<li>{render_inline(text)}</li>")
                index += 1
            output.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue
        if "|" in line and index + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$", lines[index + 1]):
            headers = [cell.strip() for cell in line.strip().strip("|").split("|")]
            index += 2
            rows = []
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                rows.append(cells)
                index += 1
            output.append('<div class="markdown-table-scroll"><table><thead><tr>' +
                          "".join(f"<th>{render_inline(cell)}</th>" for cell in headers) +
                          "</tr></thead><tbody>" +
                          "".join("<tr>" + "".join(f"<td>{render_inline(cell)}</td>" for cell in row) + "</tr>" for row in rows) +
                          "</tbody></table></div>")
            continue
        if not line.strip():
            index += 1
            continue
        paragraph = [line]
        index += 1
        while index < len(lines) and lines[index].strip() and not re.match(r"^(#{1,6})\s|^```|^>|^(\s*)([-*+]|\d+[.)])\s", lines[index]):
            if "|" in lines[index] and re.match(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$", lines[index]):
                break
            paragraph.append(lines[index])
            index += 1
        output.append("<p>" + render_inline(" ".join(paragraph)) + "</p>")
    return "".join(output)
