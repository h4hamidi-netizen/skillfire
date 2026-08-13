#!/usr/bin/env python3
"""skillfire — find out which of your Claude Code skills have ever actually fired.

Linters tell you whether a skill is written well. None of them tell you whether
Claude has ever once chosen it. This reads your real session transcripts and
answers that question.

Read-only. No network. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
PROJECTS_DIR = CLAUDE_HOME / "projects"
COMMAND_RE = re.compile(r"<command-name>/([^<\s]+)</command-name>")

# Slash commands built into the CLI. They show up in transcripts exactly like
# skill invocations do, but they are not skills and have no SKILL.md.
BUILTIN_COMMANDS = {
    "clear", "compact", "config", "cost", "doctor", "effort", "exit", "help",
    "login", "logout", "model", "resume", "review", "status", "vim",
}


# --------------------------------------------------------------------------
# Discovery: what is installed
# --------------------------------------------------------------------------

def read_frontmatter(skill_md: Path) -> dict:
    """Pull the YAML frontmatter fields we care about, without a YAML dep.

    Only `name`, `description` and `when_to_use` matter here: they are the
    fields Claude Code renders into the skill listing.
    """
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    block = text[3:end]

    fields: dict[str, str] = {}
    key = None
    for raw in block.splitlines():
        if not raw.strip():
            continue
        match = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", raw)
        if match:
            key = match.group(1)
            fields[key] = match.group(2).strip().strip("'\"")
        elif key and raw[:1] in " \t":
            # folded/continued scalar
            fields[key] = (fields[key] + " " + raw.strip()).strip()
    return fields


def discover_skills(project_dir: Path | None) -> dict[str, dict]:
    """Map skill-id -> metadata for every skill that could load in a session.

    Skill ids match how they appear in a transcript: bare name for personal and
    project skills, `plugin:name` for plugin skills.
    """
    skills: dict[str, dict] = {}

    def add(skill_id: str, path: Path, scope: str) -> None:
        fm = read_frontmatter(path)
        desc = fm.get("description", "")
        when = fm.get("when_to_use", "")
        skills[skill_id] = {
            "id": skill_id,
            "scope": scope,
            "path": path,
            # This is the text Claude Code renders into the listing, and the
            # thing eviction takes away. Its size is why a skill goes dark.
            "listing_chars": len(desc) + len(when),
            "has_description": bool(desc),
        }

    for skill_md in sorted((CLAUDE_HOME / "skills").glob("*/SKILL.md")):
        add(skill_md.parent.name, skill_md, "personal")

    for plugin_name, plugin_dir in enabled_plugins():
        for skill_md in sorted(plugin_dir.glob("skills/*/SKILL.md")):
            add(f"{plugin_name}:{skill_md.parent.name}", skill_md, "plugin")

    if project_dir:
        for skill_md in sorted((project_dir / ".claude" / "skills").glob("*/SKILL.md")):
            add(skill_md.parent.name, skill_md, "project")

    return skills


def enabled_plugins() -> list[tuple[str, Path]]:
    """(plugin_name, install_dir) for every plugin that actually loads.

    Two traps here, both of which silently corrupt the counts:
      - installed plugins live under `plugins/cache/<marketplace>/<plugin>/<version>/`,
        NOT under `plugins/marketplaces/<name>/`. The marketplaces tree is a
        catalogue and holds hundreds of SKILL.md files that never load.
      - a plugin can be installed but switched off via `enabledPlugins: false`
        in settings, and a disabled plugin contributes nothing to the listing.
    """
    installed: dict[str, Path] = {}

    manifest = CLAUDE_HOME / "plugins" / "installed_plugins.json"
    if manifest.exists():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        for key, entries in (data.get("plugins") or {}).items():
            plugin_name = key.split("@", 1)[0]
            if isinstance(entries, dict):
                entries = [entries]
            for entry in entries or []:
                install_path = (entry or {}).get("installPath")
                if install_path and Path(install_path).is_dir():
                    installed[plugin_name] = Path(install_path)
                    break

    disabled: set[str] = set()
    for settings_name in ("settings.json", "settings.local.json"):
        path = CLAUDE_HOME / settings_name
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for key, value in (data.get("enabledPlugins") or {}).items():
            if value is False:
                disabled.add(key.split("@", 1)[0])

    return [(name, path) for name, path in sorted(installed.items()) if name not in disabled]


# --------------------------------------------------------------------------
# Mining: what actually fired
# --------------------------------------------------------------------------

class Firing:
    __slots__ = ("count", "last", "sessions", "by_model")

    def __init__(self) -> None:
        self.count = 0
        self.last = ""
        self.sessions: set[str] = set()
        self.by_model: dict[str, int] = defaultdict(int)

    def record(self, ts: str, session: str, invoker: str) -> None:
        self.count += 1
        if ts > self.last:
            self.last = ts
        if session:
            self.sessions.add(session)
        self.by_model[invoker] += 1


def mine_transcripts(limit_project: str | None = None) -> tuple[dict[str, Firing], int, int]:
    """Walk every session transcript and count skill invocations.

    Returns (firings, transcripts_read, lines_scanned).
    """
    firings: dict[str, Firing] = defaultdict(Firing)
    transcripts = 0
    lines = 0

    if not PROJECTS_DIR.is_dir():
        return firings, 0, 0

    for path in sorted(PROJECTS_DIR.rglob("*.jsonl")):
        if limit_project and limit_project not in str(path):
            continue
        transcripts += 1
        session = path.stem
        try:
            handle = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for raw in handle:
                lines += 1
                if '"Skill"' not in raw and "<command-name>" not in raw:
                    continue  # cheap reject before the JSON parse
                try:
                    record = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                ts = record.get("timestamp", "")
                for skill_id, invoker in extract_invocations(record):
                    firings[skill_id].record(ts, session, invoker)

    return firings, transcripts, lines


def extract_invocations(record: dict):
    """Yield (skill_id, invoker) pairs from one transcript record.

    Two forms exist and both count:
      - model-invoked: a `Skill` tool_use block with input.skill
      - user-invoked: `<command-name>/foo</command-name>` in a user message
    """
    message = record.get("message")
    if not isinstance(message, dict):
        return
    content = message.get("content")
    if isinstance(content, str):
        for name in COMMAND_RE.findall(content):
            if name not in BUILTIN_COMMANDS:
                yield name, "user"
        return
    if not isinstance(content, list):
        return

    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and block.get("name") == "Skill":
            skill = (block.get("input") or {}).get("skill")
            if isinstance(skill, str) and skill:
                yield skill, "model"
        elif block.get("type") == "text":
            for name in COMMAND_RE.findall(block.get("text") or ""):
                if name not in BUILTIN_COMMANDS:
                    yield name, "user"


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------

def age_days(iso_ts: str) -> str:
    if not iso_ts:
        return "—"
    try:
        stamp = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    days = (datetime.now(timezone.utc) - stamp).days
    return "today" if days <= 0 else f"{days}d ago"


def cmd_report(args) -> int:
    project_dir = Path(args.project).resolve() if args.project else Path.cwd()
    skills = discover_skills(project_dir)
    firings, transcripts, lines = mine_transcripts()

    if transcripts == 0:
        print(f"No transcripts found under {PROJECTS_DIR}.", file=sys.stderr)
        print("skillfire needs real session history; there is nothing to measure yet.", file=sys.stderr)
        return 2

    rows = []
    for skill_id, meta in skills.items():
        fire = firings.get(skill_id)
        rows.append({
            "id": skill_id,
            "scope": meta["scope"],
            "chars": meta["listing_chars"],
            "count": fire.count if fire else 0,
            "sessions": len(fire.sessions) if fire else 0,
            "last": fire.last if fire else "",
            "user_only": bool(fire) and fire.by_model.get("model", 0) == 0,
        })

    # Never-fired first: that is the finding, so it goes at the top.
    rows.sort(key=lambda r: (r["count"], -r["chars"], r["id"]))

    dark = [r for r in rows if r["count"] == 0]
    user_only = [r for r in rows if r["user_only"]]
    dark_chars = sum(r["chars"] for r in dark)
    total_chars = sum(r["chars"] for r in rows) or 1

    # Skills that fired but have no SKILL.md we can find: CLI-bundled skills
    # (/run, /init, /security-review …), skills since deleted, or skills from a
    # plugin that is now disabled. Reported rather than silently dropped, so the
    # installed-vs-fired arithmetic always reconciles.
    orphans = sorted(
        ((sid, f.count) for sid, f in firings.items() if sid not in skills),
        key=lambda pair: -pair[1],
    )

    if args.json:
        print(json.dumps({
            "transcripts": transcripts,
            "lines_scanned": lines,
            "installed": len(rows),
            "never_fired": len(dark),
            "user_invoked_only": len(user_only),
            "dark_listing_chars": dark_chars,
            "total_listing_chars": total_chars,
            "fired_but_not_on_disk": [{"id": sid, "count": n} for sid, n in orphans],
            "skills": rows,
        }, indent=2))
        return 0

    width = max((len(r["id"]) for r in rows), default=10)
    width = min(max(width, 12), 44)

    print(f"\n  skillfire — {transcripts} transcripts, {lines:,} lines scanned\n")
    print(f"  {'SKILL'.ljust(width)}  {'SCOPE':<8} {'FIRES':>5} {'SESSIONS':>8} {'LAST':>9} {'LISTING':>8}")
    print(f"  {'-' * width}  {'-' * 8} {'-' * 5} {'-' * 8} {'-' * 9} {'-' * 8}")

    shown = rows if args.all else rows[: args.top]
    for row in shown:
        marker = "  ✗" if row["count"] == 0 else ("  ~" if row["user_only"] else "  ✓")
        name = row["id"] if len(row["id"]) <= width else row["id"][: width - 1] + "…"
        print(
            f"{marker[:2]}{name.ljust(width)}  {row['scope']:<8} {row['count']:>5} "
            f"{row['sessions']:>8} {age_days(row['last']):>9} {row['chars']:>7}c"
        )

    if not args.all and len(rows) > len(shown):
        print(f"     … {len(rows) - len(shown)} more (--all to show every skill)")

    pct = 100 * len(dark) / len(rows) if rows else 0
    print(f"\n  ✗ never fired : {len(dark)} of {len(rows)} skills ({pct:.0f}%)")
    print(f"  ~ user-invoked only (Claude never chose it): {len(user_only)}")
    print(
        f"  dead weight in your skill listing: {dark_chars:,} of {total_chars:,} chars "
        f"({100 * dark_chars / total_chars:.0f}%)"
    )
    if orphans:
        names = ", ".join(f"{sid} ({n})" for sid, n in orphans[:5])
        extra = f", +{len(orphans) - 5} more" if len(orphans) > 5 else ""
        print(f"  fired but no SKILL.md on disk (CLI-bundled/removed/disabled): {names}{extra}")
    print(
        "\n  A skill that never fires is not necessarily badly written. Claude Code\n"
        "  shortens the skill listing to fit a budget of 1% of the context window,\n"
        "  and drops descriptions starting with the skills you invoke least — so a\n"
        "  skill can go dark and then stay dark. See: code.claude.com/docs/en/skills\n"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="skillfire",
        description="Which of your Claude Code skills have ever actually fired?",
    )
    sub = parser.add_subparsers(dest="command")

    report = sub.add_parser("report", help="per-skill firing table mined from real transcripts")
    report.add_argument("--all", action="store_true", help="show every skill, not just the top slice")
    report.add_argument("--top", type=int, default=40, help="how many rows to show (default 40)")
    report.add_argument("--json", action="store_true", help="machine-readable output")
    report.add_argument("--project", help="project dir whose .claude/skills to include (default: cwd)")
    report.set_defaults(func=cmd_report)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
