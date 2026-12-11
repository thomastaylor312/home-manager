# Development Guidelines

## Planning

For complex work, break it into 3-5 stages and track them with the harness's native planning/todo
tooling. If, and only if, a longer-lived artifact is useful, document the stages in an
`IMPLEMENTATION_PLAN.md` and remove it once all stages are done:

```markdown
## Stage N: [Name]
**Goal**: [Specific deliverable]
**Success Criteria**: [Testable outcomes]
**Tests**: [Specific test cases]
**Status**: [Not Started|In Progress|Complete]
```

## When Stuck (After 3 Attempts)

**CRITICAL**: Maximum 3 attempts per issue, then STOP.

1. **Document what failed**:
   - What you tried
   - Specific error messages
   - Why you think it failed

2. **Research alternatives**:
   - Find 2-3 similar implementations
   - Note different approaches used

3. **Question fundamentals**:
   - Is this the right abstraction level?
   - Can this be split into smaller problems?
   - Is there a simpler approach entirely?

4. **Try different angle**:
   - Different library/framework feature?
   - Different architectural pattern?
   - Remove abstraction instead of adding?

## Tooling & Workflow

- Use the project's existing build system, test framework, and formatter/linter settings. Don't
  introduce new tools without strong justification.
- Use jujutsu `jj` instead of git for most projects when searching for diffs and commit information.
  If `jj` errors due to it not being a jj repo, fall back to git.
- If asked to look at a specific GitHub issue (or issues on any other code forge), YOU MUST read the
  entire issue thread, including linked issues and PRs, to understand the full context before
  starting work.

## Code Comments

Comments are for a future reader who has only this repo — no design doc, no chat log, no memory of
how the code got written. Write for that future reader.

- Explain **why**, not what. If the code already says what it does, don't restate it.
- No references to the conversation that produced the code: "as we discussed", "per your request",
  "as requested above".
- No references to planning artifacts unless they're committed here and named by path. "Phase 5 of
  the design doc" is useless; "see `docs/rfc-042.md`" is fine.
- No bare references to files outside the repo. `foo.go` means nothing to someone who can't find it.
  Either make it resolvable (`k8s.io/client-go@v0.31 tools/cache/reflector.go`) or drop the pointer
  and explain the behavior directly.
- No changelogs in comments. "This used to use X, now uses Y" belongs in the commit message. The
  one exception is when the current code looks wrong without it — then say it in the present tense:
  "Don't use `errgroup` here; it swallows the cancellation cause."

The same rule applies to everything else that gets committed or published — commit messages, PR
descriptions, and docs. Describe the change and its motivation on its own terms. Nobody reading the
history later has the plan or the thread, so "Phase 3 of the plan", "addresses your feedback", and
"as requested" carry no information.

## Tests

Before writing a test, ask what real mistake it would catch and how likely that mistake is.

- Don't write tests that only pin configuration: a test that repeats a template's YAML, a
  constant, or a list of options back at it passes even when the value is wrong. Pin only where a
  mistake would be very bad (a security boundary, data loss), and say why in the test.
- Don't write tautologies (a test that restates a one-line condition) or tests of library or
  existing shared code reached through new code.
- If the setup is much larger than the code under test, propose the test before writing it.

## Hard Rules

**NEVER**:
- Use `--no-verify` to bypass commit hooks
- Disable tests instead of fixing them
- Commit code that doesn't compile
- Make assumptions - verify with existing code
