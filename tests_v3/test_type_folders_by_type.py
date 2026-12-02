"""Type folders sort by file type only, and the app offers to fix ones that don't.

A folder outside Projects that also sorts by words in file names or by website is
pointed out. The person can sort it by type only, make a project from its words,
or keep it. Nothing changes until they pick.
"""

from __future__ import annotations

import pytest

from download_sorter import fixes
from download_sorter import folder_designer as fd
from download_sorter.config import Config, Rule
from download_sorter.router import FileCandidate, evaluate

# These tests use the real new-install settings (no rule packs).
pytestmark = pytest.mark.shipped_defaults


def _dest(cfg: Config, name: str, url: str = "") -> str:
    return fixes.dest_folder(evaluate(FileCandidate(name, source_url=url), cfg, include_trace=False))


def _images_with_lamp() -> Config:
    cfg = Config.new_install()
    cues = fd.folder_cues(cfg, "Images")
    return fd.set_cues(cfg, "Images", fd.FolderCues(extensions=cues.extensions, keywords=["lamp"])).config


def test_a_new_install_sorts_every_folder_by_type_only() -> None:
    assert fd.type_folder_checks(Config.new_install()) == []


def test_words_on_a_type_folder_are_pointed_out() -> None:
    cfg = _images_with_lamp()
    # The word makes Images catch only images named "lamp"; other .ico files fall to Other.
    assert _dest(cfg, "favicon.ico") == "Other"
    checks = fd.type_folder_checks(cfg)
    assert [(c.path, c.kind, c.words) for c in checks] == [("Images", fd.KIND_MIXED, ["lamp"])]
    assert ".ico" in checks[0].types
    assert not checks[0].can_be_project


def test_sort_by_type_only_puts_the_folder_back_exactly() -> None:
    before = Config.new_install()
    cfg = _images_with_lamp()
    change = fd.sort_by_type_only(cfg, "Images")
    assert change.message == "“Images” now sorts by type only"
    # Files of its types waiting in Other move back in.
    assert change.fill_path == "Images"
    out = change.config
    assert _dest(out, "favicon.ico") == "Images"
    assert _dest(out, "lamp_render.png").startswith("Images")
    assert out.category_map == before.category_map
    assert out.type_subfolders == before.type_subfolders
    assert fd.folder_cues(out, "Images\\JPG").extensions == fd.folder_cues(before, "Images\\JPG").extensions
    assert fd.type_folder_checks(out) == []


def test_name_rules_into_a_type_folder_are_found_and_removed() -> None:
    cfg = fd.teach(Config.new_install(), "Documents", "invoice_october.pdf").config
    rule_ids = [r.id for r in cfg.rules if r.destination == "Documents"]
    checks = fd.type_folder_checks(cfg)
    assert [(c.path, c.kind, c.words, c.rule_ids) for c in checks] == [("Documents", fd.KIND_MIXED, ["invoice"], rule_ids)]
    out = fd.sort_by_type_only(cfg, "Documents").config
    assert not any(r.id in rule_ids for r in out.rules)
    assert _dest(out, "invoice_may.pdf") == "Documents\\PDF"
    assert fd.type_folder_checks(out) == []


def test_a_word_folder_can_become_a_project_or_stop_sorting_by_name() -> None:
    cfg = fd.add_folder(Config.new_install(), "Go-Kart", "", fd.FolderCues(keywords=["kart"])).config
    (check,) = fd.type_folder_checks(cfg)
    assert check.kind == fd.KIND_WORDS and check.can_be_project
    change = fd.sort_by_type_only(cfg, "Go-Kart")
    assert "no longer sorts by name" in change.message
    # Nothing moves: the folder just stops getting new files.
    assert change.fill_path == ""
    assert _dest(change.config, "kart_chassis.step") == "3D Models\\STEP"
    assert fd.is_manual(change.config, "Go-Kart")


def test_a_website_folder_is_pointed_out_too() -> None:
    cfg = Config.new_install()
    cfg.rules.insert(
        0, Rule(id="mine-1", name="MakerWorld", destination="3D Models\\MakerWorld", domains=["makerworld.com"], extensions=[".3mf"])
    )
    (check,) = fd.type_folder_checks(cfg)
    assert (check.path, check.kind, check.sites) == ("3D Models\\MakerWorld", fd.KIND_SITES, ["makerworld.com"])
    out = fd.sort_by_type_only(cfg, check.path).config
    assert _dest(out, "benchy.3mf", "https://makerworld.com/x") == "3D Models\\3MF"


def test_keep_it_is_remembered_and_follows_a_rename() -> None:
    cfg = _images_with_lamp()
    kept = fd.keep_sorting_by_name(cfg, "Images")
    assert "won’t be asked" in kept.message
    assert fd.type_folder_checks(kept.config) == []
    # Nothing about sorting changed.
    assert _dest(kept.config, "favicon.ico") == "Other"
    renamed = fd.rename_folder(kept.config, "Images", "Pictures").config
    assert renamed.kept_name_folders == ["Pictures"]
    assert fd.type_folder_checks(renamed) == []
    again = Config.from_dict(renamed.to_dict())
    assert again.kept_name_folders == ["Pictures"]


def test_projects_are_never_checked() -> None:
    cfg = fd.add_project(Config.new_install(), "Desk Lamp", ["lamp"]).config
    assert fd.type_folder_checks(cfg) == []
    assert fd.name_check(cfg, "Projects\\Desk Lamp") is None


def test_making_a_project_from_a_folders_words() -> None:
    cfg = _images_with_lamp()
    change = fd.project_from_folder_words(cfg, "Images", "Lamp", ["lamp"])
    out = change.config
    assert change.selected_path == "Projects\\Lamp"
    # Both folders fill: the project with its word's files, Images with its types from Other.
    assert change.all_fill_paths() == ["Projects\\Lamp", "Images"]
    assert _dest(out, "lamp_render.png") == "Projects\\Lamp\\Images"
    assert _dest(out, "favicon.ico") == "Images"
    assert fd.type_folder_checks(out) == []


def test_rule_pack_folders_are_offered_too_without_taking_types() -> None:
    cfg = Config.with_starter_defaults(("school", "career", "3d_printing"))
    checks = {c.path: c for c in fd.type_folder_checks(cfg)}
    assert set(checks) == {"Documents\\School", "Documents\\Career", "3D Models\\MakerWorld", "3D Models\\Downloaded Models"}
    site = checks["3D Models\\Downloaded Models"]
    # .3mf only narrows the website match there; the type belongs to 3D Models.
    assert site.kind == fd.KIND_SITES and site.types == []
    out = fd.sort_by_type_only(cfg, site.path).config
    assert _dest(out, "benchy.3mf", "https://www.printables.com/model/1") == "3D Models\\3MF"
    assert _dest(out, "benchy.3mf") == _dest(cfg, "benchy.3mf")
    assert checks["Documents\\Career"].kind == fd.KIND_WORDS
