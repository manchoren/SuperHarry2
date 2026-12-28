def reply_segments(content, activity):
    """Yield text and intervening activity in order, including legacy text markers."""
    cursor = 0
    rows = []
    has_text = any(item.get("kind") == "text" for item in activity or [])
    positioned = []
    boundary = len(content)
    for row in reversed(activity or []):
        if row.get("kind") == "text":
            boundary = row.get("offset", 0)
        else:
            positioned.append((row, row.get("offset", boundary)))
    for row, offset in reversed(positioned):
        if "offset" not in row and not has_text:
            offset = cursor
        if isinstance(offset, int) and cursor < offset <= len(content):
            if rows:
                yield "", rows
                rows = []
            yield content[cursor:offset], []
            cursor = offset
        rows.append(row)
    if rows:
        yield "", rows
    if cursor < len(content):
        yield content[cursor:], []
