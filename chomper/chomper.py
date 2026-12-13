#!/usr/bin/env python3
"""Draws a chomping circle that eats a GitHub contribution graph, cell by cell.

It walks the grid one cell per step, always heading for the nearest cell with
contributions, and every cell it reaches goes back to empty. When the graph is
clear it pauses and starts over. Only the Python standard library is used.

Usage:
  chomper.py --user NAME --tz ZONE --out DIR  (reads the public profile graph)
  chomper.py --calendar FILE.json --out DIR (a saved calendar, for testing)
"""
import argparse
import datetime
import json
import math
import os
import re
import sys
import urllib.request
from collections import deque

QUERY = """
query($login: String!) {
  user(login: $login) {
    contributionsCollection {
      contributionCalendar {
        weeks { contributionDays { date weekday contributionLevel } }
      }
    }
  }
}"""

LEVELS = {"NONE": 0, "FIRST_QUARTILE": 1, "SECOND_QUARTILE": 2,
          "THIRD_QUARTILE": 3, "FOURTH_QUARTILE": 4}

THEMES = {
    "light": {"empty": "#ebedf0", "levels": ["#9be9a8", "#40c463", "#30a14e", "#216e39"],
              "eater": "#d4a72c"},
    "dark": {"empty": "#151b23", "levels": ["#0e4429", "#006d32", "#26a641", "#39d353"],
             "eater": "#e3b341"},
}

CELL, GAP = 11, 3          # cell size and gap, in pixels
PITCH = CELL + GAP
STEP = 0.12                # seconds per step
PAUSE = 2.0                # seconds to show the cleared graph before starting over
ANGLE = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}


def fetch_calendar(login, token):
    """Contribution days from the GraphQL API, as {date: level}. With the Actions
    token it only counts public contributions, so it is only the fallback."""
    body = json.dumps({"query": QUERY, "variables": {"login": login}}).encode()
    req = urllib.request.Request(
        "https://api.github.com/graphql", data=body,
        headers={"Authorization": f"bearer {token}", "Content-Type": "application/json",
                 "User-Agent": "contribution-chomper"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if "errors" in data:
        sys.exit(f"GitHub API error: {data['errors']}")
    weeks = data["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    return {datetime.date.fromisoformat(d["date"]): LEVELS[d["contributionLevel"]]
            for w in weeks for d in w["contributionDays"]}


def fetch_profile_graph(login, start, end):
    """Contribution days from the graph on the public profile page, as {date: level}.
    Needs no token."""
    req = urllib.request.Request(
        f"https://github.com/users/{login}/contributions?from={start}&to={end}",
        headers={"User-Agent": "contribution-chomper", "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", "replace")
    return parse_profile_graph(html)


def parse_profile_graph(html):
    days = {}
    for tag in re.findall(r"<td\b[^>]*ContributionCalendar-day[^>]*>", html):
        date = re.search(r'data-date="(\d{4}-\d{2}-\d{2})"', tag)
        level = re.search(r'data-level="(\d)"', tag)
        if date and level:
            days[datetime.date.fromisoformat(date.group(1))] = int(level.group(1))
    if len(days) < 7:
        raise ValueError("no contribution days found on the profile page")
    return days


def today_in(tz_name):
    """Today's date where the profile owner lives, so the graph ends on the same day
    their own profile does, whatever time the Action runs."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(tz_name)).date()
    except Exception:
        print(f"Unknown time zone {tz_name!r}, using UTC", file=sys.stderr)
        return datetime.datetime.now(datetime.timezone.utc).date()


def graph_range(end):
    """Same range as GitHub's own graph: 53 week columns starting on a Sunday,
    the last one ending today."""
    first = end - datetime.timedelta(days=364)
    start = first - datetime.timedelta(days=(first.weekday() + 1) % 7)
    return start, end


def lay_out(days, start, end):
    """{(col, row): level} for every day from start to end; missing days are empty."""
    grid, d = {}, start
    while d <= end:
        grid[((d - start).days // 7, (d.weekday() + 1) % 7)] = days.get(d, 0)
        d += datetime.timedelta(days=1)
    return grid


def build_grid(weeks):
    """Returns {(col, row): level} for every day on a saved calendar (for testing)."""
    return {(col, day["weekday"]): LEVELS[day["contributionLevel"]]
            for col, week in enumerate(weeks) for day in week["contributionDays"]}


def route_to_nearest(start, grid, food):
    """Shortest walk on the grid from start to the closest food cell."""
    parent, q = {start: None}, deque([start])
    while q:
        c = q.popleft()
        if c in food and c != start:
            walk = [c]
            while parent[walk[-1]] != start:
                walk.append(parent[walk[-1]])
            return walk[::-1]
        x, y = c
        for n in ((x + 1, y), (x, y + 1), (x - 1, y), (x, y - 1)):
            if n in grid and n not in parent:
                parent[n] = c
                q.append(n)
    return None


def play(grid):
    """Returns the path walked and the step at which each cell was eaten."""
    food = {c for c, lvl in grid.items() if lvl > 0}
    pos = min(grid)  # top-left cell of the first week
    path, eaten_at = [pos], {}
    if pos in food:
        food.discard(pos)
        eaten_at[pos] = 0
    while food:
        walk = route_to_nearest(pos, grid, food)
        if not walk:
            break
        for c in walk:
            path.append(c)
            if c in food:
                food.discard(c)
                eaten_at[c] = len(path) - 1
        pos = walk[-1]
    return path, eaten_at


def mouth(r, open_deg):
    """A circle of radius r around (0, 0) with a wedge cut out facing right."""
    a = math.radians(open_deg / 2)
    x, y = r * math.cos(a), r * math.sin(a)
    return f"M0 0L{x:.2f} {-y:.2f}A{r} {r} 0 1 0 {x:.2f} {y:.2f}Z"


def render(grid, path, eaten_at, theme):
    t = THEMES[theme]
    steps = len(path)
    total = steps * STEP + PAUSE
    pct = lambda s: f"{100 * s * STEP / total:.4f}%"
    cols = max(c for c, _ in grid) + 1
    width, height = cols * PITCH + GAP, 7 * PITCH + GAP
    css, cells = [], []

    # Cells: each eaten cell turns empty at the step it is reached.
    for (x, y), lvl in sorted(grid.items()):
        px, py = GAP + x * PITCH, GAP + y * PITCH
        fill = t["levels"][lvl - 1] if lvl else t["empty"]
        attrs = f'x="{px}" y="{py}" width="{CELL}" height="{CELL}" rx="2" fill="{fill}"'
        if (x, y) in eaten_at:
            n, s = f"e{x}_{y}", eaten_at[(x, y)]
            css.append(f"@keyframes {n}{{0%,{pct(s)}{{fill:{fill}}}{pct(s + 0.01)},100%{{fill:{t['empty']}}}}}")
            attrs += f' style="animation:{n} {total:.2f}s step-end infinite"'
        cells.append(f"<rect {attrs}/>")

    # Movement: slide from cell to cell, and face the way it is going.
    centre = lambda c: (GAP + c[0] * PITCH + CELL / 2, GAP + c[1] * PITCH + CELL / 2)
    moves, turns, angle = [], [], 0
    for i, c in enumerate(path):
        nxt = path[i + 1] if i + 1 < steps else None
        if nxt:
            want = ANGLE[(nxt[0] - c[0], nxt[1] - c[1])]
            delta = (want - angle + 180) % 360 - 180  # turn the short way
            angle += delta
        x, y = centre(c)
        moves.append(f"{pct(i)}{{transform:translate({x:.1f}px,{y:.1f}px)}}")
        turns.append(f"{pct(i)}{{transform:rotate({angle}deg)}}")
    x, y = centre(path[-1])
    moves.append(f"100%{{transform:translate({x:.1f}px,{y:.1f}px)}}")
    css.append("@keyframes m{" + "".join(moves) + "}")
    css.append("@keyframes r{" + "".join(turns) + "}")
    r = CELL / 2 + 1.5
    chomp = ";".join([mouth(r, 70), mouth(r, 2), mouth(r, 70)])
    sx, sy = centre(path[0])
    eater = (f'<g transform="translate({sx:.1f} {sy:.1f})" style="animation:m {total:.2f}s linear infinite">'
             f'<g style="animation:r {total:.2f}s step-end infinite">'
             f'<path fill="{t["eater"]}" d="{mouth(r, 70)}">'
             f'<animate attributeName="d" dur="0.3s" repeatCount="indefinite" values="{chomp}"/>'
             f"</path></g></g>")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="A chomping circle eating the contribution graph">'
            f"<style>{''.join(css)}</style>{''.join(cells)}{eater}</svg>\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user")
    ap.add_argument("--calendar", help="read the calendar from a saved JSON file")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--tz", default=os.environ.get("CHOMPER_TZ", "UTC"),
                    help="time zone of the profile owner, e.g. America/Argentina/Buenos_Aires")
    a = ap.parse_args()
    if a.calendar:
        with open(a.calendar) as f:
            weeks = json.load(f)
        grid = build_grid(weeks)
    elif a.user:
        start, end = graph_range(today_in(a.tz))
        try:
            days = fetch_profile_graph(a.user, start, end)
        except Exception as e:
            token = os.environ.get("GITHUB_TOKEN")
            if not token:
                sys.exit(f"Could not read the profile graph ({e}) and there is no GITHUB_TOKEN")
            print(f"Profile graph unavailable ({e}), using the API", file=sys.stderr)
            days = fetch_calendar(a.user, token)
        grid = lay_out(days, start, end)
        print(f"Graph from {start} to {end}, {sum(1 for v in grid.values() if v)} days with contributions")
    else:
        sys.exit("Needs --user or --calendar")
    path, eaten_at = play(grid)
    os.makedirs(a.out, exist_ok=True)
    for theme, name in (("light", "chomper.svg"), ("dark", "chomper-dark.svg")):
        with open(os.path.join(a.out, name), "w") as f:
            f.write(render(grid, path, eaten_at, theme))
    print(f"{len(eaten_at)} cells eaten in {len(path)} steps ({len(path) * STEP + PAUSE:.0f} s loop)")


if __name__ == "__main__":
    main()
