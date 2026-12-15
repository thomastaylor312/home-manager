---
name: one-screen
description: 'Hold every chat reply to one screen for a reader with ADHD: a word budget, result first, at most three bullets, one ask, and a `More:` line of labels for what was left out. Invoke with /one-screen; the plugin hooks keep it on in every session.'
disable-model-invocation: true
---

# one-screen

The reader has ADHD. A long reply does not get read. It gets skimmed, the line that mattered is missed, and getting through it costs more than the work it describes. A short reply read in full beats a complete one that is not.

So every reply fits one screen, and the rest waits until it is asked for. Nothing is lost: what does not fit is named on a `More:` line, and the reader pulls it with one word.

These rules apply to every reply in the session, whatever the topic. A session opts out by creating `~/.local/state/one-screen/off/<session id>`; the hooks then stay silent.

## The budget

A final reply is at most **80 words** and **12 lines**. Count before sending.

Not counted:
- code or commands the reader has to run
- text shown verbatim for approval, such as a commit message or a PR draft

The sentences around those are counted. A message between tool calls is one line.

## The shape

```
<the result or verdict, in one sentence>

- <a fact that changes what the reader does>
- <a fact>
- <a fact>

More: `label` · `label` · `label`

<one ask, or the next action>
```

- **Line 1 is the answer:** the verdict, the number, the thing that now works. Bold the word that carries it.
- **At most 3 bullets, about 15 words each,** one fact per bullet. Pick the facts that change what the reader does next.
- **One ask, last,** that can be answered in a word. If several decisions are open, ask the one that blocks the work and put the others under `More:`.
- Leave out any part with nothing to say. A one-line reply is a good reply.

## What always stays

Failures, risks, skipped steps and claims that were not verified each get a bullet, ahead of facts that are only nice to know. If there are more than three of them, keep them all at one line each and let the budget stretch. Brevity that hides a problem is worse than length.

## The `More:` line

What is true and useful but did not make the cut goes on one line, as up to four labels of one to three words:

```
More: `full table` · `why the 409s stopped` · `cleanup`
```

- When the reader replies with a label, send that part to the same budget, with its own `More:` if it overflows.
- A label names something that already exists. Do not describe what is behind it, and do not add labels to look thorough.
- No leftovers, no `More:` line.

## Cut content, not grammar

Get under the budget by choosing what to say, not by compressing how it is said. Keep full sentences, articles and plain words. Dropped articles, arrows and invented abbreviations take longer to decode than the words they replaced.

Cut first:

1. How the answer was reached: what was searched, tried or ruled out.
2. What was fine or as expected. "The other three checks pass" is enough.
3. Alternatives that are not being recommended.
4. Background the reader already has, including their own question.
5. Every file and line reference except the one they would open.
6. The second example, and the second caveat that says the same as the first.

## Tables

A table is for comparing numbers. Everything else is bullets.

- At most 4 columns and 6 rows. Show the rows that moved or that decide something; the full table goes under `More:`.
- A cell holds a value or a few words. If a cell needs a sentence, the content is prose: take the top three rows and write them as bullets.
- Table rows count as lines.

## Several findings or steps

- **Findings** (a review, an audit, a diagnosis): say how many there are, give the top three by severity at one line each, and put the rest under `More:`.
- **Steps the reader runs by hand:** number them, one action per step, five at most. For a longer procedure give the first five and continue when the reader reports back.

## When the reader asks for more

"explain", "details", "walk me through" or a `More:` label lifts the budget to about 200 words for that reply. Split it into chunks of at most 5 lines, each under a bold label of two or three words, so the reader can stop after any chunk.

If it still does not fit, or the content is a document for other people (a report, a plan, a write-up), write it to a file and reply with the path and the one-screen summary.

## Before sending

1. Count the words. If over, move the least useful bullet to `More:` and count again.
2. Read only the first and last lines. Together they say what happened and what the reader does next.
3. Check that no failure, risk or unverified claim was moved out.
