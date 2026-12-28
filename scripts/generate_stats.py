#!/usr/bin/env python3
"""Generate dark-themed GitHub Stats & Top Languages SVGs directly from GitHub API.

Uses only Python standard library + built-in GITHUB_TOKEN inside GitHub Actions.
Zero third-party Vercel services, zero hardcoded metrics.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LANG_COLORS: dict[str, str] = {
    "Python": "#3572A5",
    "Jupyter Notebook": "#DA5B0B",
    "HTML": "#e34c26",
    "CSS": "#663399",
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "Shell": "#89e051",
    "PowerShell": "#012456",
    "C": "#555555",
    "C++": "#f34b7d",
    "R": "#198CE7",
    "SQL": "#e38c00",
    "PLpgSQL": "#336790",
    "Dockerfile": "#384d54",
    "Batchfile": "#C1F12E",
}

MARKER_START = "<!-- STATS-CARDS-START -->"
MARKER_END = "<!-- STATS-CARDS-END -->"


def api_request(url: str, token: str, payload: dict[str, Any] | None = None) -> tuple[Any, dict[str, str]]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Ayan074-profile-stats-generator",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        return body, resp_headers


def get_next_link(link_header: str) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        if 'rel="next"' in part:
            m = re.search(r"<([^>]+)>", part)
            if m:
                return m.group(1)
    return None


def fetch_repos(username: str, token: str) -> list[dict[str, Any]]:
    repos: list[dict[str, Any]] = []
    url: str | None = f"https://api.github.com/users/{username}/repos?type=owner&per_page=100&sort=updated"
    while url:
        page, headers = api_request(url, token)
        repos.extend(page)
        url = get_next_link(headers.get("link", ""))
    return [r for r in repos if not r.get("fork") and not r.get("private")]


def fetch_contributions(username: str, token: str) -> dict[str, int]:
    """Fetch public last-year contribution stats via GraphQL (matches GitHub profile calendar)."""
    query = """
    query($login: String!) {
      user(login: $login) {
        followers { totalCount }
        repositories(ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) { totalCount }
        contributionsCollection {
          totalCommitContributions
          totalPullRequestContributions
          totalIssueContributions
          totalRepositoriesWithContributedCommits
          contributionCalendar {
            totalContributions
          }
        }
      }
    }
    """
    body, _ = api_request(
        "https://api.github.com/graphql",
        token,
        payload={"query": query, "variables": {"login": username}},
    )
    if body.get("errors"):
        raise RuntimeError(f"GraphQL errors: {body['errors']}")

    user = body["data"]["user"]
    cc = user["contributionsCollection"]
    return {
        "total_contributions": int(cc["contributionCalendar"]["totalContributions"]),
        "commits": int(cc["totalCommitContributions"]),
        "prs": int(cc["totalPullRequestContributions"]),
        "issues": int(cc["totalIssueContributions"]),
        "contributed_repos": int(cc["totalRepositoriesWithContributedCommits"]),
        "public_repos": int(user["repositories"]["totalCount"]),
        "followers": int(user["followers"]["totalCount"]),
    }


def collect_metrics(username: str, token: str) -> dict[str, Any]:
    repos = fetch_repos(username, token)
    total_stars = sum(int(r.get("stargazers_count", 0)) for r in repos)
    lang_bytes: dict[str, int] = {}

    for repo in repos:
        lang_url = repo.get("languages_url")
        if not lang_url:
            continue
        try:
            langs, _ = api_request(lang_url, token)
        except urllib.error.HTTPError:
            continue
        for lang, count in langs.items():
            lang_bytes[lang] = lang_bytes.get(lang, 0) + int(count)

    # Fetch contribution stats via GraphQL when token is present; fall back gracefully to REST user data.
    contrib: dict[str, int]
    if token:
        try:
            contrib = fetch_contributions(username, token)
        except Exception as exc:
            print(f"Warning: GraphQL stats unavailable ({exc}); falling back to REST summary.", file=sys.stderr)
            user, _ = api_request(f"https://api.github.com/users/{username}", token)
            contrib = {
                "total_contributions": 0,
                "commits": 0,
                "prs": 0,
                "issues": 0,
                "contributed_repos": 0,
                "public_repos": int(user.get("public_repos", len(repos))),
                "followers": int(user.get("followers", 0)),
            }
    else:
        user, _ = api_request(f"https://api.github.com/users/{username}", token)
        contrib = {
            "total_contributions": 0,
            "commits": 0,
            "prs": 0,
            "issues": 0,
            "contributed_repos": 0,
            "public_repos": int(user.get("public_repos", len(repos))),
            "followers": int(user.get("followers", 0)),
        }

    total_bytes = sum(lang_bytes.values()) or 1
    top_langs = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)[:6]
    languages = [
        {
            "name": name,
            "percent": round(count * 100.0 / total_bytes, 2),
            "color": LANG_COLORS.get(name, "#06b6d4"),
        }
        for name, count in top_langs
    ]

    return {
        "username": username,
        "stars": total_stars,
        "public_repos": contrib["public_repos"],
        "followers": contrib["followers"],
        "total_contributions": contrib["total_contributions"],
        "commits": contrib["commits"],
        "prs": contrib["prs"],
        "issues": contrib["issues"],
        "contributed_repos": contrib["contributed_repos"],
        "languages": languages,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d UTC"),
    }


def render_stats_svg(metrics: dict[str, Any]) -> str:
    username = html.escape(metrics["username"])
    updated = html.escape(metrics["updated_at"])

    rows = [
        ("Total Stars", f"{metrics['stars']:,}", "#facc15"),
        ("Public Repos", f"{metrics['public_repos']:,}", "#06b6d4"),
    ]
    if metrics["total_contributions"] > 0 or metrics["commits"] > 0:
        rows.extend([
            ("Contributions (1Y)", f"{metrics['total_contributions']:,}", "#a78bfa"),
            ("Commits (1Y)", f"{metrics['commits']:,}", "#38bdf8"),
            ("PRs / Issues (1Y)", f"{metrics['prs']:,} / {metrics['issues']:,}", "#34d399"),
        ])
    else:
        rows.append(("Followers", f"{metrics['followers']:,}", "#a78bfa"))

    row_svg = []
    y_start = 66
    step = 24
    for i, (label, value, dot_color) in enumerate(rows):
        y = y_start + i * step
        row_svg.append(
            f'  <circle cx="30" cy="{y - 4}" r="3.5" fill="{dot_color}"/>\n'
            f'  <text x="44" y="{y}" fill="#cbd5e1" font-family="Segoe UI, -apple-system, Helvetica, Arial, sans-serif" font-size="13.5" font-weight="500">{html.escape(label)}</text>\n'
            f'  <text x="315" y="{y}" text-anchor="end" fill="#f8fafc" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="13.5" font-weight="700">{html.escape(value)}</text>'
        )

    ring_value = metrics["total_contributions"] if metrics["total_contributions"] > 0 else metrics["stars"]
    ring_label = "1Y activity" if metrics["total_contributions"] > 0 else "stars"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="495" height="195" viewBox="0 0 495 195" fill="none" role="img" aria-label="{username} GitHub Stats">
  <defs>
    <linearGradient id="sbg" x1="0" y1="0" x2="495" y2="195" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#070b1a"/>
      <stop offset="100%" stop-color="#0d1533"/>
    </linearGradient>
    <linearGradient id="sring" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#7c3aed"/>
      <stop offset="100%" stop-color="#06b6d4"/>
    </linearGradient>
  </defs>
  <rect x="0.75" y="0.75" width="493.5" height="193.5" rx="12" fill="url(#sbg)" stroke="#1e293b" stroke-width="1.5"/>
  <text x="26" y="34" fill="#22d3ee" font-family="Segoe UI, -apple-system, Helvetica, Arial, sans-serif" font-size="16" font-weight="700">{username}&apos;s GitHub Stats</text>
  <line x1="26" y1="45" x2="315" y2="45" stroke="#1e293b" stroke-width="1"/>
{chr(10).join(row_svg)}
  <!-- Summary ring -->
  <circle cx="408" cy="100" r="46" stroke="#1e293b" stroke-width="7"/>
  <circle cx="408" cy="100" r="46" stroke="url(#sring)" stroke-width="7" stroke-linecap="round" stroke-dasharray="216 289" transform="rotate(-90 408 100)"/>
  <text x="408" y="99" text-anchor="middle" fill="#f8fafc" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="22" font-weight="700">{ring_value:,}</text>
  <text x="408" y="118" text-anchor="middle" fill="#94a3b8" font-family="Segoe UI, -apple-system, Helvetica, Arial, sans-serif" font-size="11" font-weight="500">{html.escape(ring_label)}</text>
  <text x="469" y="181" text-anchor="end" fill="#475569" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="9.5">Updated {updated}</text>
</svg>
'''


def render_languages_svg(metrics: dict[str, Any]) -> str:
    languages = metrics["languages"]
    updated = html.escape(metrics["updated_at"])

    # Stacked horizontal bar
    bar_x = 26
    bar_w = 443
    bar_y = 58
    bar_h = 12
    bar_segments = []
    cursor = float(bar_x)
    total_pct = sum(l["percent"] for l in languages) or 100.0
    for lang in languages:
        seg_w = (lang["percent"] / total_pct) * bar_w
        if seg_w <= 0:
            continue
        bar_segments.append(
            f'    <rect x="{cursor:.2f}" y="{bar_y}" width="{seg_w:.2f}" height="{bar_h}" fill="{lang["color"]}"/>'
        )
        cursor += seg_w

    # 2-column legend
    legend_svg = []
    for idx, lang in enumerate(languages):
        col = idx % 2
        row = idx // 2
        lx = 26 + col * 226
        ly = 98 + row * 28
        safe_name = html.escape(lang["name"])
        legend_svg.append(
            f'  <circle cx="{lx + 6}" cy="{ly - 4}" r="5" fill="{lang["color"]}"/>\n'
            f'  <text x="{lx + 18}" y="{ly}" fill="#e2e8f0" font-family="Segoe UI, -apple-system, Helvetica, Arial, sans-serif" font-size="13" font-weight="500">{safe_name}</text>\n'
            f'  <text x="{lx + 206}" y="{ly}" text-anchor="end" fill="#94a3b8" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="12.5" font-weight="600">{lang["percent"]:.1f}%</text>'
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="495" height="195" viewBox="0 0 495 195" fill="none" role="img" aria-label="Most Used Languages">
  <defs>
    <linearGradient id="lbg" x1="0" y1="0" x2="495" y2="195" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#070b1a"/>
      <stop offset="100%" stop-color="#0d1533"/>
    </linearGradient>
    <clipPath id="barClip">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="6"/>
    </clipPath>
  </defs>
  <rect x="0.75" y="0.75" width="493.5" height="193.5" rx="12" fill="url(#lbg)" stroke="#1e293b" stroke-width="1.5"/>
  <text x="26" y="34" fill="#22d3ee" font-family="Segoe UI, -apple-system, Helvetica, Arial, sans-serif" font-size="16" font-weight="700">Most Used Languages</text>
  <text x="469" y="34" text-anchor="end" fill="#64748b" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="10.5">Public repos · by bytes</text>
  <g clip-path="url(#barClip)">
    <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" fill="#1e293b"/>
{chr(10).join(bar_segments)}
  </g>
{chr(10).join(legend_svg)}
  <text x="469" y="181" text-anchor="end" fill="#475569" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="9.5">Updated {updated}</text>
</svg>
'''


def update_readme_block(readme_path: Path) -> bool:
    if not readme_path.exists():
        return False
    text = readme_path.read_text(encoding="utf-8")
    if MARKER_START not in text or MARKER_END not in text:
        return False

    replacement = (
        f"{MARKER_START}\n"
        '<img width="48%" src="./assets/stats-card.svg" alt="GitHub Stats"/>\n'
        "&nbsp;\n"
        '<img width="48%" src="./assets/languages-card.svg" alt="Most Used Languages"/>\n'
        "<br/><br/>\n"
        f"{MARKER_END}"
    )
    pattern = re.compile(
        re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END),
        re.DOTALL,
    )
    updated = pattern.sub(replacement, text, count=1)
    if updated != text:
        readme_path.write_text(updated, encoding="utf-8")
        return True
    return False


def self_test() -> None:
    import xml.etree.ElementTree as ET

    sample = {
        "username": "TestUser",
        "stars": 11,
        "public_repos": 12,
        "followers": 4,
        "total_contributions": 111,
        "commits": 89,
        "prs": 3,
        "issues": 1,
        "contributed_repos": 7,
        "languages": [
            {"name": "Jupyter Notebook", "percent": 65.2, "color": LANG_COLORS["Jupyter Notebook"]},
            {"name": "Python", "percent": 25.4, "color": LANG_COLORS["Python"]},
            {"name": "HTML", "percent": 5.0, "color": LANG_COLORS["HTML"]},
            {"name": "CSS", "percent": 3.0, "color": LANG_COLORS["CSS"]},
            {"name": "JavaScript", "percent": 1.4, "color": LANG_COLORS["JavaScript"]},
        ],
        "updated_at": "2026-12-28 UTC",
    }
    stats_svg = render_stats_svg(sample)
    langs_svg = render_languages_svg(sample)
    ET.fromstring(stats_svg)
    ET.fromstring(langs_svg)
    print("Self-test OK: both SVGs are valid XML.")


def main() -> int:
    if "--self-test" in sys.argv:
        self_test()
        return 0

    username = os.environ.get("GITHUB_USER", "Ayan074").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()

    root = Path(__file__).resolve().parent.parent
    assets_dir = root / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    metrics = collect_metrics(username, token)
    (assets_dir / "stats-card.svg").write_text(render_stats_svg(metrics), encoding="utf-8")
    (assets_dir / "languages-card.svg").write_text(render_languages_svg(metrics), encoding="utf-8")
    changed_readme = update_readme_block(root / "README.md")

    print(
        f"Generated stats for {username}: stars={metrics['stars']}, repos={metrics['public_repos']}, "
        f"1Y_contrib={metrics['total_contributions']}, langs={len(metrics['languages'])}, "
        f"readme_updated={changed_readme}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
