"""The pages of prd/ and the index that has a row for each of them (0.1.9, item 1).

The pages are the product requirements, and the pages that go with them, that were pages of the docs site until 0.1.8.
They were moved as they were, so these tests do not read them. They check the index, prd/README.md, against the
folder, which is what stops a page from being added or removed without a row, and a link of the index from pointing
at nothing. The docs site is built from docs/ only, so nothing in prd/ is part of the strict build of make docs.
"""

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PRD = REPO_ROOT / "prd"
INDEX = PRD / "README.md"
STATUSES = {"Built", "Partly built", "Built differently", "Not built", "Reference only"}


def pages_on_disk() -> list[str]:
    """The Markdown pages under prd/ other than the index, as paths under prd/."""
    return sorted(path.relative_to(PRD).as_posix() for path in PRD.rglob("*.md") if path != INDEX)


def rows() -> list[list[str]]:
    """The cells of each row of the table. A row is a line that opens with a link, so the header is not one."""
    lines = INDEX.read_text(encoding="utf-8").splitlines()
    found = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines if line.startswith("| [")]
    assert found, "the table of the index has no rows, so it is not being read"
    return found


def page_of(row: list[str]) -> str:
    """The page that the first cell of a row links to. The text of the link is the path of the page too."""
    link = re.fullmatch(r"\[([^\]]+)\]\(([^)]+)\)", row[0])
    assert link, f"the first cell of a row is not a link to a page, it is {row[0]!r}"
    assert link.group(1) == link.group(2), f"the text of the link {row[0]!r} is not the path that it links to"
    return link.group(2)


def link_targets(text: str) -> list[str]:
    """What the Markdown links of the text point at, inline or by reference, other than web addresses and headings."""
    inline = re.findall(r"\]\(\s*<?([^)\s>]+)", text)
    by_reference = re.findall(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)", text, flags=re.M)
    targets = inline + by_reference
    return [target for target in targets if "://" not in target and not target.startswith(("#", "mailto:"))]


def is_file_with_this_name(path: Path) -> bool:
    """A file that is there with exactly this name, in folders that have exactly theirs, which a disk that ignores case
    would not insist on. A path that leaves the repository is not one."""
    try:
        parts = Path(os.path.normpath(path)).relative_to(REPO_ROOT).parts
    except ValueError:
        return False
    folder = REPO_ROOT
    for part in parts:
        if not folder.is_dir() or part not in {entry.name for entry in folder.iterdir()}:
            return False
        folder = folder / part
    return folder.is_file()


def test_the_index_has_a_row_for_every_page_and_no_other_row():
    assert sorted(page_of(row) for row in rows()) == pages_on_disk()


def test_every_row_has_four_cells_and_a_status_from_the_list():
    for row in rows():
        assert len(row) == 4, row[0]
        assert all(row), f"a cell of the row for {row[0]} is empty"
        assert row[2] in STATUSES, f"{row[0]} has the status {row[2]!r}"


def test_every_link_of_the_index_to_a_file_points_at_a_file_that_is_there():
    targets = link_targets(INDEX.read_text(encoding="utf-8"))
    missing = [target for target in targets
               if not is_file_with_this_name(INDEX.parent / target.split("#", 1)[0].split("?", 1)[0])]

    assert len(targets) >= len(rows()), "the link scan found too few links, so it is not reading the index"
    assert missing == []


def test_the_index_points_at_the_requirements_that_were_built():
    assert "](../examples/restaurant/PRD.md)" in INDEX.read_text(encoding="utf-8")
