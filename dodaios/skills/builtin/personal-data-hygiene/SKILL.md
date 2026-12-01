---
schema_version: "1"
name: personal-data-hygiene
version: "1.0.0"
description: >-
  Keeps identifying data out of anything that can be published: tracked
  files, commit messages, branch names, fixtures, logs, screenshots and
  artifacts. Use before committing, when adding or editing a test fixture,
  when writing an example path/host/email, when cleaning a repo, and when
  checking whether personal data already reached a remote.
when_to_use: >-
  Use whenever a change could carry a real name, home directory, hostname,
  device name, personal email, private address, mount path or credential
  into the repository or a commit — including test fixtures, docstrings,
  shell scripts, CI files, screenshots and sample configs. Also use when
  the user asks to audit a repo, branch or history for leaked personal
  information.
category: meta
tags: [meta, privacy, security, git, hygiene, personal-data]
author: builtin
license: Apache-2.0
triggers: []
requires_tools: []
risk_policy:
  default_tier: monitor
token_budget_estimate: 3000
---

# Personal data hygiene

**The rule: nothing that identifies a real person, a real machine or a real
account enters a tracked file, a commit message, or a published artifact.**
Placeholders do the same job and cannot leak.

This rule exists because a repository was cleaned of personal data three
separate times and still had leaks: the first pass found the obvious
fixtures, the second found escaped paths inside PowerShell helpers and
test assertions, the third found a device name in a frontend test fixture.
Each pass felt complete. The scan below is what makes "complete" checkable.

## What counts as personal data

| Kind | Examples of the shape | Placeholder |
|---|---|---|
| Real name or handle | a maintainer's or third party's name used as a device owner, path segment or sign-off tag | `Ada`, `ada` |
| Home directory | `/home/<user>`, `/Users/<user>`, `C:\Users\<user>`, `$HOME` expansions in scripts | `/home/user`, `/Users/ada`, `C:\Users\Ada` |
| Host or device name | `*-MacBook-Pro.local`, `VPS-01.<surname>`, `pi.<surname>`, a person's laptop in a fixture | `ada-macbook.local`, `ada-macbook` |
| Personal email | a real mailbox, work address or provider address | `ada@example.com` |
| Machine-local mount | drive letters with UUIDs, `/mnt/<UUID>`, network share paths, internal volume paths | `/workspace`, `./data` |
| Private network | internal VPN hostnames, LAN IPs, router names, tailscale names | `192.0.2.10`, `dev.local` |
| Credential | API key, token, cookie, password, connection string with a password | `<redacted>`, env var name only |
| Third-party data | a customer's, friend's or test subject's details in a fixture or log | synthetic value |

`example.com`, `example.org` and `example.net` are reserved for documentation
and are the right domain for sample addresses. `192.0.2.0/24`, `198.51.100.0/24`
and `203.0.113.0/24` are reserved for sample addresses. Use them.

## Where it hides

Check all of these; the leak is usually not where it was written but where it
was quoted:

- test fixtures and assertions — the most common home by far
- docstrings, comments and README code samples
- shell/PowerShell/CI scripts, where backslashes are often escaped (`C:\\Users\\…`)
- sample and default config files, `.env.example`, JSON/YAML examples
- committed logs, screenshots, `missions.db`-style state, scratch output folders
- commit author/committer identity, commit messages and branch names
- PR and issue bodies, and anything pasted into a review comment

## Workflow

1. **Scan before staging**, not after committing.
2. **Replace, do not delete the example.** A fixture that says `Ada` still
   tests what it tested; a deleted fixture tests nothing.
3. **Verify every branch that will be pushed**, plus the working tree,
   including untracked files.
4. **Check the diff, not only the files** — the escaped-encoding cases are
   invisible in the file listing and obvious in the diff.
5. **Report, do not rewrite.** History rewriting, force-pushing and
   re-authoring commits are destructive and need an explicit instruction.

## Scan

Run this in the repository root. It covers the shapes above; add the real
identifiers you know about to the pattern list when auditing a specific repo.

```bash
git grep -nEi 'sa[a-z]*@(gmail|outlook|yahoo|hotmail)\.com|/home/[a-z][a-z0-9_-]+/|/(Users|mnt)/[A-Za-z0-9._-]+/|[A-Za-z]:\\\\Users\\\\|\b[a-z0-9-]+\.(local|lan|fritz\.box|home)\b|192\.168\.[0-9]+\.[0-9]+|/mnt/[0-9A-F]{8,}' -- . ':!LICENSE' ':!NOTICE'
```

Then, per branch you intend to push:

```bash
for b in main <branch>…; do
  printf '%s: ' "$b"
  git grep -ilEi '<your identifiers>' "$b" | wc -l
done
```

Untracked files are not in any branch — audit them separately before `git add`:

```bash
git status --porcelain | awk '$1=="??"{print $2}' | xargs -r grep -lEi '<your identifiers>'
```

## Attribution is not a leak

`LICENSE`, `NOTICE`, `.mailmap`, `README*` contributor sections, `SPONSORS.md`
and `.github/FUNDING.yml` carry real names, handles and copyright lines on
purpose. Stripping them is a legal decision for the rights holder, never a
hygiene fix — leave them alone and ask if they should change.

The same goes for a documented product name, an assistant persona used as an
example in comments, and generic placeholders such as `me`, `user`, `x` or a
public GitHub handle that already appears in the contributor list.

## If a leak is already pushed

1. Say so plainly, with the commit and the field it exposes. Do not quietly
   fix it forward and call it handled.
2. Fix forward on the current tips; that is the non-destructive half.
3. Rewriting history needs an explicit instruction and does not help when the
   commit also exists upstream — confirm before promising a purge.
4. If the leaked value was a credential, rotating it is the real fix; removing
   it from a file is not.
5. Check the platform's own secret scanning and push protection afterwards.

## Trace

A scan run emits one `SkillStepExecuted` per phase (scan, replace, verify) with
the pattern list and the number of matched files in the payload — never the
matched text itself, because the report would become the leak.
