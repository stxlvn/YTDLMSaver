"""requirements.txt: pins that pip accepts but that do not work together."""
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"


def _pinned() -> dict[str, Version]:
    lines = (line.split("#")[0].strip() for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines())
    requirements = [Requirement(line) for line in lines if line]
    return {r.name.lower(): Version(next(iter(r.specifier)).version) for r in requirements}


def test_yt_dlp_ejs_is_the_version_yt_dlp_asks_for():
    """yt-dlp names its yt-dlp-ejs only in an optional extra, so pip installs any
    pair without a word, and YouTube downloads break with a wrong one."""
    pinned = _pinned()
    installed = Version(metadata.version("yt-dlp"))
    assert installed == pinned["yt-dlp"], "install requirements.txt before running the tests"

    wanted = [
        requirement
        for requirement in map(Requirement, metadata.requires("yt-dlp") or [])
        if requirement.name == "yt-dlp-ejs" and requirement.marker and requirement.marker.evaluate({"extra": "default"})
    ]
    assert wanted, "yt-dlp no longer lists yt-dlp-ejs in its 'default' extra: update this test"
    for requirement in wanted:
        assert requirement.specifier.contains(pinned["yt-dlp-ejs"]), (
            f"yt-dlp {installed} needs yt-dlp-ejs{requirement.specifier}, "
            f"requirements.txt has {pinned['yt-dlp-ejs']}: update them together"
        )
