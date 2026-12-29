"""The docs have one mission and one navigation, and no page outside it (0.1.9, item 1).

Nothing here builds the docs. ``make docs`` does that with ``mkdocs build --strict``, which fails on a page that is
not in the nav because of the ``validation`` block of mkdocs.yml. The test jobs have no MkDocs, so these tests say the
same from the files, and they check what the build cannot, which is that the mission is one text in the README, the
docs home and the About page, and that the short forms of it, in the package, the command line and the site, agree.
"""

import re
import tomllib
from pathlib import Path

import local_data_platform
from local_data_platform.cli import build_parser

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS = REPO_ROOT / "docs"
MKDOCS = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")

# What every statement of the mission says, whatever its length. The long form is the first paragraph of docs/about.md.
CORE = "full data platform in a box"
SHORT = "a full data platform in a box that runs on your laptop"


def nav_text() -> str:
    body = MKDOCS.split("\nnav:\n", 1)[1].split("\ntheme:", 1)[0]
    return "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))


def nav_pages() -> list[str]:
    """The pages that the nav names, as paths under docs/, in the order of the nav."""
    entries = re.findall(r'^\s*- (?:"[^"]*"|[^":\n]+):\s*(\S+\.md)\s*$', nav_text(), flags=re.M)
    return [entry.removeprefix("./") for entry in entries if "://" not in entry]


def pages_on_disk() -> list[str]:
    return sorted(path.relative_to(DOCS).as_posix() for path in DOCS.rglob("*.md"))


def first_paragraph(path: Path) -> str:
    """The paragraph that follows the title, with its line breaks and extra spaces gone."""
    text = re.sub(r"\A---\n.*?\n---\n", "", path.read_text(encoding="utf-8"), flags=re.S).lstrip("\n")
    paragraphs = re.split(r"\n[ \t]*\n", text)
    assert paragraphs[0].startswith("# "), f"{path.name} does not open with its title"
    return " ".join(paragraphs[1].split())


# --------------------------------------------------------------------------- one navigation


def test_the_nav_parser_reads_every_line_that_names_a_page():
    named = [line for line in nav_text().splitlines() if ".md" in line and "://" not in line]

    assert len(named) == len(nav_pages()) > 20


def test_every_entry_of_the_nav_is_a_page_of_the_docs():
    missing = [page for page in nav_pages() if not (DOCS / page).is_file()]

    assert missing == []


def test_every_page_of_the_docs_is_in_the_nav_once():
    pages = nav_pages()
    twice = sorted({page for page in pages if pages.count(page) > 1})
    outside = sorted(set(pages_on_disk()) - set(pages))

    assert twice == [], "a page that the nav lists twice"
    assert outside == [], "a page that is not in the nav, so the strict build of make docs fails on it"


def test_mkdocs_warns_on_a_page_outside_the_nav_and_make_docs_builds_strict():
    # MkDocs only informs about such a page unless the config says warn, and --strict turns a warning into a failure.
    # The block is read as indented text, because PyYAML is not a dependency of the project.
    validation = re.search(r"^validation:\n((?:[ ]+\S.*(?:\n|\Z)|[ ]*\n)+)", MKDOCS, flags=re.M)
    block = validation.group(1) if validation else ""
    nav = re.search(r"^  nav:\n((?:    \S.*(?:\n|\Z)|[ ]*\n)+)", block, flags=re.M)

    assert nav and re.search(r"^    omitted_files: [\"']?warn[\"']?\s*(#.*)?$", nav.group(1), flags=re.M)
    assert "$(PY) -m mkdocs build --strict" in (REPO_ROOT / "Makefile").read_text(encoding="utf-8")


def pages_with_links() -> list[Path]:
    """The Markdown files that a reader of the repository follows links in. Hidden folders are left out."""
    folders = [DOCS, *(REPO_ROOT / name for name in ("examples", "spark", "tools"))]
    found = [REPO_ROOT / "README.md", REPO_ROOT / "CHANGELOG.md"]
    found += [path for folder in folders for path in folder.rglob("*.md")]
    return [path for path in found if not any(part.startswith(".") for part in path.relative_to(REPO_ROOT).parts)]


def link_targets(path: Path):
    """The Markdown files that ``path`` links to, with the line of each link, inline or by reference. Not code."""
    in_fence = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if re.match(r"\s*(```|~~~)", line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = re.sub(r"`[^`\n]*`", "", line)
        targets = re.findall(r"\]\(\s*<?([^)\s>]+)", line) + re.findall(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)", line)
        for target in targets:
            if "://" in target or target.startswith("mailto:"):
                continue
            page = target.split("#", 1)[0].split("?", 1)[0]
            if page.endswith(".md"):
                yield number, page


def is_file_with_this_name(path: Path) -> bool:
    """A file that is there under exactly this name, which a disk that ignores case would not insist on."""
    return path.is_file() and path.name in {sibling.name for sibling in path.parent.iterdir()}


def test_every_link_to_a_markdown_file_resolves_in_the_docs_the_readme_the_examples_and_the_spark_job():
    # Only the file is checked. A heading in it, an image and a URL are not.
    broken, checked = [], 0
    for path in pages_with_links():
        for number, page in link_targets(path):
            checked += 1
            if not is_file_with_this_name(path.parent / page):
                broken.append(f"{path.relative_to(REPO_ROOT)}:{number} links to {page}")

    assert checked > 80, "the link scan found too few links, so it is not reading the pages"
    assert broken == []


# --------------------------------------------------------------------------- one mission


def test_the_mission_is_one_paragraph_that_opens_the_about_page_the_docs_home_and_the_readme():
    mission = first_paragraph(DOCS / "about.md")

    assert mission.startswith(f"Local Data Platform is a {CORE}.")
    assert 40 < len(mission.split()) < 120, "a mission is a paragraph, not a page and not a slogan"
    assert first_paragraph(DOCS / "index.md") == mission
    assert first_paragraph(REPO_ROOT / "README.md") == mission


def test_the_mission_names_the_layers_in_the_order_of_the_first_paragraph_of_the_roadmap():
    mission = first_paragraph(DOCS / "about.md")
    layers = ["storing", "modelling", "schedule", "serving", "watching", "reporting", "analysing", "plain English"]
    positions = [mission.index(layer) for layer in layers]
    roadmap = first_paragraph(DOCS / "roadmap.md")

    assert positions == sorted(positions)
    assert ("First you store and model the data, then you run it on a schedule, serve trusted gold tables, watch them, "
            "report on them, analyse them and ask them questions in plain English.") in roadmap


def test_the_short_forms_of_the_mission_agree_with_it():
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    site = re.search(r"^site_description: (.+)$", MKDOCS, flags=re.M).group(1)
    summary = build_parser().description

    assert CORE in project["description"] and CORE in site
    assert local_data_platform.__doc__.splitlines()[0] == f"local-data-platform: {SHORT}."
    assert summary.startswith(f"local-data-platform: {SHORT}"), summary
    assert SHORT in project["description"].lower() and SHORT in site.lower()
