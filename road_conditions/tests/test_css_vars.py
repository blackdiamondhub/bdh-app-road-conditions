"""Every ``var(--x)`` in the app's CSS names a custom property the page actually defines.

A fallback doesn't count: ``var(--muted, #555)`` with no ``--muted`` anywhere drew
the admin hint in #555 on the dark page (about 2.3:1). Each stylesheet is checked
against what its page loads: its own definitions plus the SDK template and CSS
the page extends.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
STATIC = PKG / "static" / "road_conditions"
TEMPLATES = PKG / "templates" / "road_conditions"
DEFINE = re.compile(r"(--[A-Za-z0-9_-]+)\s*:")
USE = re.compile(r"var\(\s*(--[A-Za-z0-9_-]+)")


def _sdk(*parts):
    import bdh_sdk

    return Path(bdh_sdk.__file__).resolve().parent.joinpath("runtime", *parts)


# stylesheet → the SDK files its page brings in (page.html extends base.html; settings.html
# extends hub_settings/_layout.html, which defines the Settings palette inline).
PAGES = {
    "road.css": [("templates", "base.html"), ("static", "bdh", "base.css")],
    "settings.css": [("templates", "hub_settings", "_layout.html"), ("static", "bdh", "base.css")],
}


def _read(p):
    return p.read_text(encoding="utf-8") if p.exists() else ""


def undefined(css_text, context_texts):
    defined = set(DEFINE.findall(css_text))
    for t in context_texts:
        defined |= set(DEFINE.findall(t))
    return sorted(set(USE.findall(css_text)) - defined)


class CssVarTests(unittest.TestCase):
    def test_every_stylesheet_is_mapped_to_its_page(self):
        self.assertEqual(sorted(p.name for p in STATIC.glob("*.css")), sorted(PAGES))

    def test_no_var_refers_to_an_undefined_property(self):
        for name, ctx in PAGES.items():
            context = [_read(_sdk(*c)) for c in ctx]
            self.assertTrue(any(context), f"{name}: SDK page files not found")
            self.assertEqual(undefined(_read(STATIC / name), context), [], name)

    def test_template_inline_styles_too(self):
        page = {"page.html": "road.css", "settings.html": "settings.css"}
        for tpl, css in page.items():
            context = [_read(STATIC / css)] + [_read(_sdk(*c)) for c in PAGES[css]]
            self.assertEqual(undefined(_read(TEMPLATES / tpl), context), [], tpl)

    def test_the_check_catches_a_fallback_to_a_missing_property(self):
        self.assertEqual(undefined(".a { color: var(--muted, #555); } .b { --dim: #8fa3bd; color: var(--dim); }",
                                   []), ["--muted"])


if __name__ == "__main__":
    unittest.main()
