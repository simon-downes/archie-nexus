from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

import pytest
from archie_agent.exec.tools.fs import edit, write
from archie_shared.brain import (
    BrainError,
    _lock_path,
    brain_root,
    mutate,
    parse_entry,
    rebuild_index,
    search,
)


def _entry(name: str, updated: str = "2025-01-01T00:00:00+00:00", body: str = "") -> str:
    return f"---\nname: {name}\nsummary: summary {name}\ntags: [tag]\nupdated: '{updated}'\n---\n{body}"


def test_default_root_resolution(monkeypatch, tmp_path):
    monkeypatch.delenv("ARCHIE_BRAIN_DIR", raising=False)
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path / "home"))
    assert brain_root() == (tmp_path / "home" / "brain").resolve()


def test_root_resolution_and_timestamp_precision(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path / "home"))
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", "custom")
    assert brain_root() == (tmp_path / "home" / "custom").resolve()
    assert _lock_path(brain_root()) == tmp_path / "home" / ".custom.brain.lock"
    parsed = parse_entry(_entry("one"))
    assert parsed["updated"] == "2025-01-01T00:00:00.000000+00:00"


@pytest.mark.parametrize(
    "content",
    [
        "plain text",
        "---\\nname: bad\\nsummary: [broken\\n---\\nbody",
        "---\\nname: missing\\n---\\nbody",
    ],
)
def test_malformed_entries_are_excluded(monkeypatch, tmp_path, content):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "bad.md").write_text(content)
    assert rebuild_index() == []


def test_arbitrary_nested_reserved_names_are_indexed(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    for relative in ("archive/BRAIN.md", "notes/index.yaml", "_draft.md"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_entry(relative))
    records = rebuild_index()
    assert {record["path"] for record in records} == {
        "archive/BRAIN.md",
        "notes/index.yaml",
        "_draft.md",
    }


def test_rebuild_excludes_root_infrastructure(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "BRAIN.md").write_text(_entry("guidance"))
    (tmp_path / "SOUL.md").write_text(_entry("soul"))
    (tmp_path / "real.md").write_text(_entry("real"))
    assert [record["path"] for record in rebuild_index()] == ["real.md"]


def test_manual_index_cannot_expose_root_infrastructure(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "BRAIN.md").write_text(_entry("guidance"))
    (tmp_path / "index.yaml").write_text(
        "entries:\n- path: BRAIN.md\n  name: guidance\n  summary: bad\n  tags: []\n  updated: '2025-01-01T00:00:00+00:00'\n"
    )
    assert search("guidance") == []


def test_top_level_plans_are_never_indexed_or_searched(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    for relative in ("plans/app/2026-12-29-x.md", "notes/plans/y.md"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_entry(relative, body="plan body"))
    (tmp_path / "index.yaml").write_text(
        "entries:\n- path: plans/app/2026-12-29-x.md\n  name: x\n  summary: s\n  tags: []\n"
        "  updated: '2025-01-01T00:00:00+00:00'\n"
    )
    assert [hit["path"] for hit in search("plan body")] == ["notes/plans/y.md"]
    assert [record["path"] for record in rebuild_index()] == ["notes/plans/y.md"]


def test_a_link_to_a_plan_is_not_indexed(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    plan = tmp_path / "plans" / "app" / "p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text(_entry("plan"))
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "link.md").symlink_to(plan)
    assert rebuild_index() == []


@pytest.mark.asyncio
async def test_writing_and_editing_a_plan_keeps_it_verbatim_and_out_of_the_index(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    plan = tmp_path / "plans" / "app" / "2026-12-29-x.md"
    await write(str(plan), "# Plan\n\nStatus: planning\n")
    await edit(str(plan), "Status: planning", "Status: building")
    with_frontmatter = _entry("looks like an entry", body="plan body")
    await write(str(plan.with_name("y.md")), with_frontmatter)

    assert plan.read_text() == "# Plan\n\nStatus: building\n"
    assert plan.with_name("y.md").read_text() == with_frontmatter  # no updated stamp
    assert search("plan body") == []


def test_binary_file_can_be_overwritten(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    path = tmp_path / "binary.dat"
    path.write_bytes(b"\\x00\\xff")
    from archie_shared.brain import mutate

    mutate(path, "ordinary text")
    assert path.read_text() == "ordinary text"


@pytest.mark.asyncio
async def test_write_timestamps_indexes_and_searches(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    await write(
        str(tmp_path / "nested" / "entry.md"),
        _entry("written", updated="2000-01-01T00:00:00+00:00", body="write body"),
    )
    hits = search("write body")
    assert hits[0]["path"] == "nested/entry.md"
    assert "2000" not in (tmp_path / "nested" / "entry.md").read_text()


@pytest.mark.asyncio
async def test_edit_timestamps_indexes_and_searches(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    path = tmp_path / "entry.md"
    path.write_text(_entry("entry", body="old body"))
    rebuild_index()
    await edit(str(path), "old body", "new body")
    assert search("new body")[0]["path"] == "entry.md"
    assert search("old") == []


@pytest.mark.asyncio
async def test_invalid_existing_edit_preserves_file_and_index(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    path = tmp_path / "entry.md"
    original = _entry("entry", body="keep")
    path.write_text(original)
    rebuild_index()
    from archie_agent.exec.tools import EditError

    with pytest.raises(EditError):
        await edit(str(path), "name: entry", "name: ")
    assert path.read_text() == original
    assert search("keep")[0]["path"] == "entry.md"


def test_missing_and_malformed_index_rebuild(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "entry.md").write_text(_entry("entry"))
    (tmp_path / "index.yaml").write_text("not: [valid")
    assert search("entry")[0]["path"] == "entry.md"


def test_stale_index_detects_changed_and_deleted_entries(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    path = tmp_path / "entry.md"
    path.write_text(_entry("old"))
    rebuild_index()
    old = time.time() - 2 * 86400
    os.utime(tmp_path / "index.yaml", (old, old))
    path.write_text(_entry("changed"))
    assert search("changed")[0]["name"] == "changed"
    path.unlink()
    assert search("changed") == []


def test_search_matches_body_only_and_uses_literal_terms(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    path = tmp_path / "entry.md"
    path.write_text(_entry("entry", body="literal [punctuation] body"))
    rebuild_index()
    hits = search("[punctuation]")
    assert hits[0]["path"] == "entry.md"
    assert "literal" in hits[0]["excerpt"]


def test_concurrent_rebuilds_share_adjacent_lock(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "entry.md").write_text(_entry("entry"))
    script = "from archie_shared.brain import rebuild_index; rebuild_index()"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.environ.get("PYTHONPATH", "")
    processes = [subprocess.Popen([sys.executable, "-c", script], env=env) for _ in range(2)]
    assert all(process.wait(timeout=10) == 0 for process in processes)
    assert (tmp_path.parent / f".{tmp_path.name}.brain.lock").exists()


def test_search_ranking_or_terms_and_limits(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "name.md").write_text(_entry("alpha", body=""))
    (tmp_path / "summary.md").write_text(_entry("other", body="alpha"))
    rebuild_index()
    hits = search("alpha beta", limit=50)
    assert hits[0]["path"] == "name.md"
    assert len(search("alpha", limit=0)) == 0
    assert len(search("alpha", limit=500)) <= 50


def test_zero_limit_skips_search(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    assert search("anything", limit=0) == []
    with pytest.raises(Exception, match="negative"):
        search("anything", limit=-1)


def _comparable(hits):
    return [(h["path"], round(h["score"], 6), h["excerpt"]) for h in hits]


def test_search_without_refreshing_ranks_the_same_and_writes_nothing(monkeypatch, tmp_path):
    root = tmp_path / "brain"
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(root))
    assert search("alpha", refresh_index=False) == []
    assert not root.exists()  # a missing root is not created

    root.mkdir()
    (root / "name.md").write_text(_entry("alpha", body="x"))
    (root / "body.md").write_text(_entry("other", body="alpha here"))
    read_only = search("alpha", refresh_index=False)
    assert not (root / "index.yaml").exists()
    assert not (tmp_path / ".brain.brain.lock").exists()

    refreshed = search("alpha")
    assert (root / "index.yaml").exists()
    assert _comparable(read_only) == _comparable(refreshed)
    assert [h["path"] for h in refreshed] == ["name.md", "body.md"]

    # A stale index on disk is rebuilt in memory, not rewritten.
    (root / "new.md").write_text(_entry("alpha new", body="x"))
    old = time.time() - 2 * 86400
    os.utime(root / "index.yaml", (old, old))
    before = (root / "index.yaml").read_text()
    assert "new.md" in [h["path"] for h in search("alpha", refresh_index=False)]
    assert (root / "index.yaml").read_text() == before


def test_search_without_rg_matches_rg(monkeypatch, tmp_path):
    assert shutil.which("rg"), "the baseline needs rg on PATH"
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    files = {
        "name.md": _entry("deploy guide", body="steps"),
        "tags.md": "---\nname: runbook\nsummary: s\ntags: [deploy]\nupdated: '2025-01-01T00:00:00+00:00'\n---\nx",
        "body/one.md": _entry("notes", body="intro\nWe DEPLOY on Fridays\nand ship\n"),
        "body/two.md": _entry("other ship", body="ship it"),
        "none.md": _entry("unrelated", body="nothing"),
        ".hidden/secret.md": _entry("hidden deploy", body="deploy ship"),
        "dir/.draft.md": _entry("draft", body="deploy"),
    }
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    (tmp_path / "alias.md").symlink_to(tmp_path / "body" / "two.md")
    rebuild_index()

    with_rg = search("deploy ship", limit=50)
    monkeypatch.setattr("archie_shared.brain.shutil.which", lambda name: None)
    monkeypatch.setattr(
        "archie_shared.brain.subprocess.run",
        lambda *a, **k: pytest.fail("rg must not run when it is not on PATH"),
    )
    without_rg = search("deploy ship", limit=50)

    assert _comparable(without_rg) == _comparable(with_rg)
    paths = [h["path"] for h in with_rg]
    assert {"name.md", "tags.md", "body/one.md", "body/two.md"} <= set(paths)
    # Indexed, but rg skips hidden paths and symlinks, so they have no body match.
    assert next(h for h in with_rg if h["path"] == ".hidden/secret.md")["excerpt"] is None
    assert next(h for h in with_rg if h["path"] == "alias.md")["excerpt"] is None
    assert next(h for h in with_rg if h["path"] == "body/one.md")["excerpt"] == (
        "We DEPLOY on Fridays"
    )


def _frontmatter(name: str, summary: str, tags: str, body: str = "x") -> str:
    return (
        f"---\nname: {name}\nsummary: {summary}\ntags: {tags}\n"
        f"updated: '2000-01-01T00:00:00+00:00'\n---\n{body}"
    )


def test_index_write_failure_rolls_back_file_and_index(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    existing = tmp_path / "entry.md"
    existing.write_text(_entry("entry", body="old body"))
    rebuild_index()
    entry_before = existing.read_bytes()
    index_before = (tmp_path / "index.yaml").read_bytes()

    def fail(root, records):
        raise OSError("index disk full")

    monkeypatch.setattr("archie_shared.brain._write_index", fail)
    with pytest.raises(OSError, match="index disk full"):
        mutate(existing, _entry("entry", body="new body"))
    assert existing.read_bytes() == entry_before
    assert (tmp_path / "index.yaml").read_bytes() == index_before

    created = tmp_path / "created.md"
    with pytest.raises(OSError, match="index disk full"):
        mutate(created, _entry("created"))
    assert not created.exists()
    assert (tmp_path / "index.yaml").read_bytes() == index_before


@pytest.mark.parametrize("tags", ["solo", "[1]"])
def test_entries_whose_tags_are_not_a_list_of_strings_are_rejected(monkeypatch, tmp_path, tags):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "bad.md").write_text(_frontmatter("bad", "s", tags))
    assert rebuild_index() == []

    existing = tmp_path / "entry.md"
    original = _entry("entry")
    existing.write_text(original)
    with pytest.raises(BrainError, match="remove required brain frontmatter"):
        mutate(existing, _frontmatter("entry", "s", tags))
    assert existing.read_text() == original


def test_search_weights_name_over_tags_over_summary(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "name.md").write_text(_frontmatter("alpha", "s", "[t]"))
    (tmp_path / "tags.md").write_text(_frontmatter("n", "s", "[alpha]"))
    (tmp_path / "summary.md").write_text(_frontmatter("n", "alpha", "[t]"))
    rebuild_index()

    hits = search("alpha")

    # Dated 2000, so the recency bonus has decayed to ~0 and only the weights remain.
    assert [(h["path"], round(h["score"], 6)) for h in hits] == [
        ("name.md", 3.0),
        ("tags.md", 2.0),
        ("summary.md", 1.0),
    ]
