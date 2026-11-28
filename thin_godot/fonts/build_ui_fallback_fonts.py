"""Build the small fallback fonts bundled in thin_godot/fonts.

Godot's built-in UI font (Open Sans SemiBold) has no arrows, dingbats or
emoji, and the web export has no system fonts to fall back on, so those
glyphs showed up blank. This script subsets OFL Noto fonts to symbol
blocks only. Requires: pip install fonttools brotli

  python build_ui_fallback_fonts.py <dir with the source fonts> <out dir>

Sources (SIL OFL 1.1):
  NotoSansSymbols2-Regular.ttf, NotoSansMath-Regular.ttf  (github.com/notofonts)
  NotoEmoji[wght].ttf                                      (github.com/google/fonts, ofl/notoemoji)
"""
import os
import sys

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

SYMBOL_RANGES = [
    (0x2000, 0x206F),  # general punctuation the UI font lacks
    (0x2190, 0x21FF),  # arrows
    (0x2200, 0x22FF),  # math operators
    (0x2300, 0x23FF),  # misc technical
    (0x2460, 0x24FF),  # enclosed alphanumerics
    (0x2500, 0x259F),  # box drawing, blocks
    (0x25A0, 0x25FF),  # geometric shapes
    (0x2600, 0x27BF),  # misc symbols, dingbats
    (0x27F0, 0x27FF), (0x2900, 0x297F), (0x2B00, 0x2BFF),  # more arrows
]
EMOJI_RANGES = [
    (0x00A9, 0x00A9), (0x00AE, 0x00AE), (0x203C, 0x203C), (0x2049, 0x2049),
    (0x2122, 0x2122), (0x2139, 0x2139), (0x2194, 0x21AA), (0x231A, 0x23FF),
    (0x24C2, 0x24C2), (0x25AA, 0x25FE), (0x2600, 0x27BF), (0x2934, 0x2935),
    (0x2B05, 0x2B55), (0x3030, 0x303D), (0x3297, 0x3299),
    (0x20E3, 0x20E3), (0xFE0F, 0xFE0F),  # keycap, VS16
]
# The full emoji planes would add ~400 KB, so only a curated set of
# UI and fantasy-game emoji is kept. Add more here when the UI needs them.
EMOJI_EXTRA = (
    "🔄🔁🔃🎉💀💾📁📂📊📝🗑🔒🔓🔑🗝🗡🛡🏹🧪🧠🎨🎲🎮🏆👁👀👋👍👎💡💬💰💎🔥🔍🔎"
    "🔔🔊🔇📌📎📜📖📚🕯🚪🪜🧭🗺🌙🌟🙂😀😄😅😉😊😢😮🤔👑🐉🧙👻🕷🐍🦇💧🌊🪨🍷"
    "🧩🛠🔨🪓🧱💥🎯🚀🏰💣🎁🪙🧪🌲🌳🍄🦴🕸🐀🐺🧟🧛👹🗿🏺⚱"
)
# Codepoints that should render as an existing glyph of the same font.
ALIASES = {0x2011: 0x002D}  # non-breaking hyphen -> hyphen-minus (LLM text uses it)


def cps(ranges):
    return [c for a, b in ranges for c in range(a, b + 1)]


def make_subset(font, unicodes, out_path):
    opts = subset.Options()
    opts.flavor = "woff2"
    opts.layout_features = ["*"]
    opts.name_IDs = ["*"]
    opts.notdef_outline = True
    opts.drop_tables += ["DSIG", "MATH"]
    s = subset.Subsetter(opts)
    s.populate(unicodes=unicodes)
    s.subset(font)
    cmap = font.getBestCmap()
    for alias, target in ALIASES.items():
        if alias not in cmap and target in cmap:
            for t in font["cmap"].tables:
                if t.isUnicode():
                    t.cmap[alias] = cmap[target]
    font.flavor = "woff2"
    font.save(out_path)


def main(src, out):
    os.makedirs(out, exist_ok=True)
    # Math first: it has the arrows and operators; Symbols 2 adds shapes and dingbats.
    math = TTFont(os.path.join(src, "NotoSansMath-Regular.ttf"))
    make_subset(math, cps(SYMBOL_RANGES) + list(ALIASES.values()), os.path.join(out, "NotoSansMath-UISubset.woff2"))
    sym = TTFont(os.path.join(src, "NotoSansSymbols2-Regular.ttf"))
    taken = set(TTFont(os.path.join(out, "NotoSansMath-UISubset.woff2")).getBestCmap())
    make_subset(sym, [c for c in cps(SYMBOL_RANGES) if c not in taken], os.path.join(out, "NotoSansSymbols2-UISubset.woff2"))
    emoji = TTFont(os.path.join(src, "NotoEmoji[wght].ttf"))
    emoji = instancer.instantiateVariableFont(emoji, {"wght": 500})
    make_subset(emoji, cps(EMOJI_RANGES) + [ord(c) for c in EMOJI_EXTRA], os.path.join(out, "NotoEmoji-UISubset.woff2"))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
