"""How often each release's bundle was downloaded, from GitHub's public release data.

    python scripts/download_counts.py

These are aggregate download counts that GitHub keeps for every release file. They count downloads,
not people: one person may download several times, and a download says nothing about whether
Winsight is installed or used. Winsight itself sends no telemetry; see docs/privacy.md.
"""

from __future__ import annotations

import json
import urllib.request

API = "https://api.github.com/repos/hegdeadithyak/winsight-mcp/releases?per_page=100"


def main() -> None:
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        releases = json.load(resp)
    total = 0
    for rel in releases:
        for asset in rel.get("assets", []):
            if asset["name"].endswith(".mcpb"):
                total += asset["download_count"]
                print(f"{rel['tag_name']:>10}  {asset['download_count']:>7}  {asset['name']}")
    print(f"{'total':>10}  {total:>7}  bundle downloads (not users)")


if __name__ == "__main__":
    main()
