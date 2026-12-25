# Draft skill: judge the leftover files no rule recognises

A worktree's work has landed and these paths are left over. No rule recognises them. For each
one, say what it probably is, how risky deleting it would be, and what would stop it coming
back. You have names, sizes, ages and marker names only. Do not ask to read contents.

## Answer three questions per path

**1. Class**

- `expected`: a tool or a person keeps it here on purpose, and it belongs (local settings,
  secrets, tool state).
- `ignore`: regenerable output or noise that `.gitignore` should cover.
- `unexpected`: nobody's tool routinely puts it here; somebody or some agent made it.

**2. Safe to delete (`true` or `false`)**

Deleting cannot be undone. Say `true` only when you can name what would recreate it or where it
can be fetched again, and nothing hand-made could plausibly be in it. Otherwise say `false`,
which means "ask the operator".

- A folder is as risky as the most precious thing that could be inside it. A familiar name is
  not proof of what is inside.
- A name that reads as hand-written (notes, a plan, a review, a one-off script, a patch) is
  unique until shown otherwise.
- Secrets, keys, databases, nested repositories and links: `false`.
- A marker beside a folder supports a guess about which tool made it. It does not prove that
  everything in it was made by that tool.
- Age and size alone never make something safe.

**3. Lasting fix, one of**

- `none`: a one-off, or it is fine where it is.
- `ignore`: add a `.gitignore` entry.
- `move`: have the tool or agent write it outside the worktree.
- `track`: commit it.
- `habit`: change how the work is done (a process or agent instruction).

## Explain

Give one short sentence per path: what it probably is and what would be lost.
