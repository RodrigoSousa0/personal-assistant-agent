"""The pure parts of the real-phone end-to-end script (`scripts/phone_e2e.py`): no phone needed."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "phone_e2e.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("phone_e2e", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


e2e = load()

SECRET = "A" * 43
LINK = f"http://192.168.1.20:48767/pair#c=ABC123&s={SECRET}"

DUMP = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="" content-desc="" class="android.widget.FrameLayout" bounds="[0,0][1080,2340]">
    <node text="Pair" content-desc="" class="android.widget.Button" bounds="[40,900][1040,1020]"/>
    <node text="" content-desc="Message John" class="android.widget.EditText"
          bounds="[40,1500][1040,1620]"/>
    <node text="Hidden" content-desc="" class="android.view.View" bounds="[0,0][0,0]"/>
    <node text="Broken" content-desc="" class="android.view.View" bounds="oops"/>
  </node>
</hierarchy>"""


def test_redaction_hides_the_pairing_fragment_and_known_secrets() -> None:
    shown = e2e.redact(f"opened {LINK} and token tok_123456789", ("tok_123456789",))
    assert SECRET not in shown and "ABC123" not in shown and "tok_123456789" not in shown
    assert "http://192.168.1.20:48767/pair#<redacted>" in shown
    assert e2e.redact("c=ABC123&s=" + SECRET) == "c=<redacted>&s=<redacted>"
    assert e2e.redact("plain text") == "plain text"


def test_the_dump_parser_keeps_only_nodes_with_a_usable_box() -> None:
    nodes = e2e.parse_dump(DUMP)
    assert [n.cls.rsplit(".", 1)[-1] for n in nodes] == ["FrameLayout", "Button", "EditText"]
    assert e2e.find_node(nodes, name="pair").center == (540, 960)
    assert e2e.find_node(nodes, name="message john").center == (540, 1560)
    assert e2e.find_node(nodes, edit=True).center == (540, 1560)
    assert e2e.find_node(nodes, name="Hidden") is None


def test_a_report_fails_on_any_failed_step_and_never_prints_a_secret(tmp_path: Path) -> None:
    ok = e2e.Report([e2e.Step("a", "PASS"), e2e.Step("b", "SKIP", "needs DevTools")])
    assert not ok.failed and ok.render().endswith("RESULT: PASS")
    bad = e2e.Report(
        [
            e2e.Step("a", "PASS", shot=tmp_path / "01-a.png"),
            e2e.Step("b", "FAIL", f"got {LINK} and tok_abcdef123"),
        ],
        secrets=("tok_abcdef123",),
    )
    text = bad.render()
    assert bad.failed and text.endswith("RESULT: FAIL")
    assert str(tmp_path / "01-a.png") in text
    assert SECRET not in text and "tok_abcdef123" not in text and "ABC123" not in text


class FakeAdb(e2e.Adb):
    """Answers the adb calls the uiautomator fallback makes and records the taps."""

    def __init__(self) -> None:  # no real adb binary: nothing to set up
        self.taps: list[str] = []

    def run(self, *args: str, timeout: float = 30) -> bytes:
        if args[0] == "exec-out":
            return DUMP.encode()
        if args[0] == "shell" and args[1].startswith("input tap"):
            self.taps.append(args[1])
        return b""


def test_the_uiautomator_fallback_taps_the_centre_of_the_named_button() -> None:
    adb = FakeAdb()
    e2e.Uia(adb, None)._tap(e2e.PAIR)
    assert adb.taps == ["input tap 540 960"]
