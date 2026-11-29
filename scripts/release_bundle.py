"""Build the MCPB bundle for a release and point server.json at it.

    python scripts/release_bundle.py            # check versions, pack, hash, update server.json
    python scripts/release_bundle.py --check    # only check that the versions agree

The version lives in four files: pyproject.toml (the Python package), src/winsight/__init__.py (what the
server reports to clients), manifest.json (the bundle) and server.json (the MCP Registry entry). They must
agree, or a client could install a bundle whose
registry entry describes another version. Packing needs the mcpb CLI (npm install -g @anthropic-ai/mcpb).

Output: dist/winsight-mcp-<version>.mcpb, and server.json with that release's download URL and the
bundle's SHA-256, which clients check before installing.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import tomllib  # Python 3.11+; releases are built with a newer Python than the 3.10 the server needs
except ModuleNotFoundError:
    sys.exit("release_bundle.py needs Python 3.11 or newer (for tomllib).")

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/hegdeadithyak/winsight-mcp"


def versions() -> dict[str, str]:
    """The version each file declares."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    init = (ROOT / "src/winsight/__init__.py").read_text(encoding="utf-8")
    reported = re.search(r'__version__\s*=\s*"([^"]+)"', init)
    found = {
        "pyproject.toml": pyproject["project"]["version"],
        "src/winsight/__init__.py (what the server reports)": reported.group(1) if reported else "missing",
        "manifest.json": manifest["version"],
        "server.json": server["version"],
    }
    for i, pkg in enumerate(server.get("packages", [])):
        if "version" in pkg:
            found[f"server.json packages[{i}]"] = pkg["version"]
    return found


def check() -> str:
    """The one version all files agree on; exits with a message if they don't."""
    found = versions()
    if len(set(found.values())) != 1:
        lines = "\n".join(f"  {where}: {v}" for where, v in found.items())
        sys.exit(f"version mismatch, set the same version everywhere:\n{lines}")
    return next(iter(found.values()))


def pack(version: str) -> Path:
    """Validate the manifest and pack the bundle into dist/."""
    mcpb = shutil.which("mcpb")
    if mcpb is None:
        sys.exit("mcpb not found: npm install -g @anthropic-ai/mcpb")
    out = ROOT / "dist" / f"winsight-mcp-{version}.mcpb"
    out.parent.mkdir(exist_ok=True)
    subprocess.run([mcpb, "validate", str(ROOT / "manifest.json")], check=True)
    subprocess.run([mcpb, "pack", str(ROOT), str(out)], check=True)
    return out


def point_server_json(version: str, bundle: Path) -> str:
    """Write the release URL and the bundle's hash into server.json. Returns the hash."""
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    path = ROOT / "server.json"
    server = json.loads(path.read_text(encoding="utf-8"))
    for pkg in server["packages"]:
        if pkg["registryType"] == "mcpb":
            pkg["identifier"] = f"{REPO}/releases/download/v{version}/{bundle.name}"
            pkg["fileSha256"] = digest
    path.write_text(json.dumps(server, indent=2) + "\n", encoding="utf-8")
    return digest


def main() -> None:
    version = check()
    if "--check" in sys.argv:
        print(f"versions agree: {version}")
        return
    bundle = pack(version)
    digest = point_server_json(version, bundle)
    print(f"bundle: {bundle.relative_to(ROOT)}\nsha256: {digest}\nserver.json updated for v{version}")


if __name__ == "__main__":
    main()
