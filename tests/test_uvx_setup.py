"""The one-command (uvx) setup: generated client configs, and the install guide kept in step with them."""

from pathlib import Path

from winsight import __version__, doctor

ROOT = Path(__file__).resolve().parents[1]


def install_guide() -> str:
    # The internal tree keeps public docs under docs/public; the public tree has them at the root.
    for path in (ROOT / "docs/public/INSTALL.md", ROOT / "INSTALL.md"):
        if path.exists():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError("INSTALL.md")


def test_launcher_is_one_plain_argument_pinned_to_this_release():
    command, args = doctor.uvx_launch()
    assert command == "uvx"
    assert args == [f"git+{doctor.REPO}@v{__version__}"]
    assert not any(a.startswith("-") for a in args)  # no client CLI can mistake it for its own option


def test_every_client_config_uses_the_launcher():
    out = {c: doctor.config(c, uvx=True) for c in doctor._clients("uvx", ["x"])}
    source = doctor.uvx_launch()[1][0]
    assert all(source in text for name, text in out.items()), "a client config lost the launcher"
    assert "startup_timeout_sec = 120" in out["codex"]  # the first start downloads and builds


def test_install_guide_shows_the_same_commands_as_the_helper():
    guide = install_guide()
    for client in ("claude-code", "gemini"):
        command = doctor.config(client, uvx=True).strip().splitlines()[-1]
        assert command in guide, f"INSTALL.md is out of date for {client}: {command}"
    assert f"v{__version__}" in guide


def test_local_install_config_still_points_at_the_executable(monkeypatch):
    monkeypatch.setattr(doctor, "server_exe", lambda: r"C:\envs\winsight\Scripts\winsight.exe")
    assert "C:/envs/winsight/Scripts/winsight.exe" in doctor.config("claude-code")
    assert "uvx" not in doctor.config("codex")
