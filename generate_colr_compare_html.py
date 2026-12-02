#!/usr/bin/env python3
"""Generate a side-by-side COLRv0 vs COLRv1 emoji comparison HTML page."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from fontTools import ttLib

from colr_svg_sources import (
    NOTO_SUBDIVISION_FLAGS,
    NOTO_WAVED_FLAG_SVG_DIR,
    all_colr_svg_paths,
)

try:
    from nototools import font_data
    from nototools import unicode_data as uni_data
except ImportError:  # pragma: no cover
    font_data = None  # type: ignore[assignment]
    uni_data = None  # type: ignore[assignment]

SKIN_TONE_MIN = 0x1F3FB
SKIN_TONE_MAX = 0x1F3FF
RI_MIN = 0x1F1E6
RI_MAX = 0x1F1FF
ZWJ = 0x200D
KEYCAP = 0x20E3
VS16 = 0xFE0F

PREFIX = "emoji_u"
SUFFIX = ".svg"

GRADIENT_RE = re.compile(r"<(?:linear|radial)Gradient\b", re.IGNORECASE)


@dataclass
class EmojiRow:
    svg_path: Path
    svg_href: str
    sequence: tuple[int, ...]
    render_text: str
    hex_label: str
    unicode_name: str
    tags: set[str]
    coverage: str
    sort_key: tuple

    def data_tags(self) -> str:
        return " ".join(sorted(self.tags))


def _repo_root() -> Path:
    return Path(__file__).resolve().parent


def _parse_svg_filename(path: Path) -> tuple[int, ...]:
    name = path.name
    if not (name.startswith(PREFIX) and name.endswith(SUFFIX)):
        raise ValueError(f"unexpected SVG name: {path}")
    stem = name[len(PREFIX) : -len(SUFFIX)]
    return tuple(int(part, 16) for part in stem.split("_"))


def _strip_vs(sequence: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(cp for cp in sequence if cp != VS16)


def _render_text(sequence: tuple[int, ...]) -> str:
    """Unicode string for browser shaping (adds VS16 before keycap combining mark)."""
    chars: list[str] = []
    for i, cp in enumerate(sequence):
        if cp == VS16:
            continue
        chars.append(chr(cp))
        if cp == KEYCAP:
            continue
        if i + 1 < len(sequence) and sequence[i + 1] == KEYCAP:
            if VS16 not in sequence[i : i + 2]:
                chars.append(chr(VS16))
    return "".join(chars)


def _hex_label(sequence: tuple[int, ...]) -> str:
    stripped = _strip_vs(sequence)
    return " ".join(f"{cp:04X}" for cp in stripped)


def _unicode_name(sequence: tuple[int, ...]) -> str:
    if uni_data is None:
        return ""
    stripped = _strip_vs(sequence)
    try:
        if len(stripped) == 1:
            return str(uni_data.name(stripped[0]))
        names = [str(uni_data.name(cp)) for cp in stripped]
        return " + ".join(names)
    except Exception:
        return ""


def _sort_key(sequence: tuple[int, ...]) -> tuple:
    stripped = _strip_vs(sequence)
    return (len(stripped), stripped)


def _read_gradient_tag(svg_path: Path, cache: dict[Path, bool]) -> bool:
    if svg_path in cache:
        return cache[svg_path]
    try:
        text = svg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        cache[svg_path] = False
        return False
    cache[svg_path] = GRADIENT_RE.search(text) is not None
    return cache[svg_path]


def _classify_tags(svg_path: Path, sequence: tuple[int, ...], gradient_cache: dict[Path, bool]) -> set[str]:
    tags: set[str] = set()
    stripped = _strip_vs(sequence)
    if ZWJ in stripped:
        tags.add("zwj")
    if KEYCAP in stripped:
        tags.add("keycap")
    if any(SKIN_TONE_MIN <= cp <= SKIN_TONE_MAX for cp in stripped):
        tags.add("skintone")
    if len(stripped) == 2 and all(RI_MIN <= cp <= RI_MAX for cp in stripped):
        tags.add("flag")
    if any(0xE0061 <= cp <= 0xE007F for cp in stripped):
        tags.add("flag")
    try:
        waved = svg_path.is_relative_to(NOTO_WAVED_FLAG_SVG_DIR)
    except ValueError:
        waved = False
    if waved or svg_path in NOTO_SUBDIVISION_FLAGS:
        tags.add("expected-flag-softlight")
    if _read_gradient_tag(svg_path, gradient_cache):
        tags.add("expected-gradient")
    return tags


def _colr_base_glyphs(font: ttLib.TTFont) -> set[str]:
    colr = font["COLR"]
    if colr.version == 0:
        return set(colr.ColorLayers.keys())
    return {rec.BaseGlyph for rec in colr.table.BaseGlyphList.BaseGlyphPaintRecord}


def _glyph_for_sequence(font: ttLib.TTFont, sequence: tuple[int, ...]) -> str | None:
    if font_data is None:
        raise RuntimeError("nototools is required; pip install notofonttools")
    cmap = font_data.get_cmap(font)
    if len(sequence) == 1:
        return cmap.get(sequence[0])
    try:
        first_glyph = cmap[sequence[0]]
        rest = [cmap[cp] for cp in sequence[1:]]
    except KeyError:
        return None
    for lookup in font["GSUB"].table.LookupList.Lookup:
        if lookup.LookupType != 4:
            continue
        for subtable in lookup.SubTable:
            if not hasattr(subtable, "ligatures"):
                continue
            try:
                for ligature in subtable.ligatures[first_glyph]:
                    if ligature.Component == rest:
                        return ligature.LigGlyph
            except KeyError:
                continue
    return None


def _coverage_for_font(font: ttLib.TTFont, sequence: tuple[int, ...], bases: set[str]) -> bool:
    glyph = _glyph_for_sequence(font, sequence)
    return glyph is not None and glyph in bases


def _validate_font(path: Path, expected_colr_version: int) -> ttLib.TTFont:
    if not path.is_file():
        sys.exit(f"Font not found: {path}\n(run ./full_rebuild.sh first)")
    font = ttLib.TTFont(path)
    if "COLR" not in font or "CPAL" not in font:
        sys.exit(f"{path}: missing COLR or CPAL table")
    if font["COLR"].version != expected_colr_version:
        sys.exit(
            f"{path}: expected COLR version {expected_colr_version}, "
            f"got {font['COLR'].version}"
        )
    return font


def os_relpath(from_dir: Path, target: Path) -> str:
    try:
        return Path(
            __import__("os").path.relpath(target.resolve(), from_dir.resolve())
        ).as_posix()
    except ValueError:
        return target.as_posix()


def build_rows(
    output_html: Path,
    colrv0: Path,
    colrv1: Path,
) -> list[EmojiRow]:
    font0 = _validate_font(colrv0, 0)
    font1 = _validate_font(colrv1, 1)
    bases0 = _colr_base_glyphs(font0)
    bases1 = _colr_base_glyphs(font1)
    gradient_cache: dict[Path, bool] = {}
    rows: list[EmojiRow] = []

    for svg_path in all_colr_svg_paths():
        sequence = _parse_svg_filename(svg_path)
        stripped = _strip_vs(sequence)
        in0 = _coverage_for_font(font0, stripped, bases0)
        in1 = _coverage_for_font(font1, stripped, bases1)
        if in0 and in1:
            coverage = "both"
        elif in0:
            coverage = "v0-only"
        elif in1:
            coverage = "v1-only"
        else:
            coverage = "neither"

        tags = _classify_tags(svg_path, sequence, gradient_cache)
        if coverage != "both":
            tags.add(f"coverage-{coverage}")

        rows.append(
            EmojiRow(
                svg_path=svg_path,
                svg_href=os_relpath(output_html.parent, svg_path.resolve()),
                sequence=sequence,
                render_text=_render_text(sequence),
                hex_label=_hex_label(sequence),
                unicode_name=_unicode_name(sequence),
                tags=tags,
                coverage=coverage,
                sort_key=_sort_key(sequence),
            )
        )

    def row_sort_key(row: EmojiRow) -> tuple:
        cov_rank = 0 if row.coverage != "both" else 1
        return (cov_rank, row.sort_key)

    rows.sort(key=row_sort_key)
    return rows


def _render_card(row: EmojiRow, include_svg: bool) -> str:
    name = html.escape(row.unicode_name) if row.unicode_name else ""
    hex_esc = html.escape(row.hex_label)
    text_html = html.escape(row.render_text)
    badges = []
    if row.coverage != "both":
        badges.append(
            f'<span class="badge badge-error">{html.escape(row.coverage)}</span>'
        )
    if "expected-gradient" in row.tags:
        badges.append('<span class="badge badge-warn">gradient</span>')
    if "expected-flag-softlight" in row.tags:
        badges.append('<span class="badge badge-warn">flag fx</span>')
    badge_html = " ".join(badges)
    svg_cell = ""
    if include_svg:
        svg_cell = (
            '<div class="glyph-col lbl-svg">'
            '<span class="lbl">Source SVG</span>'
            f'<div class="glyph-box box-svg"><img src="{html.escape(row.svg_href)}" '
            f'alt="" loading="lazy" decoding="async"></div></div>'
        )
    return f"""<article class="card" tabindex="0"
      data-coverage="{html.escape(row.coverage)}"
      data-tags="{html.escape(row.data_tags())}"
      data-hex="{html.escape(row.hex_label.lower())}"
      data-name="{name.lower()}"
      data-text="{html.escape(row.render_text)}"
      data-expected="{"1" if ("expected-gradient" in row.tags or "expected-flag-softlight" in row.tags) else "0"}">
  <header class="card-head">
    <code class="hex">{hex_esc}</code>
    {f'<span class="uname">{name}</span>' if name else ''}
    <span class="badges">{badge_html}</span>
  </header>
  <div class="card-body view-side">
    <div class="pair">
      <div class="glyph-col">
        <span class="lbl">COLRv0</span>
        <div class="glyph-box v0-cell"><span class="emo v0" aria-hidden="true">{text_html}</span></div>
      </div>
      <div class="glyph-col">
        <span class="lbl">COLRv1</span>
        <div class="glyph-box v1-cell"><span class="emo v1" aria-hidden="true">{text_html}</span></div>
      </div>
      {svg_cell}
    </div>
  </div>
  <footer class="card-foot">
    <button type="button" class="btn-copy" data-copy="text">Copy emoji</button>
    <button type="button" class="btn-copy" data-copy="hex">Copy hex</button>
  </footer>
</article>"""


def _page_css(font_v0_href: str, font_v1_href: str) -> str:
    return f"""
:root {{
  --emoji-size: 64px;
  --cell-bg: #ffffff;
  --checker-a: #e8e8e8;
  --checker-b: #f4f4f4;
  --onion-opacity: 0.5;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  font-family: system-ui,Segoe UI,Roboto,sans-serif;
  font-size: 14px;
  color: #1a1a1a;
  background: #f0f0f0;
}}
.toolbar {{
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  flex-wrap: wrap;
  gap: 12px 20px;
  align-items: center;
  padding: 12px 16px;
  background: #fff;
  border-bottom: 1px solid #ccc;
  box-shadow: 0 1px 4px rgba(0,0,0,.08);
}}
.toolbar label {{ display: flex; align-items: center; gap: 6px; }}
.toolbar select, .toolbar input[type=search], .toolbar input[type=range] {{
  font: inherit;
  padding: 4px 8px;
}}
.toolbar .status {{ margin-left: auto; font-size: 12px; color: #444; }}
.grid {{
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
  padding: 16px;
}}
.card {{
  background: var(--cell-bg);
  border: 1px solid #ddd;
  border-radius: 8px;
  padding: 8px 10px;
  cursor: pointer;
}}
.card-head {{ font-size: 12px; margin-bottom: 6px; }}
.card-head .hex {{ display: block; font-size: 11px; color: #333; }}
.card-head .uname {{ color: #555; font-size: 11px; }}
.badge {{
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  margin-right: 4px;
}}
.badge-error {{ background: #f8d7da; color: #721c24; }}
.badge-warn {{ background: #fff3cd; color: #856404; }}
.card-body .lbl {{ font-size: 10px; color: #666; display: block; text-align: center; }}
.pair {{
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}}
body.view-stacked .pair {{ grid-template-columns: 1fr; }}
.card-body.view-side .glyph-col {{ text-align: center; }}
.glyph-box {{
  width: var(--emoji-size);
  height: var(--emoji-size);
  margin: 0 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
  position: relative;
  background: transparent;
}}
.box-svg img {{
  width: var(--emoji-size);
  height: var(--emoji-size);
  object-fit: contain;
}}
body.show-svg .pair {{ grid-template-columns: 1fr 1fr 1fr; }}
body.show-svg.view-stacked .pair {{ grid-template-columns: 1fr; }}
body.hide-svg .box-svg, body.hide-svg .glyph-col.lbl-svg {{ display: none; }}
.emo {{
  font-size: var(--emoji-size);
  font-synthesis: none;
  font-kerning: none;
  font-variant-ligatures: common-ligatures;
  font-optical-sizing: none;
  letter-spacing: 0;
  white-space: nowrap;
  unicode-bidi: isolate;
  line-height: 1;
}}
.emo.v0 {{
  font-family: "Blobmoji COLRv0", "no-fallback-emoji";
  font-variant-emoji: emoji;
}}
.emo.v1 {{
  font-family: "Blobmoji COLRv1", "no-fallback-emoji";
  font-variant-emoji: emoji;
}}
body.view-overlay .pair {{ grid-template-columns: 1fr; }}
body.view-overlay .glyph-col:first-child .lbl {{ display: none; }}
body.view-overlay .v1-cell {{
  position: absolute;
  inset: 0;
  margin: auto;
}}
body.view-overlay .v0-cell + .emo.v1,
body.view-overlay .pair .glyph-col:nth-child(2) .v1-cell .emo.v1 {{
  mix-blend-mode: difference;
}}
body.view-overlay .pair {{
  display: block;
  position: relative;
  width: var(--emoji-size);
  margin: 0 auto;
  min-height: var(--emoji-size);
}}
body.view-overlay .glyph-col {{ position: static; }}
body.view-overlay .glyph-col:nth-child(2) {{
  position: absolute;
  inset: 0;
  pointer-events: none;
}}
body.view-onion .pair {{
  display: block;
  position: relative;
  width: var(--emoji-size);
  margin: 0 auto;
  min-height: var(--emoji-size);
}}
body.view-onion .glyph-col:nth-child(2) {{
  position: absolute;
  inset: 0;
  opacity: var(--onion-opacity);
  pointer-events: none;
}}
body.bg-checker {{ --cell-bg: transparent; }}
body.bg-checker .card {{
  background: repeating-conic-gradient(var(--checker-a) 0% 25%, var(--checker-b) 0% 50%) 50% / 16px 16px;
}}
body.bg-white {{ --cell-bg: #fff; }}
body.bg-black {{ --cell-bg: #111; color: #eee; }}
body.bg-black .card-head .hex, body.bg-black .lbl {{ color: #ccc; }}
body.bg-gray {{ --cell-bg: #808080; }}
.card-foot {{ margin-top: 6px; display: flex; gap: 6px; }}
.btn-copy {{
  font-size: 11px;
  padding: 2px 6px;
  cursor: pointer;
}}
.card.filtered-out {{ display: none; }}
dialog#zoom {{
  border: none;
  border-radius: 12px;
  max-width: min(96vw, 720px);
  padding: 16px 20px;
}}
dialog#zoom::backdrop {{ background: rgba(0,0,0,.45); }}
.zoom-glyphs {{
  display: flex;
  gap: 24px;
  justify-content: center;
  flex-wrap: wrap;
  margin: 16px 0;
}}
.zoom-glyphs .emo {{ font-size: 128px; }}
.zoom-meta {{ font-size: 13px; word-break: break-all; }}
#diff-report {{
  margin-top: 12px;
  font-size: 12px;
  max-height: 200px;
  overflow: auto;
}}
canvas.diff-canvas {{ image-rendering: pixelated; max-width: 100%; }}
@font-face {{
  font-family: "Blobmoji COLRv0";
  src: url("{html.escape(font_v0_href)}") format("truetype");
  font-display: block;
  font-style: normal;
  font-weight: 400;
}}
@font-face {{
  font-family: "Blobmoji COLRv1";
  src: url("{html.escape(font_v1_href)}") format("truetype");
  font-display: block;
  font-style: normal;
  font-weight: 400;
}}
"""


def _page_js(meta_json: str) -> str:
    return f"""
const PAGE_META = {meta_json};

function $(sel, root=document) {{ return root.querySelector(sel); }}
function $$(sel, root=document) {{ return [...root.querySelectorAll(sel)]; }}

function applyFilters() {{
  const q = ($('#search')?.value || '').trim().toLowerCase();
  const filter = $('#filter')?.value || 'all';
  let visible = 0;
  $$('.card').forEach(card => {{
    const tags = card.dataset.tags || '';
    const cov = card.dataset.coverage || '';
    const hex = card.dataset.hex || '';
    const name = card.dataset.name || '';
    const text = card.dataset.text || '';
    const expected = card.dataset.expected === '1';
    let show = true;
    if (filter === 'expected-gradient' && !tags.includes('expected-gradient')) show = false;
    else if (filter === 'expected-flag-softlight' && !tags.includes('expected-flag-softlight')) show = false;
    else if (filter === 'unexpected-only' && expected) show = false;
    else if (filter === 'v0-only' && cov !== 'v0-only') show = false;
    else if (filter === 'v1-only' && cov !== 'v1-only') show = false;
    else if (filter === 'zwj' && !tags.includes('zwj')) show = false;
    else if (filter === 'flags' && !tags.includes('flag') && !tags.includes('expected-flag-softlight')) show = false;
    else if (filter === 'skintone' && !tags.includes('skintone')) show = false;
    else if (filter === 'coverage-issue' && cov === 'both') show = false;
    if (show && q) {{
      const hay = hex + ' ' + name + ' ' + text;
      if (!hay.toLowerCase().includes(q) && !text.includes(q)) show = false;
    }}
    card.classList.toggle('filtered-out', !show);
    if (show) visible++;
  }});
  const el = $('#visible-count');
  if (el) el.textContent = String(visible);
}}

function setViewMode(mode) {{
  document.body.classList.remove('view-side','view-stacked','view-overlay','view-onion');
  document.body.classList.add('view-' + mode);
  $$('.card-body').forEach(b => {{
    b.classList.remove('view-side','view-stacked','view-overlay','view-onion');
    b.classList.add('view-' + mode);
  }});
}}

function setBg(mode) {{
  document.body.classList.remove('bg-checker','bg-white','bg-black','bg-gray');
  document.body.classList.add('bg-' + mode);
}}

async function ensureFonts() {{
  const size = 64;
  await Promise.all([
    document.fonts.load(`${{size}}px "Blobmoji COLRv0"`),
    document.fonts.load(`${{size}}px "Blobmoji COLRv1"`),
  ]);
  await document.fonts.ready;
  const st = $('#font-status');
  if (st) {{
    const ok = document.fonts.check(`${{size}}px "Blobmoji COLRv0"`) &&
               document.fonts.check(`${{size}}px "Blobmoji COLRv1"`);
    st.textContent = ok ? 'Fonts loaded' : 'Font load failed — use http:// server';
    st.style.color = ok ? '#0a7' : '#c00';
  }}
}}

function copyText(text) {{
  navigator.clipboard?.writeText(text);
}}

function openZoom(card) {{
  const dlg = $('#zoom');
  if (!dlg) return;
  dlg.dataset.currentHex = card.dataset.hex;
  $('#zoom-hex').textContent = card.dataset.hex;
  $('#zoom-name').textContent = card.dataset.name || '';
  $('#zoom-text').textContent = card.dataset.text;
  const t = card.dataset.text;
  $('#zoom-v0').textContent = t;
  $('#zoom-v1').textContent = t;
  const img = $('#zoom-svg');
  const svgImg = card.querySelector('.box-svg img');
  if (img && svgImg) img.src = svgImg.src;
  dlg.showModal();
  runZoomDiff(t, card.dataset.expected === '1');
}}

function closeZoom() {{
  $('#zoom')?.close();
}}

function visibleCards() {{
  return $$('.card').filter(c => !c.classList.contains('filtered-out'));
}}

function cardIndex(hex) {{
  const cards = visibleCards();
  return cards.findIndex(c => c.dataset.hex === hex);
}}

function navZoom(delta) {{
  const dlg = $('#zoom');
  if (!dlg?.open) return;
  const cards = visibleCards();
  const i = cardIndex(dlg.dataset.currentHex);
  if (i < 0) return;
  const j = (i + delta + cards.length) % cards.length;
  openZoom(cards[j]);
}}

function drawEmojiCanvas(ctx, text, family, px) {{
  ctx.clearRect(0, 0, px, px);
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, px, px);
  ctx.font = `${{px * 0.85}}px "${{family}}"`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillStyle = '#000';
  ctx.fillText(text, px / 2, px / 2);
}}

function compareCanvases(a, b, threshold) {{
  const w = a.width, h = a.height;
  const da = a.getContext('2d').getImageData(0, 0, w, h).data;
  const db = b.getContext('2d').getImageData(0, 0, w, h).data;
  let diffPx = 0, maxDelta = 0;
  for (let i = 0; i < da.length; i += 4) {{
    const d = Math.max(
      Math.abs(da[i]-db[i]), Math.abs(da[i+1]-db[i+1]),
      Math.abs(da[i+2]-db[i+2]), Math.abs(da[i+3]-db[i+3]));
    maxDelta = Math.max(maxDelta, d);
    if (d > threshold) diffPx++;
  }}
  return {{ diffPx, maxDelta, total: w * h }};
}}

function paintDiffCanvas(out, a, b, threshold) {{
  const w = a.width, h = a.height;
  out.width = w; out.height = h;
  const da = a.getContext('2d').getImageData(0, 0, w, h).data;
  const db = b.getContext('2d').getImageData(0, 0, w, h).data;
  const img = out.getContext('2d').createImageData(w, h);
  for (let i = 0; i < da.length; i += 4) {{
    const d = Math.max(
      Math.abs(da[i]-db[i]), Math.abs(da[i+1]-db[i+1]),
      Math.abs(da[i+2]-db[i+2]), Math.abs(da[i+3]-db[i+3]));
    if (d > threshold) {{
      img.data[i]=255; img.data[i+1]=0; img.data[i+2]=255; img.data[i+3]=255;
    }} else {{
      img.data[i]=img.data[i+1]=img.data[i+2]=0; img.data[i+3]=255;
    }}
  }}
  out.getContext('2d').putImageData(img, 0, 0);
}}

async function runZoomDiff(text, expected) {{
  const px = 128;
  const c0 = $('#canvas-v0'), c1 = $('#canvas-v1'), cd = $('#canvas-diff');
  if (!c0 || !c1 || !cd) return;
  await ensureFonts();
  c0.width = c1.width = px;
  drawEmojiCanvas(c0.getContext('2d'), text, 'Blobmoji COLRv0', px);
  drawEmojiCanvas(c1.getContext('2d'), text, 'Blobmoji COLRv1', px);
  const threshold = 16;
  const stats = compareCanvases(c0, c1, threshold);
  paintDiffCanvas(cd, c0, c1, threshold);
  const rep = $('#diff-report');
  const note = expected ? ' (expected class — gradient/flag)' : '';
  rep.textContent = `Pixels over threshold: ${{stats.diffPx}} / ${{stats.total}}; max channel delta: ${{stats.maxDelta}}${{note}}`;
}}

async function diffVisibleBatch() {{
  await ensureFonts();
  const cards = visibleCards().slice(0, 80);
  const threshold = 16;
  let unexpected = 0;
  const lines = [];
  const px = 64;
  const c0 = document.createElement('canvas');
  const c1 = document.createElement('canvas');
  c0.width = c1.width = px;
  const ctx0 = c0.getContext('2d'), ctx1 = c1.getContext('2d');
  for (const card of cards) {{
    const text = card.dataset.text;
    drawEmojiCanvas(ctx0, text, 'Blobmoji COLRv0', px);
    drawEmojiCanvas(ctx1, text, 'Blobmoji COLRv1', px);
    const stats = compareCanvases(c0, c1, threshold);
    if (stats.diffPx > 0) {{
      const exp = card.dataset.expected === '1';
      if (!exp) unexpected++;
      lines.push(`${{card.dataset.hex}}: ${{stats.diffPx}} px diff${{exp ? ' (expected)' : ''}}`);
    }}
  }}
  const rep = $('#diff-report');
  rep.textContent = `Sampled ${{cards.length}} visible cards. Non-empty diffs: ${{lines.length}}; unexpected: ${{unexpected}}\\n` + lines.slice(0, 40).join('\\n');
  $('#zoom')?.showModal();
}}

function wireUi() {{
  $('#size')?.addEventListener('input', e => {{
    document.documentElement.style.setProperty('--emoji-size', e.target.value + 'px');
  }});
  $('#bg')?.addEventListener('change', e => setBg(e.target.value));
  $('#view')?.addEventListener('change', e => setViewMode(e.target.value));
  $('#filter')?.addEventListener('change', applyFilters);
  $('#search')?.addEventListener('input', applyFilters);
  $('#onion')?.addEventListener('input', e => {{
    document.documentElement.style.setProperty('--onion-opacity', e.target.value);
  }});
  $('#show-svg')?.addEventListener('change', e => {{
    document.body.classList.toggle('hide-svg', !e.target.checked);
    document.body.classList.toggle('show-svg', e.target.checked);
  }});
  $$('.card').forEach(card => {{
    card.addEventListener('click', ev => {{
      if (ev.target.closest('.btn-copy')) return;
      openZoom(card);
    }});
    card.querySelectorAll('.btn-copy').forEach(btn => {{
      btn.addEventListener('click', ev => {{
        ev.stopPropagation();
        const kind = btn.dataset.copy;
        copyText(kind === 'hex' ? card.dataset.hex : card.dataset.text);
      }});
    }});
  }});
  $('#diff-batch')?.addEventListener('click', () => diffVisibleBatch());
  $('#zoom-close')?.addEventListener('click', closeZoom);
  document.addEventListener('keydown', ev => {{
    if (ev.key === '/' && document.activeElement?.tagName !== 'INPUT') {{
      ev.preventDefault();
      $('#search')?.focus();
    }} else if (ev.key === 'Escape') {{
      closeZoom();
    }} else if ($('#zoom')?.open) {{
      if (ev.key === 'j') navZoom(1);
      if (ev.key === 'k') navZoom(-1);
    }}
  }});
  applyFilters();
  ensureFonts();
}}

document.addEventListener('DOMContentLoaded', wireUi);
"""


def write_html(
    output: Path,
    colrv0: Path,
    colrv1: Path,
    title: str,
    include_svg: bool,
) -> None:
    root = _repo_root()
    colrv0 = (root / colrv0).resolve() if not colrv0.is_absolute() else colrv0
    colrv1 = (root / colrv1).resolve() if not colrv1.is_absolute() else colrv1
    output = (root / output).resolve() if not output.is_absolute() else output
    output.parent.mkdir(parents=True, exist_ok=True)

    rows = build_rows(output, colrv0, colrv1)
    font_v0_href = os_relpath(output.parent, colrv0)
    font_v1_href = os_relpath(output.parent, colrv1)

    cards_html = "\n".join(_render_card(row, include_svg) for row in rows)
    coverage_counts = {}
    for row in rows:
        coverage_counts[row.coverage] = coverage_counts.get(row.coverage, 0) + 1

    meta = {
        "generated": datetime.now(timezone.utc).isoformat(),
        "count": len(rows),
        "coverage": coverage_counts,
        "colrv0": font_v0_href,
        "colrv1": font_v1_href,
    }
    meta_json = json.dumps(meta)

    svg_checked = " checked" if include_svg else ""
    body_class = "view-side bg-checker show-svg" if include_svg else "view-side bg-checker hide-svg"

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>{_page_css(font_v0_href, font_v1_href)}</style>
</head>
<body class="{body_class}">
<header class="toolbar" role="toolbar">
  <strong>{html.escape(title)}</strong>
  <label>Size <input type="range" id="size" min="32" max="256" step="32" value="64"></label>
  <label>Background
    <select id="bg">
      <option value="checker" selected>Checker</option>
      <option value="white">White</option>
      <option value="black">Black</option>
      <option value="gray">Gray</option>
    </select>
  </label>
  <label>View
    <select id="view">
      <option value="side" selected>Side by side</option>
      <option value="stacked">Stacked</option>
      <option value="overlay">Overlay (difference)</option>
      <option value="onion">Onion skin</option>
    </select>
  </label>
  <label>Onion α <input type="range" id="onion" min="0" max="1" step="0.05" value="0.5"></label>
  <label>Filter
    <select id="filter">
      <option value="all">All</option>
      <option value="unexpected-only">Unexpected only</option>
      <option value="expected-gradient">Expected gradient</option>
      <option value="expected-flag-softlight">Expected flag soft-light</option>
      <option value="coverage-issue">Coverage issues</option>
      <option value="zwj">ZWJ sequences</option>
      <option value="flags">Flags</option>
      <option value="skintone">Skin tones</option>
      <option value="v0-only">v0-only</option>
      <option value="v1-only">v1-only</option>
    </select>
  </label>
  <label>Search <input type="search" id="search" placeholder="hex, name, or paste emoji"></label>
  <label><input type="checkbox" id="show-svg"{svg_checked}> Source SVG</label>
  <button type="button" id="diff-batch">Diff visible (max 80)</button>
  <span class="status"><span id="visible-count">{len(rows)}</span> visible · <span id="font-status">Loading fonts…</span></span>
</header>
<main class="grid" id="grid">
{cards_html}
</main>
<dialog id="zoom">
  <button type="button" id="zoom-close" style="float:right">Close</button>
  <div class="zoom-meta">
    <div id="zoom-hex"></div>
    <div id="zoom-name"></div>
    <div id="zoom-text"></div>
  </div>
  <div class="zoom-glyphs">
    <div><span class="lbl">COLRv0</span><span class="emo v0" id="zoom-v0"></span></div>
    <div><span class="lbl">COLRv1</span><span class="emo v1" id="zoom-v1"></span></div>
    <div><span class="lbl">SVG</span><img id="zoom-svg" alt="" style="width:128px;height:128px;object-fit:contain"></div>
  </div>
  <div>
    <canvas class="diff-canvas" id="canvas-v0" width="128" height="128"></canvas>
    <canvas class="diff-canvas" id="canvas-v1" width="128" height="128"></canvas>
    <canvas class="diff-canvas" id="canvas-diff" width="128" height="128"></canvas>
  </div>
  <pre id="diff-report"></pre>
</dialog>
<script>{_page_js(meta_json)}</script>
</body>
</html>
"""
    output.write_text(doc, encoding="utf-8")
    print(f"Wrote {output} ({len(rows)} emoji)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("tests/colr_compare.html"),
        help="Output HTML path",
    )
    parser.add_argument(
        "--colrv0",
        type=Path,
        default=Path("fonts/Noto-COLRv0.ttf"),
    )
    parser.add_argument(
        "--colrv1",
        type=Path,
        default=Path("fonts/Noto-COLRv1.ttf"),
    )
    parser.add_argument("--title", default="Blobmoji COLRv0 vs COLRv1")
    parser.add_argument(
        "--include-svg",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Include source SVG column",
    )
    args = parser.parse_args()
    write_html(
        args.output,
        args.colrv0,
        args.colrv1,
        args.title,
        args.include_svg,
    )


if __name__ == "__main__":
    main()