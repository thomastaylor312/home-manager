# GitHub attention

The controller also watches GitHub for Taylor and tells him about what needs him. It
does this without reading every event. A script filters and batches events, and the controller
only reads the batches. It learns what Taylor cares about from his feedback and his own GitHub
activity.

Paths below use `$GA` for the script and `$STATE` for its state directory:

- `GA=~/.claude/skills/command-and-control/scripts/gh_attention.py` (run it with `python3`)
- `STATE=~/.local/state/gh-attention`

## How it works

`gh_attention.py run` reads two sources:

- **gh-monitor's event bus** (`~/.local/state/gh-monitor/bus.sock`). gh-monitor reports CI
  results, conflicts, reviews, review requests, merges and comments on items in Taylor's inbox.
  This only works while the gh-monitor TUI is running. It runs in the gh-monitor tab that Rex
  restores.
- **Taylor's org event feeds** (`/users/<login>/events/orgs/<org>` for each org in gh-monitor's
  config). These include private repos. They're polled with ETags, so an unchanged poll doesn't
  count against the rate limit.

Each event gets one tier:

| Tier | Meaning | What happens |
| --- | --- | --- |
| self | Taylor did it | Logged to `$STATE/engagement.ndjson` as a sign of interest |
| drop | Bots, pushes, label changes, CI starting, muted things | Counted only |
| direct | Taylor authored it, is assigned or a requested reviewer, was @-mentioned, or is watching it | Flushed about 3 minutes after the first one, but no sooner than two hours after the last flush |
| candidate | Other org activity | Flushed at 25 items, or after 2 hours with at least 5, but no sooner than two hours after the last flush |

Outside active hours (09:00 to 18:00 local by default, `--active-hours`) the script keeps
collecting but doesn't flush. Its first check after the active hours start, or after the machine
wakes up inside them, flushes everything that arrived while it was quiet in one batch. That batch
doesn't wait for the usual gap or thresholds. The quiet-hours logic lives in the script, so the
controller needs no timers or wakeups of its own.

A flush writes `$STATE/batches/<timestamp>.md`. Events are grouped per item, and bulk actions
(one person closing a dozen issues) collapse to one line. The script then types one line into
the controller's pane:

```text
[gh-attention] 2 direct, 14 candidate items, reflection due - batch at /Users/taylor/.local/state/gh-attention/batches/20261211-161000.md
```

The other files in `$STATE`:

- `prefs.md`: what Taylor cares about, in prose. You maintain it; the script never reads it.
- `rules.json`: rules the script applies before anything reaches you. Its `_doc` key explains
  the fields. A preference settled as a rule costs no tokens again.
- `log.ndjson`: what you surfaced, and Taylor's feedback (`$GA note surfaced|feedback ...`).
- `decisions.ndjson`: every event with its tier and reason. Use it to debug why something was or
  wasn't surfaced.
- `flushes.ndjson`: batch sizes over time. Use it to check cost.

## Setup

Do this as part of the controller's setup:

1. Run `python3 $GA status`.
2. Run `python3 $GA controller "$REX_BLOCK"` so notifications reach this session. The block
   changes every time the controller restarts.
3. If `running` is false, start the watcher in a pane below the controller. Start it as a shell
   with the command typed in, so the pane can be restarted:

   ```sh
   rex split -b "$REX_BLOCK" --split=below --ratio 15 --label gh-attention --focus=false -c ~ --json
   rex send -b <new block> "python3 $GA run" && rex send-key -b <new block> enter
   ```

   A second copy exits at once because of the lock, so a stray start does no harm.
4. If `$STATE/prefs.md` doesn't exist, bootstrap it (see [Bootstrap](#bootstrap)).

## When a `[gh-attention]` line arrives

It arrives as a user message in this pane, like a subagent notification.

1. Read `prefs.md` if you haven't since it last changed, then read the batch file.
2. Decide what Taylor should hear:
   - **Direct items:** send them unless `prefs.md` says that kind is noise. An example is a CI
     pass on a PR that still has unanswered review comments.
   - **Candidates:** send only what `prefs.md` says he wants, or what he would clearly act on:
     a customer-impacting bug in his area, a design discussion he has been part of, something
     that blocks his work. Items marked `★` matched a boost rule or have his earlier activity,
     so weigh them up. When unsure, leave it out. The batch file stays on disk.
   - **⚑arch? items:** check them as described in
     [Architecture check](#architecture-check) before you decide. A `⚑arch=<verdict>` tag means
     the PR was already checked; use the recorded verdict.
3. If nothing is worth telling him, reply with only one line saying so ("🐙 GitHub: nothing
   for you in this batch"). A short reply is how Taylor knows the filter works.
4. Otherwise reply with a digest. Keep it short enough to take in at a glance:

   ```text
   🐙 GitHub: 2 need you, 1 FYI
   1. ❗ api#1412 (your PR): alice requested changes: "use the shared helper" https://github.com/...
   2. 👀 web#380: review requested from you: "fix the login redirect" https://github.com/...
   FYI
   3. api#1420: new priority/high issue about slow list pages for a customer https://github.com/...
   Tune with: gh more 3 · gh less 3 · gh mute <repo|person|topic> · gh watch <repo#N>
   ```

   Number the items so feedback can refer to them, and keep a map of number → item key for the
   last few digests.
5. Record what you sent: `python3 $GA note surfaced "<digest number>: <item keys>"`.
6. If the line says `reflection due`, run [Reflection](#reflection) after replying.

A line that starts `[gh-attention] quiet-hours summary:` carries everything since the end of
the last active hours. It is often larger than a normal batch. Triage it the same way, with
two changes: head the digest `🌅 GitHub while you were out` instead of `🐙 GitHub`, and fold
items that were resolved overnight (opened then merged, a CI failure followed by a pass) into
one line each. Send the one-line "nothing" reply for it too, so Taylor knows the morning
check ran.

## Architecture check

The script flags a PR or issue with `⚑arch?` when its title looks architectural (`arch_title_regex`),
or when its changes outside tests and generated files are large (`arch_min_core_lines`,
`arch_min_core_files`). The batch line shows the split, for example
`size:830 core lines/12 files in fork/review,fork/lib (+981 test, +1593 generated/docs)`. The flag is
only a hint. Size alone is never a reason to notify Taylor.

Check all of a batch's `⚑arch?` items in one call to the `Agent` tool, with
`model: "sonnet"`. Use an ordinary subagent, not a Rex tab: this is a quick classification
whose result comes straight back to you. Prompt:

```text
You check whether GitHub pull requests are architectural changes, for a relay that tells
Taylor about them. Taylor wants to hear about architectural changes and would rather get a
few false positives than miss one. A big PR is not an architectural change by itself: tests,
generated code and docs often make up most of the lines.

For each PR below, read the title and description (`gh pr view <url> --json title,body,files`)
and as much of the non-test, non-generated diff as you need (`gh pr diff <url>`, limited to
the files that matter). Don't comment, review or change anything on GitHub.

Architectural: adds, removes or replaces a component, service or process; changes how data
is stored or modelled (schemas, moving state between stores); changes an API, protocol,
event or contract between components; moves responsibility between components; a
cross-cutting refactor of how the system is structured; a breaking change; a new
infrastructure dependency (a queue, a database, a new external service).

Not architectural: feature work inside the existing structure, bug fixes, large test
suites, generated code, dependency bumps, mechanical renames or lint fixes, docs.

PRs:
<one line per PR: key, URL, and the batch line's size and dirs>

Reply with one line per PR and nothing else:
<key> yes|no|unsure <one sentence on what changes structurally, or why it doesn't>
```

Record each verdict so the PR isn't checked again:
`python3 $GA note arch "<key> <yes|no|unsure> <reason>"`. The next batch then shows
`⚑arch=<verdict> <reason>` instead of `⚑arch?`.

Send `yes` and `unsure` verdicts to Taylor under an "Architecture" heading in the digest, with
the one-sentence reason. Treat `no` as an ordinary candidate.

## Feedback from Taylor

Messages from Taylor that start with `gh`, or that respond to a digest, are feedback or
instructions about this feature. Acknowledge them in one line, or ask if they're unclear.

1. Record it verbatim with the items it refers to:
   `python3 $GA note feedback "<message> | <item keys and titles>"`.
2. Update `prefs.md`. Put a dated line in the section it belongs to, and generalize from the
   example. "less 3" about a dependabot-style chore PR means "chore PRs in that repo", not that
   one PR.
3. Also change `rules.json` when the feedback is an unambiguous standing rule:
   - "mute <repo|person>" → `mute_repos` / `mute_actors`
   - "mute <topic>" → a case-insensitive regex in `mute_title_regex`
   - "stop telling me about <item>" → `mute_items` (the only rule that also hides direct items)
   - "watch <repo#N>" / "unwatch" → `watch_items`
   - "always tell me about <repo|person|topic>" → the matching `boost_*`

   The script reloads `rules.json` on the next event, so you don't need to restart it. Keep
   the file valid JSON.
4. Instructions such as "send less", "only direct stuff this weekend" or "batch every 4 hours"
   are about the script's flags (`--min-interval`, `--max-age`, `--max-items`, `--min-items`,
   and `--active-hours` such as `08:00-17:00` or `always`). Restart it in its pane with the
   new flags: Ctrl-C, then send the new command line. Note the change in `prefs.md`.

## Reflection

About once a day, the flush line says `reflection due`. Hand the reflection to a subagent so the
logs don't fill the controller's context: use the `Agent` tool with `model: "sonnet"` and this
prompt.

```text
You maintain the GitHub preference profile that a relay uses to decide what to tell
Taylor about. Files are in ~/.local/state/gh-attention. Read prefs.md, rules.json (its _doc
key explains the fields), and the entries since <last_reflection or "the start"> in
log.ndjson (what was surfaced, and Taylor's feedback), engagement.ndjson (what Taylor did on
GitHub himself) and flushes.ndjson. Read batch files in batches/ only when you need to know
what was offered and not surfaced.

Look for:
- Items Taylor acted on that were candidates but weren't surfaced: the profile is too strict
  there.
- Items that were surfaced and that he then acted on: keep those patterns.
- Patterns that were surfaced repeatedly with no action and no feedback: candidates to
  demote. Demote only after three or more such cases, never because of a single one.
- Repos, people, labels and topics that keep coming up in his engagement.

Then:
1. Rewrite prefs.md in its existing structure, keeping it under 120 lines. Update
   "Last reflection". Keep explicit feedback from Taylor unless newer feedback contradicts
   it. Keep the evidence log to the 20 newest entries.
2. Edit rules.json only for patterns that explicit feedback supports, or that 5 or more
   observations agree on, and only by adding boost_* entries or muting candidates. Never add
   mute_items or touch watch_items on your own.
3. Run: python3 ~/.claude/skills/command-and-control/scripts/gh_attention.py reflected
4. Reply with at most 5 lines: what changed and why. If something should be asked of Taylor
   (for example, "you comment on every release PR in the api repo, so should I always flag
   them?"), add one question, at most one a day.
```

Pass the subagent's question, if there is one, on to Taylor. Don't pass on the rest of its summary
unless Taylor asks how the filter is learning.

## Bootstrap

When `prefs.md` is missing, run `python3 $GA bootstrap`. It seeds `engagement.ndjson` with
Taylor's recent activity and prints the last 90 days of what he authored, commented on, reviewed
and was mentioned in: repos, people, labels and titles. Write `prefs.md` from that output in
this structure:

```markdown
# What Taylor wants to hear about on GitHub

Last reflection: <date>

## Always
- Anything on items he authored: human reviews and comments, CI failures, conflicts, merges or
  closes by someone else.
- Review requests to him directly, assignments, @mentions.

## Usually
<repos, areas and people he engages with most, from the bootstrap output>

## FYI only
## Never
## Evidence log
- <date> bootstrap: <one-line summary of the numbers this is based on>
```

Tell Taylor in one message that GitHub watching is on, and list the top three "Usually"
entries so he can correct them.

## Cost

Run `python3 $GA dry-run --hours 3` to see what a batch of the last few hours would look like
without changing any state. A busy afternoon in both orgs comes to about 100 events in 90
minutes, 20 to 25 candidate items, and about 10 KB (about 3k tokens) of batch. With at least two
hours between flushes that's at most 12 batches a day, usually fewer, and few on weekends. If
batches cost too much, raise `--max-age`, or add `candidate_repos` to `rules.json` so only the repos Taylor works in
produce candidates.
