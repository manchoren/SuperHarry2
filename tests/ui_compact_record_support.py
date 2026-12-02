"""Reusable browser assertions for application compact-record tables."""


def assert_compact_record_table(page, table, *, narrow):
    classes = (table.get_attribute("class") or "").split()
    assert "sh-compact-records" in classes, classes

    expected_display = "grid" if narrow else "table"
    actual_display = table.evaluate("element => getComputedStyle(element).display")
    assert actual_display == expected_display, (classes, expected_display, actual_display)

    rows = table.locator("tbody > tr.sh-compact-record")
    if rows.count() == 0:
        empty_rows = table.locator("tbody > tr.sh-compact-empty-row")
        assert empty_rows.count() == 1, (classes, "no compact data or empty row")
        assert empty_rows.locator(":scope > td.sh-empty").is_visible(), (
            classes,
            "compact empty state is hidden",
        )
    for row_index in range(rows.count()):
        cells = rows.nth(row_index).locator(":scope > th, :scope > td")
        assert cells.count() > 0, (classes, row_index, "row has no cells")
        for control_index in range(cells.count()):
            assert cells.nth(control_index).is_visible(), (row_index, control_index)
        for cell_index in range(cells.count()):
            cell = cells.nth(cell_index)
            cell_classes = (cell.get_attribute("class") or "").split()
            label = cell.get_attribute("data-label")
            assert "sh-compact-record" in cell_classes, (row_index, cell_index, cell_classes)
            assert label, (row_index, cell_index, cell.inner_text())
            assert cell.is_visible(), (row_index, cell_index, label)
            if narrow:
                generated_label = cell.evaluate(
                    "element => getComputedStyle(element, '::before').content"
                )
                assert generated_label == f'"{label}"', (label, generated_label)

    actions = rows.locator("a, button, input:not([type=hidden]), select")
    if actions.count():
        action = actions.first
        assert action.is_visible(), classes
        action.evaluate("element => element.focus({focusVisible: true})")
        assert action.evaluate(
            "element => element === document.activeElement && element.matches(':focus-visible')"
        ), (classes, action.inner_text())
        assert action.evaluate(
            "element => parseFloat(getComputedStyle(element).outlineWidth) >= 2"
        ), (classes, action.inner_text())

    overflow = page.evaluate(
        """() => ({
          viewport: innerWidth,
          document: document.documentElement.scrollWidth,
          nodes: Array.from(document.querySelectorAll('body *'))
            .map(element => ({
              selector: element.tagName.toLowerCase() + (element.id ? '#' + element.id : '') +
                (typeof element.className === 'string' && element.className ? '.' + element.className.trim().split(/\\s+/).join('.') : ''),
              left: Math.round(element.getBoundingClientRect().left),
              right: Math.round(element.getBoundingClientRect().right),
              width: Math.round(element.getBoundingClientRect().width),
              scrollWidth: element.scrollWidth,
              clientWidth: element.clientWidth,
            }))
            .filter(element => element.right > innerWidth || element.left < 0)
            .slice(0, 12)
        })"""
    )
    assert overflow["document"] <= overflow["viewport"], ("page horizontal overflow", classes, overflow)
