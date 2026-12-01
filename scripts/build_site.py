"""Build the Winsight documentation website from the repository's Markdown.

    pip install markdown
    python scripts/build_site.py            # writes _site/
    python scripts/build_site.py --out DIR

Pages keep the repository's layout (docs/design/03-observing.md becomes docs/design/03-observing.html) and a
README becomes the folder's index.html, so links between documents keep working. Links to files that are not
pages (source code, the license) point to the file on GitHub. Headings get GitHub's anchor ids, so existing
`#section` links resolve. Mermaid diagrams are drawn in the browser.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/hegdeadithyak/winsight-mcp"
SITE = "https://hegdeadithyak.github.io/winsight-mcp/"
MERMAID = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.esm.min.mjs"

# Navigation: (section, [(title, source path)]). Every page of the site is listed here.
NAV = [
    ("Start", [("Overview", "README.md"), ("Install", "INSTALL.md"), ("Usage", "docs/usage.md")]),
    (
        "System design",
        [
            ("Design guide", "docs/design/README.md"),
            ("1. The problem", "docs/design/01-the-problem.md"),
            ("2. Architecture", "docs/design/02-architecture.md"),
            ("3. Observing apps", "docs/design/03-observing.md"),
            ("4. Acting and verifying", "docs/design/04-acting-and-verifying.md"),
            ("5. Learning", "docs/design/05-learning.md"),
            ("6. Safety and trust", "docs/design/06-safety.md"),
            ("7. By design, not hardcoding", "docs/design/07-by-design-not-hardcoding.md"),
            ("8. Tradeoffs and evidence", "docs/design/08-tradeoffs-and-evidence.md"),
        ],
    ),
    (
        "Reference",
        [
            ("Architecture summary", "docs/architecture.md"),
            ("Benchmarks", "docs/benchmarks.md"),
            ("Privacy", "docs/privacy.md"),
            ("Contributing", "CONTRIBUTING.md"),
        ],
    ),
]
PAGES = [src for _, items in NAV for _, src in items]


def out_path(src: str) -> str:
    """Where a source page is published: README.md becomes index.html, other .md files become .html."""
    p = Path(src)
    return str(p.with_name("index.html") if p.name == "README.md" else p.with_suffix(".html")).replace(
        "\\", "/"
    )


def slug(text: str) -> str:
    """GitHub's heading anchor: lower case, punctuation dropped (except - and _), spaces as hyphens."""
    text = re.sub(r"<[^>]+>", "", html.unescape(text)).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def rewrite_link(href: str, src: str) -> str:
    """Point a Markdown link at the right place on the site, or on GitHub for files that aren't pages."""
    if re.match(r"[a-z][a-z0-9+.-]*:", href) or href.startswith(("#", "//")):
        return href
    path, _, frag = href.partition("#")
    target = (Path(src).parent / path).as_posix() if path else src
    parts: list[str] = []
    for part in target.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    target = "/".join(parts)
    anchor = f"#{frag}" if frag else ""
    if target in PAGES:
        here = Path(out_path(src)).parent
        rel = Path(out_path(target))
        up = "../" * len(here.parts) if str(here) != "." else ""
        return f"{up}{rel.as_posix()}{anchor}"
    kind = "tree" if (ROOT / target).is_dir() else "blob"
    return f"{REPO}/{kind}/main/{target}{anchor}"


def render(src: str) -> tuple[str, str]:
    """A page's title and its HTML body."""
    text = (ROOT / src).read_text(encoding="utf-8")
    title_match = re.search(r"^#\s+(.+)$", text, re.M)
    title = title_match.group(1).strip() if title_match else Path(src).stem
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "toc"],
        extension_configs={"toc": {"slugify": lambda value, _sep: slug(value)}},
    )
    body = md.convert(text)
    # Mermaid blocks become <pre class="mermaid"> with their source unescaped, for mermaid.js to draw.
    body = re.sub(
        r'<pre><code class="language-mermaid">(.*?)</code></pre>',
        lambda m: f'<pre class="mermaid">{m.group(1)}</pre>',
        body,
        flags=re.S,
    )
    body = re.sub(
        r'href="([^"]+)"',
        lambda m: f'href="{html.escape(rewrite_link(html.unescape(m.group(1)), src))}"',
        body,
    )
    body = re.sub(r'src="(?!https?:)([^"]+)"', lambda m: f'src="{rewrite_link(m.group(1), src)}"', body)
    return title, body


def nav_html(current: str) -> str:
    here = Path(out_path(current)).parent
    up = "../" * len(here.parts) if str(here) != "." else ""
    out = []
    for section, items in NAV:
        out.append(f"<p class='nav-section'>{html.escape(section)}</p><ul>")
        for name, src in items:
            cls = " class='current' aria-current='page'" if src == current else ""
            out.append(f"<li><a href='{up}{out_path(src)}'{cls}>{html.escape(name)}</a></li>")
        out.append("</ul>")
    return "\n".join(out)


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{canonical}">
<meta name="robots" content="index, follow">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="Winsight">
<meta property="og:title" content="{page_title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{canonical}">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="{page_title}">
<meta name="twitter:description" content="{description}">
<script type="application/ld+json">{jsonld}</script>
<style>
:root {{ --bg:#ffffff; --fg:#1f2328; --muted:#59636e; --line:#d1d9e0; --soft:#f6f8fa; --link:#0969da; --accent:#0969da; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#0d1117; --fg:#e6edf3; --muted:#9198a1; --line:#30363d; --soft:#161b22; --link:#4493f8; --accent:#4493f8; }} }}
* {{ box-sizing: border-box; }}
html {{ scroll-padding-top: 16px; }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:16px/1.6 -apple-system, "Segoe UI", system-ui, sans-serif; }}
a {{ color:var(--link); text-decoration:none; }} a:hover {{ text-decoration:underline; }}
.layout {{ display:flex; max-width:1200px; margin:0 auto; }}
nav {{ width:260px; flex:none; padding:24px 16px; border-right:1px solid var(--line); position:sticky; top:0; height:100vh; overflow:auto; font-size:14px; }}
nav .brand {{ font-weight:700; font-size:18px; color:var(--fg); display:block; margin-bottom:16px; }}
nav .nav-section {{ text-transform:uppercase; letter-spacing:.06em; font-size:12px; color:var(--muted); margin:20px 0 6px; }}
nav ul {{ list-style:none; margin:0; padding:0; }}
nav li a {{ display:block; padding:4px 8px; border-radius:6px; color:var(--fg); }}
nav li a.current {{ background:var(--soft); color:var(--accent); font-weight:600; }}
main {{ flex:1; min-width:0; padding:32px 40px 64px; }}
main h1 {{ font-size:32px; margin-top:0; border-bottom:1px solid var(--line); padding-bottom:8px; }}
main h2 {{ border-bottom:1px solid var(--line); padding-bottom:6px; margin-top:36px; }}
table {{ border-collapse:collapse; display:block; overflow-x:auto; margin:16px 0; }}
th, td {{ border:1px solid var(--line); padding:6px 12px; vertical-align:top; text-align:left; }}
th {{ background:var(--soft); }}
code {{ font:13px/1.5 ui-monospace, "Cascadia Code", Consolas, monospace; background:var(--soft); padding:2px 5px; border-radius:5px; }}
pre {{ background:var(--soft); padding:14px 16px; border-radius:8px; overflow-x:auto; }}
pre code {{ padding:0; background:none; }}
pre.mermaid {{ background:none; text-align:center; }}
blockquote {{ margin:0; padding:0 14px; color:var(--muted); border-left:4px solid var(--line); }}
img {{ max-width:100%; }}
footer {{ margin-top:48px; padding-top:16px; border-top:1px solid var(--line); color:var(--muted); font-size:14px; }}
@media (max-width: 800px) {{
  .layout {{ display:block; }}
  nav {{ position:static; width:auto; height:auto; border-right:none; border-bottom:1px solid var(--line); padding:16px; }}
  main {{ padding:20px 16px 48px; }}
}}
</style>
</head>
<body>
<div class="layout">
<nav aria-label="Documentation">
<a class="brand" href="{root}index.html">Winsight</a>
{nav}
<p class="nav-section">Project</p>
<ul><li><a href="{repo}">GitHub repository</a></li><li><a href="{repo}/releases">Releases</a></li></ul>
</nav>
<main>
{body}
<footer>Winsight is MIT licensed. <a href="{repo}/blob/main/{src}">View this page's source on GitHub</a>.</footer>
</main>
</div>
<script type="module">
import mermaid from "{mermaid}";
const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
mermaid.initialize({{ startOnLoad: true, theme: dark ? "dark" : "default", securityLevel: "strict" }});
</script>
</body>
</html>
"""


# ----- search engines and link previews ---------------------------------------------------------------

HOME_TITLE = "Winsight: Windows desktop automation MCP server for AI agents"
HOME_DESCRIPTION = (
    "Free, open-source MCP server that lets AI agents like Claude and Codex operate Windows apps through "
    "UI Automation instead of screenshots."
)


def canonical(src: str) -> str:
    """The page's one public address. A folder's index is addressed as the folder."""
    path = out_path(src)
    return SITE + (path[: -len("index.html")] if path.endswith("index.html") else path)


def description(body: str, limit: int = 158) -> str:
    """A search-result description: the page's first real paragraph, cut at a word boundary."""
    for para in re.findall(r"<p>(.*?)</p>", body, re.S):
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", para)).split())
        if len(text) >= 60:
            if len(text) > limit:
                text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
            return text
    return HOME_DESCRIPTION


def page_title(title: str, src: str) -> str:
    """Unique, descriptive titles: what the page is, then what Winsight is."""
    if src == "README.md":
        return HOME_TITLE
    return f"{title} · Winsight, Windows MCP server"


def structured_data(src: str, title: str, desc: str, version: str) -> str:
    """schema.org data: the app itself on the home page, a technical article elsewhere."""
    if src == "README.md":
        data = {
            "@context": "https://schema.org",
            "@type": "SoftwareApplication",
            "name": "Winsight",
            "description": HOME_DESCRIPTION,
            "applicationCategory": "DeveloperApplication",
            "operatingSystem": "Windows 10, Windows 11",
            "softwareVersion": version,
            "license": "https://opensource.org/licenses/MIT",
            "url": SITE,
            "codeRepository": REPO,
            "downloadUrl": f"{REPO}/releases",
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
            "author": {
                "@type": "Person",
                "name": "Adithya Hegde Kota",
                "url": "https://github.com/hegdeadithyak",
            },
        }
    else:
        data = {
            "@context": "https://schema.org",
            "@type": "TechArticle",
            "headline": title,
            "description": desc,
            "url": canonical(src),
            "isPartOf": {"@type": "WebSite", "name": "Winsight", "url": SITE},
            "about": {"@type": "SoftwareApplication", "name": "Winsight", "url": SITE},
        }
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def last_modified(src: str) -> str:
    """When a page's source last changed, from git; today's date if git can't say."""
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%cs", "--", src],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.CalledProcessError):
        pass
    return date.today().isoformat()


def sitemap() -> str:
    urls = "\n".join(
        f"  <url><loc>{canonical(src)}</loc><lastmod>{last_modified(src)}</lastmod></url>" for src in PAGES
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}\n</urlset>\n'


def version() -> str:
    match = re.search(
        r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M
    )
    return match.group(1) if match else ""


def build(out: Path) -> int:
    if out.exists():
        shutil.rmtree(out)
    ver = version()
    for src in PAGES:
        title, body = render(src)
        desc = HOME_DESCRIPTION if src == "README.md" else description(body)
        dest = out / out_path(src)
        dest.parent.mkdir(parents=True, exist_ok=True)
        here = Path(out_path(src)).parent
        root = "../" * len(here.parts) if str(here) != "." else ""
        full_title = page_title(title, src)
        dest.write_text(
            PAGE.format(
                page_title=html.escape(full_title),
                description=html.escape(desc),
                canonical=canonical(src),
                og_type="website" if src == "README.md" else "article",
                jsonld=structured_data(src, title, desc, ver),
                root=root,
                nav=nav_html(src),
                body=body,
                repo=REPO,
                src=src,
                mermaid=MERMAID,
            ),
            encoding="utf-8",
        )
    (out / ".nojekyll").write_text("", encoding="utf-8")  # serve the files as they are
    (out / "sitemap.xml").write_text(sitemap(), encoding="utf-8")
    (out / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {SITE}sitemap.xml\n", encoding="utf-8"
    )
    return len(PAGES)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "_site")
    args = parser.parse_args()
    print(f"built {build(args.out)} pages into {args.out}")
