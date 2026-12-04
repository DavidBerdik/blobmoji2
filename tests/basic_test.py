from fontTools import ttLib
from pathlib import Path
import pytest
import re

from colr_svg_sources import COLRV0_LIMIT
from colrv0_measure import colr_v0_layer_record_count, over_limit


NAME_ID_FAMILY = 1
NAME_ID_UNIQUE_ID = 3
NAME_ID_FULLNAME = 4
NAME_ID_POSTSCRIPT_NAME = 6


def test_consistent_version():
    fonts_dir = Path("fonts")
    assert fonts_dir.is_dir()

    name5_re = re.compile(r"^Version (\d+.\d+);GOOG;noto-emoji:\d+:[a-z0-9]+$")

    debug_versions = []
    versions = set()
    for font_file in fonts_dir.rglob("*.ttf"):
        font = ttLib.TTFont(font_file)
        head_ver = f"{font['head'].fontRevision:.03f}"
        versions.add(head_ver)
        debug_versions.append(f"{font_file.name} head {head_ver}")
        for name in font["name"].names:
            # name 5 is version
            if name.nameID != 5:
                continue
            if not name.isUnicode():
                continue
            match = name5_re.match(name.toUnicode())
            assert match is not None, f"{name.toUnicode()} is malformed"
            versions.add(match.group(1))
            debug_versions.append(f"{font_file.name} name {match.group(1)}")
    debug_versions = "\n".join(debug_versions)
    assert (
        len(versions) == 1
    ), f"Should have a consistent version, found\n{debug_versions}"


def test_consistent_fstype():
    fonts_dir = Path("fonts")
    assert fonts_dir.is_dir()

    name5_re = re.compile(r"^Version (\d+.\d+);GOOG;noto-emoji:\d+:[a-z0-9]+$")

    debug_fstypes = []
    fstypes = set()
    for font_file in fonts_dir.rglob("*.ttf"):
        font = ttLib.TTFont(font_file)
        fstype = font["OS/2"].fsType
        fstypes.add(fstype)
        debug_fstypes.append(f"{font_file.name} fsType {fstype}")
    debug_fstypes = "\n".join(debug_fstypes)
    assert fstypes == {0}, f"All fsType's should be 0, found\n{debug_fstypes}"


def test_has_emojicompat():
    fonts_dir = Path("fonts")
    assert fonts_dir.is_dir()

    ec_fonts = set(fonts_dir.rglob("*-emojicompat.ttf"))
    assert {f.name for f in ec_fonts} == {
        "Noto-COLRv0-emojicompat.ttf",
        "Noto-COLRv1-emojicompat.ttf",
        "NotoColorEmoji-emojicompat.ttf",
    }

    for font_file in ec_fonts:
        font = ttLib.TTFont(font_file)
        assert "meta" in font, f"{font_file.name} should have a meta table"
        assert (
            "Emji" in font["meta"].data
        ), f"{font_file.name} should have emojicompat data"


def name(font, name_id):
    values = set()
    for name in font["name"].names:
        if name.nameID == name_id:
            values.add(name.toUnicode())
    assert len(values) == 1, f"{name_id} has multiple definitions: {values}"
    return next(iter(values))


def test_colrv0_staged_over_limit_includes_merged_layers():
    low_glyph_estimate = {
        "total_merged_layers": COLRV0_LIMIT + 1,
        "estimated_glyph_ids": 100,
    }
    assert over_limit(low_glyph_estimate)
    under = {
        "total_merged_layers": COLRV0_LIMIT,
        "estimated_glyph_ids": COLRV0_LIMIT,
    }
    assert not over_limit(under)


def test_colrv0_tables():
    fonts_dir = Path("fonts")
    for name in ("Noto-COLRv0.ttf", "Noto-COLRv0-noflags.ttf"):
        colr0 = fonts_dir / name
        if not colr0.is_file():
            continue
        font = ttLib.TTFont(colr0)
        assert "COLR" in font
        assert font["COLR"].version == 0
        assert "CPAL" in font
        assert "SVG " not in font
        assert colr_v0_layer_record_count(font) <= 65535
        assert font["maxp"].numGlyphs <= 65535


def test_flagsonly_name():
    fonts_dir = Path("fonts")
    assert fonts_dir.is_dir()
    font_file = fonts_dir / "NotoColorEmoji-flagsonly.ttf"
    font = ttLib.TTFont(font_file)
    assert [
        "Noto Color Emoji Flags",
        "Noto Color Emoji Flags",
        "Noto Color Emoji Flags",
        "NotoColorEmojiFlags",
    ] == [
        name(font, NAME_ID_FAMILY),
        name(font, NAME_ID_FULLNAME),
        name(font, NAME_ID_UNIQUE_ID),
        name(font, NAME_ID_POSTSCRIPT_NAME),
    ]
