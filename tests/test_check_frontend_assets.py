from __future__ import annotations

from scripts import check_frontend_assets as frontend


def test_css_tokens_accept_semantic_tokens_fallbacks_and_non_code_hex() -> None:
    stylesheets = {
        "/assets/base.css": (
            ":root { --ink: #131c1a; --surface: #ffffff; --shadow: 0 2px 8px #0002; }\n"
            ':root[data-theme="dark"] { --ink: #e5e8ee; --surface: #1e2127; }\n'
            "/* comment #ff00ff is ignored */\n"
        ),
        "/assets/view.css": (
            ".panel { color: var(--ink); background: var(--surface); "
            "box-shadow: var(--shadow); }\n"
            ".grid { width: var(--cell-width, 320px); }\n"
            ".icon { background-image: url('/assets/icon.svg#mark'); }\n"
            ".note::before { content: '#123456'; }\n"
            "a:not(#abc) { width: var(\n  --opt-multiline,\n  12px\n); }\n"
        ),
    }

    assert frontend.check_css_tokens(stylesheets) == []


def test_css_tokens_reject_raw_hex_and_undefined_vars() -> None:
    stylesheets = {
        "/assets/base.css": ":root { --ink: #131c1a; }\n",
        "/assets/view.css": (
            ".bad-bg { background: #fafbfb; color: var(--ink); }\n"
            ".bad-shadow { box-shadow: 0 4px 16px #0002; }\n"
            ".bad-var { color: var(--missing-token); }\n"
            ".bad-multi {\n"
            "  background: linear-gradient(\n"
            "    90deg,\n"
            "    #fff,\n"
            "    var(\n"
            "      --missing-multiline\n"
            "    )\n"
            "  );\n"
            "}\n"
        ),
    }

    assert frontend.check_css_tokens(stylesheets) == [
        "/assets/view.css:1: raw hex color #fafbfb "
        "outside a semantic CSS token definition",
        "/assets/view.css:2: raw hex color #0002 "
        "outside a semantic CSS token definition",
        "/assets/view.css:3: undefined CSS token --missing-token",
        "/assets/view.css:7: raw hex color #fff "
        "outside a semantic CSS token definition",
        "/assets/view.css:8: undefined CSS token --missing-multiline",
    ]


def test_css_tokens_reject_raw_type_radius_and_layout_widths() -> None:
    stylesheets = {
        "/assets/view.css": (
            ":root { --label-size: 0.8125rem; --radius-sm: 6px; }\n"
            ".ok { font: inherit; font-size: var(--label-size); "
            "border-radius: 0 var(--radius-sm) 50% 999px; }\n"
            "@media (max-width: 880px) { .ok { border-radius: 0; } }\n"
            ".bad { font-size: 13px; }\n"
            ".bad { font: 600 .8rem/1.2 serif; }\n"
            ".bad { border-top-left-radius: 7px; }\n"
            "@media (max-width: 835px) { .ok { border-radius: 0; } }\n"
        ),
    }

    assert frontend.check_css_tokens(stylesheets) == [
        "/assets/view.css:4: raw font-size 13px; use a CSS token",
        "/assets/view.css:5: raw font .8rem; use a CSS token",
        "/assets/view.css:5: raw font 1.2; use a CSS token",
        "/assets/view.css:5: raw font 600; use a CSS token",
        "/assets/view.css:6: raw border-top-left-radius 7px; use a CSS token",
        "/assets/view.css:7: layout width 835px "
        "is not one of 700px, 880px, 960px, 1100px",
    ]
