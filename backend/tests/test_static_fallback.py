"""The reply Twilio keeps for when the app does not answer at all."""

from xml.etree import ElementTree

from app.config import REPO_ROOT

FALLBACK = REPO_ROOT / "deploy" / "twilio" / "unavailable.xml"


def test_the_static_fallback_says_sorry_and_hangs_up() -> None:
    root = ElementTree.parse(FALLBACK).getroot()  # noqa: S314 - our own file
    assert root.tag == "Response"
    assert [child.tag for child in root] == ["Say", "Hangup"]
    assert "call back" in (root[0].text or "")


def test_the_static_fallback_needs_nothing_of_ours() -> None:
    text = FALLBACK.read_text()
    for part in ("http", "<Redirect", "<Connect", "<Gather", "<Record", "<Dial"):
        assert part not in text
