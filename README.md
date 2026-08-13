# skillfire

**Your linter says your skill is perfect. It has never once fired.**

Every Claude Code skill tool checks whether a skill is *written* well — frontmatter valid, description under the cap, body under 500 lines. None of them check the thing that actually decides whether a skill does anything: **whether Claude has ever chosen it.**

`skillfire` reads your real session transcripts and tells you.

```
  skillfire — 969 transcripts, 192,784 lines scanned

  SKILL                                       SCOPE    FIRES SESSIONS      LAST  LISTING
  ------------------------------------------  -------- ----- -------- --------- --------
  ✗ some-plugin:link-checker                  plugin       0        0         —    1070c
  ✗ diagram-helper                            personal     0        0         —    1018c
  ✗ release-notes                             personal     0        0         —    1002c
  ✗ api-scaffold                              personal     0        0         —     988c
  ✓ code-review                               personal    36       19     today     612c
  ...

  ✗ never fired : 114 of 136 skills (84%)
  dead weight in your skill listing: 42,069 of 46,913 chars (90%)
```

Those totals are real, measured on the author's own machine across 969 session
transcripts. **84% of installed skills had never fired once, and 90% of the skill
listing budget was spent on skills that have never run.** Skill names above are
placeholders; run it and you get your own.

## Why this happens, and why a linter can't see it

From the [Claude Code skills docs](https://code.claude.com/docs/en/skills):

> The listing always contains every skill name, but if you have many skills, Claude Code shortens descriptions to fit the listing's character budget, which can strip the keywords Claude needs to match your request. The budget scales at **1% of the model's context window**. When the listing overflows, Claude Code **drops descriptions starting with the skills you invoke least**, so the skills you use most keep their full text.

Read that ordering rule again, because it has a nasty consequence:

```
listing overflows
      ↓
your least-invoked skill loses its description
      ↓
Claude can no longer match it to a request
      ↓
it stays your least-invoked skill
      ↓
it loses its description again, forever
```

A skill can be flawless and permanently invisible. **This is a property of your whole skill set, not of any one file** — which is precisely why per-file linters are structurally blind to it. They validate a skill in isolation; the failure only exists in aggregate.

`/doctor` gives you an estimate of the listing's cost and its biggest contributors. That tells you who is *spending* the budget. It does not tell you who has been *evicted* by it, and it has no idea which of your skills have ever run.

## Install

No dependencies. Python 3.9+. Nothing leaves your machine.

```bash
git clone https://github.com/h4hamidi-netizen/skillfire.git
cd skillfire
python3 skillfire.py report
```

## Usage

```bash
python3 skillfire.py report              # top 40, never-fired first
python3 skillfire.py report --all        # every skill
python3 skillfire.py report --json       # machine-readable
python3 skillfire.py report --top 20
python3 skillfire.py report --project ~/code/myrepo   # include that repo's .claude/skills
```

Column guide:

| | meaning |
|---|---|
| `✓` | Claude chose this skill on its own at least once |
| `~` | only ever run by you typing `/name` — Claude has never picked it |
| `✗` | never fired, by anyone, ever |
| `LISTING` | characters this skill contributes to the skill listing (`description` + `when_to_use`) |

The `~` rows matter as much as the `✗` rows: a skill you always invoke manually is a skill whose description is not doing its job.

## What it reads

- `~/.claude/projects/**/*.jsonl` — your session transcripts (read-only)
- `~/.claude/skills/*/SKILL.md` — personal skills
- enabled plugins resolved through `~/.claude/plugins/installed_plugins.json`, minus anything switched off in `enabledPlugins`
- `<project>/.claude/skills/*/SKILL.md` — project skills

Both invocation forms are counted: model-invoked (`Skill` tool calls) and user-invoked (`/name`). Built-in CLI commands like `/clear` and `/model` are excluded.

Respects `CLAUDE_CONFIG_DIR`.

## Known limits

- **CLI-bundled skills** (`/run`, `/init`, `/security-review`, `/simplify`, `artifact-design`, …) ship inside the Claude Code binary, not on disk. They can fire but have no `SKILL.md` to discover, so they are reported separately under *"fired but no SKILL.md on disk"* rather than silently dropped. The installed-vs-fired arithmetic always reconciles.
- Firing counts are **history**, not a prediction. A skill written yesterday has not had a chance yet.
- A never-fired skill is not automatically a bad skill. It might be genuinely niche, or it might be evicted. Distinguishing those two is the job of `skillfire budget` (see below).

## Roadmap

- `skillfire budget` — render the actual listing, measure it against `1% × context window` for your model, rank by firing count, and print **the cut line**: which skills lost their descriptions. The eviction victim list, which nothing currently exposes.
- `skillfire fix` — per-skill recommendation: trim the description, set `skillOverrides: "name-only"`, raise `skillListingBudgetFraction`, or delete it.
- `skillfire budget ./my-plugin` — **for plugin authors.** "This pack costs N characters; on a 200k-context model that is X% of a user's entire listing budget, before they install anything else." Right now every plugin author ships blind into a shared, invisible budget.
- A CI action.

## Contributing

Issues and PRs welcome, especially:

- transcript-format changes across Claude Code versions
- skill-discovery paths this misses (other OSes, other install layouts, enterprise configs)
- your own `report` output if the numbers look wrong — that is the most useful bug report there is

## Licence

MIT
