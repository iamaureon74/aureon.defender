"""The Nocturne dashboard: five tabs plus Settings, bundled fonts, the pond behind the app, one interface look."""
import re
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
from aureon_defender import agent  # noqa: E402

UI = Path(agent.__file__).parent / "ui"
HTML = (UI / "index.html").read_text(encoding="utf-8")


class NocturneDashboard(unittest.TestCase):
    def test_five_tabs_and_settings_cover_every_page(self):
        tabs = re.findall(r'\["(home|activity|privacy|devices|vault|settings)","[A-Za-z]+","([a-z]+)",\[', HTML)
        self.assertEqual([t for t, _ in tabs], ["home", "activity", "privacy", "devices", "vault", "settings"])
        block = HTML[HTML.index("const TABS="):HTML.index("const NAV=TABS")]
        listed = set(re.findall(r'\["([a-z]+)","[^"]+"\]', block))
        pages = set(re.findall(r'class="page[^"]*" id="p-([a-z]+)"', HTML))
        self.assertEqual(listed, pages, "every page belongs to exactly one tab")

    def test_fonts_are_bundled_and_served_from_a_fixed_list(self):
        self.assertEqual(set(agent.UI_FONTS), {"/fonts/fraunces.woff2", "/fonts/inter.woff2", "/fonts/plex-mono.woff2"})
        for name in agent.UI_FONTS.values():
            self.assertTrue((UI / "fonts" / name).read_bytes().startswith(b"wOF2"), name)
        for lic in ("Fraunces", "Inter", "IBMPlexMono"):
            self.assertIn("SIL Open Font License", (UI / "fonts" / f"LICENSE-{lic}.txt").read_text(encoding="utf-8"))

    def test_the_pond_is_the_app_background(self):
        self.assertTrue((Path(agent.__file__).parent / "assets" / "nocturne.jpg").is_file())
        self.assertIn("url(/nocturne.jpg)", HTML)
        self.assertNotIn("data-ui-palette", HTML)

    def test_interface_accepts_nocturne(self):
        src = Path(agent.__file__).read_text(encoding="utf-8")
        self.assertIn('("nocturne","signal","frost","studio")', src)
        self.assertIn('("system","ivory","lime","precision")', src)


if __name__ == "__main__":
    unittest.main()
