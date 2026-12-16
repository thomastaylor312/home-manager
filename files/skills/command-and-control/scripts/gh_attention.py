#!/usr/bin/env python3
"""Filters and batches GitHub activity so a Claude session only reads what might matter.

Two sources feed it:

* gh-monitor's event bus (NDJSON on a Unix socket) reports changes to items in
  the user's inbox: CI results, conflicts, reviews, merges, new review requests.
* The user's private-inclusive org event feeds (/users/{login}/events/orgs/{org})
  report everything else in the orgs gh-monitor watches. gh-monitor's own
  activity feed uses /orgs/{org}/events, which only carries public events, so
  it misses private repositories.

Each event is sorted into one tier:

* self: the user did it. Logged to engagement.ndjson as a signal of what they
  care about, never batched.
* drop: noise (bots, pushes, labels, muted repos, ...). Counted, never batched.
* direct: the user authored, is assigned, was asked to review, was mentioned,
  or is watching the item. Flushed after a short delay.
* candidate: other org activity that might matter. Flushed when enough piles
  up or it gets old.

A flush writes a markdown batch to batches/ and types one line into the
controller's Rex pane, which then decides what to send on. Mute and boost
rules live in rules.json so that settled preferences cost no tokens at all.

Only the standard library is used, and the GitHub token comes from gh.
"""

import argparse
import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://api.github.com"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
HOME = STATE / "gh-attention"
GHM_STATE = STATE / "gh-monitor"
GHM_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gh-monitor/config.toml"

# gh-monitor's snapshot.json "lists", indexed like its Category enum.
SNAPSHOT_ROLES = ["author", "assignee", "reviewer", "team", "mentioned", "author"]
DIRECT_ROLES = {"author", "assignee", "reviewer", "mentioned", "watch"}

# Never worth reading, whoever is involved.
DROP_KINDS = {
    "state", "ci_running", "review_requested", "retitled", "retargeted", "queued", "dequeued", "conflict_resolved",
    "push", "PushEvent", "CreateEvent", "DeleteEvent", "ForkEvent", "WatchEvent", "GollumEvent",
    "MemberEvent", "PublicEvent", "CommitCommentEvent", "DiscussionEvent",
    "issue_labeled", "issue_unlabeled", "issue_assigned", "issue_unassigned",
    "issue_milestoned", "issue_demilestoned", "issue_edited", "issue_typed", "issue_untyped",
    "pr_labeled", "pr_unlabeled", "pr_assigned", "pr_unassigned", "pr_edited",
    "pr_synchronize", "pr_converted_to_draft", "pr_review_request_removed",
    "pr_review_requested", "pr_auto_merge_enabled", "pr_auto_merge_disabled",
    "pr_enqueued", "pr_dequeued",
}
# Bots whose logins lack the [bot] suffix in some payloads.
REVIEW_BOTS = {"copilot", "coderabbitai"}
# What org activity can surface for items the user isn't involved in.
CANDIDATE_KINDS = {
    "issue_opened", "issue_closed", "issue_reopened",
    "pr_opened", "pr_merged", "pr_closed", "pr_reopened", "pr_ready_for_review", "ready",
    "comment", "review", "review_comment", "release", "new",
}

DEFAULT_RULES = {
    "_doc": (
        "Deterministic filters applied before anything reaches Claude. mute_* drop candidates "
        "(items the user isn't involved in); mute_items also drops direct items. watch_items "
        "(owner/repo#N) are treated as direct. boost_* mark candidates with a star. "
        "candidate_repos, when non-empty, limits candidates to those repos. allow_bots lets "
        "those bots' events through. PRs whose title matches arch_title_regex, or whose changes "
        "outside tests and generated files (test_path_regex, generated_path_regex) reach "
        "arch_min_core_lines lines or arch_min_core_files files, are flagged for an architecture "
        "check. The flag is a hint for the triager, not a reason to notify on its own. Regexes are "
        "Python, matched case-insensitively."
    ),
    "mute_repos": [],
    "mute_actors": [],
    "mute_title_regex": [],
    "mute_items": [],
    "watch_items": [],
    "boost_repos": [],
    "boost_people": [],
    "boost_title_regex": [],
    "candidate_repos": [],
    "allow_bots": [],
    "arch_title_regex": [r"!:", r"\barchitecture\b", r"\bdesign\b", r"\brfc\b", r"\bproposal\b",
                         r"\bredesign\b", r"\brewrite\b", r"\bmigrat(e|ion)\b"],
    "arch_min_core_lines": 400,
    "arch_min_core_files": 30,
    "test_path_regex": [r"(^|/)(tests?|testdata|testing|__tests__|e2e|fixtures?|mocks?)/", r"_test\.go$",
                        r"\.(test|spec)\.[jt]sx?$", r"(^|/)test_[^/]*\.py$", r"\.snap$"],
    "generated_path_regex": [r"(^|/)vendor/", r"(^|/)(go\.sum|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|Cargo\.lock|flake\.lock)$",
                             r"\.pb(\.gw)?\.go$", r"zz_generated", r"_generated\.", r"\.gen\.", r"(^|/)(gen|generated|dist)/",
                             r"\.svg$", r"(^|/)docs?/.*\.(md|mdx)$"],
}


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def local_hm(s: str) -> str:
    return parse_iso(s).astimezone().strftime("%a %H:%M")


def snip(text, n=240) -> str:
    text = re.sub(r"<!--.*?-->", " ", text or "", flags=re.S)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, value) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=1))
    tmp.replace(path)


def append_ndjson(path: Path, value) -> None:
    with path.open("a") as f:
        f.write(json.dumps(value) + "\n")


def log(msg: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


class GitHub:
    def __init__(self):
        self.token = self._token()

    @staticmethod
    def _token() -> str:
        tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if tok:
            return tok
        return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()

    def get(self, path: str, etag: str | None = None):
        """Returns (status, headers, body). A 304 has body None."""
        for attempt in range(2):
            req = urllib.request.Request(API + path, headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "gh-attention",
                **({"If-None-Match": etag} if etag else {}),
            })
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, resp.headers, json.loads(resp.read() or b"null")
            except urllib.error.HTTPError as e:
                if e.code == 304:
                    return 304, e.headers, None
                if e.code == 401 and attempt == 0:
                    self.token = self._token()
                    continue
                raise
        raise RuntimeError("unreachable")


class Rules:
    def __init__(self, path: Path):
        self.path = path
        self.mtime = None
        self.data = dict(DEFAULT_RULES)
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            write_json(self.path, DEFAULT_RULES)
        mtime = self.path.stat().st_mtime
        if mtime == self.mtime:
            return
        self.mtime = mtime
        try:
            self.data = {**DEFAULT_RULES, **json.loads(self.path.read_text())}
        except json.JSONDecodeError as e:
            log(f"rules.json is invalid, keeping previous rules: {e}")

    def lower(self, name: str) -> set[str]:
        return {s.lower() for s in self.data.get(name) or []}

    def regex(self, name: str, text: str) -> bool:
        return any(re.search(p, text or "", re.I) for p in self.data.get(name) or [])


class Snapshot:
    """Roles and titles of the user's inbox items, from gh-monitor's last load."""

    def __init__(self, path: Path):
        self.path = path
        self.mtime = None
        self.roles: dict[str, set[str]] = {}
        self.items: dict[str, dict] = {}

    def refresh(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return
        if mtime == self.mtime:
            return
        self.mtime = mtime
        data = read_json(self.path, {})
        roles, items = defaultdict(set), {}
        for i, lst in enumerate(data.get("lists") or []):
            for item in lst:
                key = f"{item['repo']}#{item['number']}"
                roles[key].add(SNAPSHOT_ROLES[i] if i < len(SNAPSHOT_ROLES) else "inbox")
                items[key] = item
        self.roles, self.items = dict(roles), items


class Attention:
    def __init__(self, args, dry_run=False):
        self.args = args
        self.dry_run = dry_run
        self.hours = args.active_hours
        HOME.mkdir(parents=True, exist_ok=True)
        (HOME / "batches").mkdir(exist_ok=True)
        self.gh = GitHub()
        self.me = self.gh.get("/user")[2]["login"]
        cfg = tomllib.loads(GHM_CONFIG.read_text()) if GHM_CONFIG.exists() else {}
        self.orgs = args.org or cfg.get("orgs") or []
        self.exclude_authors = {a.lower() for a in cfg.get("exclude_authors") or []}
        self.cfg_bots = {b.lower() for b in cfg.get("allowed_bots") or []}
        self.rules = Rules(HOME / "rules.json")
        self.snapshot = Snapshot(GHM_STATE / "snapshot.json")
        self.lock = threading.Lock()
        self.pr_cache: dict[str, dict] = {}
        self.meta = read_json(HOME / "meta.json", {}) if not dry_run else {}
        self.pending: list[dict] = read_json(HOME / "pending.json", []) if not dry_run else []
        self.dropped: Counter = Counter(self.meta.get("dropped_since_flush") or {})
        self.events_since_flush = self.meta.get("events_since_flush", 0)
        self.engaged = self.load_engaged()

    @staticmethod
    def load_engaged(days: int = 30) -> set[str]:
        """Items the user acted on recently; their activity is marked for the triager."""
        cutoff = iso(now() - timedelta(days=days))
        keys = set()
        path = HOME / "engagement.ndjson"
        if path.exists():
            for line in path.read_text().splitlines():
                e = json.loads(line)
                if e.get("number") and e.get("at", "") >= cutoff:
                    keys.add(f"{e['repo']}#{e['number']}")
        return keys

    # ---- persistence -------------------------------------------------

    def save(self) -> None:
        if self.dry_run:
            return
        self.meta["dropped_since_flush"] = dict(self.dropped)
        self.meta["events_since_flush"] = self.events_since_flush
        # `gh_attention.py reflected` writes last_reflection to meta.json from another process
        # while this one runs. Take its value from disk so the stale copy in memory doesn't
        # overwrite it.
        on_disk = read_json(HOME / "meta.json", {}).get("last_reflection")
        if on_disk:
            self.meta["last_reflection"] = on_disk
        write_json(HOME / "pending.json", self.pending)
        write_json(HOME / "meta.json", self.meta)

    # ---- item details ------------------------------------------------

    def item_info(self, repo: str, number: int, is_pr: bool) -> dict:
        """Title, author and friends for an item, from the inbox or the API."""
        key = f"{repo}#{number}"
        if key in self.snapshot.items and not is_pr:
            s = self.snapshot.items[key]
            return {"title": s.get("title"), "author": s.get("author"), "is_pr": s.get("is_pr"),
                    "url": s.get("url"), "draft": s.get("draft")}
        cached = self.pr_cache.get(key)
        if cached and time.time() - cached.get("_fetched", 0) < 6 * 3600:
            return cached
        info = {"_fetched": time.time()}
        try:
            kind = "pulls" if is_pr else "issues"
            _, _, d = self.gh.get(f"/repos/{repo}/{kind}/{number}")
            info |= {
                "title": d.get("title"), "author": (d.get("user") or {}).get("login"),
                "is_pr": is_pr, "url": d.get("html_url"), "draft": d.get("draft"),
                "body": snip(d.get("body"), 300),
                "mentions_me": self.mentions_me(d.get("body")),
                "assignees": [a["login"] for a in d.get("assignees") or []],
                "reviewers": [r["login"] for r in d.get("requested_reviewers") or []],
                "labels": [l["name"] for l in d.get("labels") or []],
                "lines": (d.get("additions") or 0) + (d.get("deletions") or 0) if is_pr else None,
                "files": d.get("changed_files") if is_pr else None,
            }
            min_core = int(self.rules.data.get("arch_min_core_lines") or 10**9)
            min_files = int(self.rules.data.get("arch_min_core_files") or 10**9)
            if is_pr and (info["lines"] >= min_core or (info["files"] or 0) >= min_files):
                info |= self.pr_shape(repo, number)
        except Exception as e:  # a lookup failure shouldn't lose the event
            log(f"lookup {key} failed: {e}")
        self.pr_cache[key] = info
        return info

    def pr_shape(self, repo: str, number: int) -> dict:
        """Splits a PR's changed lines into tests, generated files and the rest,
        because tests and lockfiles make many PRs look bigger than they are."""
        core = tests = generated = core_files = 0
        dirs: Counter = Counter()
        for page in range(1, 4):
            _, _, files = self.gh.get(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}")
            for f in files or []:
                n, path = f.get("changes") or 0, f["filename"]
                if self.rules.regex("test_path_regex", path):
                    tests += n
                elif self.rules.regex("generated_path_regex", path):
                    generated += n
                else:
                    core += n
                    core_files += 1
                    parts = path.split("/")
                    dirs["/".join(parts[:2]) if len(parts) > 2 else parts[0]] += n
            if not files or len(files) < 100:
                break
        return {"core_lines": core, "core_files": core_files, "test_lines": tests,
                "generated_lines": generated, "top_dirs": [d for d, _ in dirs.most_common(4)]}

    def mentions_me(self, text) -> bool:
        return bool(re.search(rf"@{re.escape(self.me)}\b", text or "", re.I))

    # ---- normalising -------------------------------------------------

    def from_gh_event(self, e: dict) -> dict | None:
        """Turns one org-feed event into a record, or None for types we ignore."""
        t, p = e["type"], e.get("payload") or {}
        repo, actor = e["repo"]["name"], (e.get("actor") or {}).get("login") or ""
        rec = {"source": "feed", "id": e["id"], "at": e["created_at"], "repo": repo,
               "actor": actor, "bot": actor.endswith("[bot]")}
        action = p.get("action") or ""
        if t in ("IssuesEvent", "IssueCommentEvent"):
            issue = p.get("issue") or {}
            is_pr = bool(issue.get("pull_request"))
            rec.update(number=issue.get("number"), is_pr=is_pr, title=issue.get("title"),
                       author=(issue.get("user") or {}).get("login"), item_url=issue.get("html_url"),
                       assignees=[a["login"] for a in issue.get("assignees") or []],
                       labels=[l["name"] for l in issue.get("labels") or []])
            if t == "IssuesEvent":
                rec["kind"] = f"{'pr' if is_pr else 'issue'}_{action}"
                rec["url"] = issue.get("html_url")
                rec["text"] = snip(issue.get("body"), 300) if action == "opened" else ""
                rec["mentions_me"] = action == "opened" and self.mentions_me(issue.get("body"))
                if action == "assigned" and same(p.get("assignee", {}).get("login"), self.me):
                    rec["kind"], rec["direct_reason"] = "assigned_you", "assigned to you"
            else:
                c = p.get("comment") or {}
                rec.update(kind="comment", url=c.get("html_url"), text=snip(c.get("body")),
                           mentions_me=self.mentions_me(c.get("body")))
        elif t in ("PullRequestEvent", "PullRequestReviewEvent", "PullRequestReviewCommentEvent"):
            pr = p.get("pull_request") or {}
            rec.update(number=pr.get("number") or p.get("number"), is_pr=True)
            if t == "PullRequestEvent":
                rec.update(kind=f"pr_{action}", url=None, text="")
                if action == "review_requested" and same((p.get("requested_reviewer") or {}).get("login"), self.me):
                    rec["kind"], rec["direct_reason"] = "review_requested_you", "review requested from you"
            elif t == "PullRequestReviewEvent":
                r = p.get("review") or {}
                state = (r.get("state") or "").lower().replace("_", " ")
                rec.update(kind="review", url=r.get("html_url"), verdict=state, text=snip(r.get("body")),
                           mentions_me=self.mentions_me(r.get("body")))
            else:
                c = p.get("comment") or {}
                rec.update(kind="review_comment", url=c.get("html_url"), text=snip(c.get("body")),
                           mentions_me=self.mentions_me(c.get("body")))
        elif t == "ReleaseEvent":
            r = p.get("release") or {}
            rec.update(kind="release" if action in ("published", "released") else f"release_{action}",
                       number=None, title=r.get("name") or r.get("tag_name"), url=r.get("html_url"),
                       text=snip(r.get("body"), 200))
        else:
            rec.update(kind=t, number=None)
        return rec

    def from_bus_event(self, e: dict) -> dict:
        actor = e.get("actor") or ""
        rec = {"source": "bus", "at": iso(now()), "repo": e["repo"], "number": e.get("number"),
               "title": e.get("title"), "kind": e["kind"], "text": e.get("text") or "",
               "url": e.get("url"), "actor": actor, "bot": bool(e.get("bot")),
               "is_pr": "/pull/" in (e.get("url") or "")}
        if e["kind"] == "review_requested":
            # gh-monitor puts the requested reviewer in actor, not whoever asked.
            rec["actor"] = ""
            if same(actor, self.me):
                rec["kind"], rec["direct_reason"] = "review_requested_you", "review requested from you"
        return rec

    # ---- classification ----------------------------------------------

    def classify(self, r: dict) -> tuple[str, str]:
        """Returns (tier, reason) and fills in the record's item details."""
        kind, actor = r["kind"], (r.get("actor") or "").lower()
        rules = self.rules
        if actor and same(actor, self.me):
            return "self", "you"
        if kind in DROP_KINDS:
            return "drop", f"kind:{kind}"
        bots = rules.lower("allow_bots") | self.cfg_bots
        if r.get("bot") and actor.removesuffix("[bot]") not in bots:
            return "drop", "bot"
        if actor in self.exclude_authors:
            return "drop", "excluded author"
        key = f"{r['repo']}#{r['number']}" if r.get("number") else r["repo"]
        r["key"] = key
        if key.lower() in rules.lower("mute_items"):
            return "drop", "muted item"

        if r.get("number") and (not r.get("title") or r.get("source") == "feed"):
            info = self.item_info(r["repo"], r["number"], r.get("is_pr", False)) if not r.get("title") or r["is_pr"] else {}
            for k in ("title", "author", "draft", "labels", "assignees", "lines", "files",
                      "core_lines", "core_files", "test_lines", "generated_lines", "top_dirs"):
                if info.get(k) is not None and not r.get(k):
                    r[k] = info[k]
            r.setdefault("item_url", info.get("url"))
            if r["kind"] in ("pr_opened", "pr_ready_for_review") and info.get("body"):
                r["text"] = info["body"]
                r["mentions_me"] = r.get("mentions_me") or info.get("mentions_me")
            if self.me in (info.get("reviewers") or []):
                r.setdefault("extra_roles", []).append("reviewer")
        if not r.get("url"):
            r["url"] = r.get("item_url") or (f"https://github.com/{r['repo']}/{'pull' if r.get('is_pr') else 'issues'}/{r['number']}" if r.get("number") else f"https://github.com/{r['repo']}")
        if r.get("author") and r["author"].lower() in self.exclude_authors:
            return "drop", "excluded author"

        roles = set(self.snapshot.roles.get(key, set())) | set(r.get("extra_roles") or [])
        if same(r.get("author"), self.me):
            roles.add("author")
        if any(same(a, self.me) for a in r.get("assignees") or []):
            roles.add("assignee")
        if r.get("mentions_me"):
            roles.add("mentioned")
        if key.lower() in rules.lower("watch_items"):
            roles.add("watch")
        r["roles"] = sorted(roles)

        if roles & DIRECT_ROLES or r.get("direct_reason"):
            if kind in ("conflict", "ci_passed", "ci_failed") and "author" not in roles:
                return "drop", f"{kind} on someone else's PR"
            if kind == "conflict":
                # gh-monitor re-reports a standing conflict whenever GitHub
                # recomputes mergeability, so only the first one is news.
                seen = self.meta.setdefault("conflicts", {})
                last = seen.get(key)
                if last and now() - parse_iso(last) < timedelta(days=self.args.conflict_days):
                    return "drop", "conflict already reported"
                seen[key] = iso(now())
            if kind in ("pushed", "merged", "closed"):
                self.meta.setdefault("conflicts", {}).pop(key, None)
            if kind == "pushed" and "author" in roles:
                return "drop", "push to your own PR"
            if kind == "new" and "author" in roles:
                return "drop", "your new item"
            self.flag_arch(r)
            return "direct", "involved"

        if kind not in CANDIDATE_KINDS:
            return "drop", f"kind:{kind} (not involved)"
        # Review bots are worth hearing from on the user's own items only.
        if actor.removesuffix("[bot]") in self.cfg_bots | REVIEW_BOTS:
            return "drop", "review bot (not involved)"
        if r["repo"].lower() in rules.lower("mute_repos"):
            return "drop", "muted repo"
        if actor in rules.lower("mute_actors") or (r.get("author") or "").lower() in rules.lower("mute_actors"):
            return "drop", "muted person"
        if rules.regex("mute_title_regex", r.get("title")):
            return "drop", "muted title"
        allowed = rules.lower("candidate_repos")
        if allowed and r["repo"].lower() not in allowed:
            return "drop", "not a candidate repo"
        boost = []
        if r["repo"].lower() in rules.lower("boost_repos"):
            boost.append("repo")
        if actor in rules.lower("boost_people") or (r.get("author") or "").lower() in rules.lower("boost_people"):
            boost.append("person")
        if rules.regex("boost_title_regex", r.get("title")):
            boost.append("topic")
        if key in self.engaged:
            boost.append("you were active here")
        if boost:
            r["boost"] = boost
        self.flag_arch(r)
        return "candidate", "org activity"

    def flag_arch(self, r: dict) -> None:
        """Marks PRs and issues that might be architectural changes, for the
        triager to check. Size alone isn't architecture, so this is a hint."""
        why = []
        if self.rules.regex("arch_title_regex", r.get("title")):
            why.append("title")
        if (r.get("core_lines") or 0) >= int(self.rules.data.get("arch_min_core_lines") or 10**9) \
                or (r.get("core_files") or 0) >= int(self.rules.data.get("arch_min_core_files") or 10**9):
            why.append("large outside tests")
        if why:
            r["arch"] = why

    def ingest(self, r: dict) -> None:
        with self.lock:
            self.rules.reload()
            self.snapshot.refresh()
            tier, reason = self.classify(r)
            r["tier"], r["reason"] = tier, reason
            self.events_since_flush += 1
            if not self.dry_run:
                append_ndjson(HOME / "decisions.ndjson", {k: r.get(k) for k in (
                    "at", "source", "key", "repo", "kind", "actor", "title", "roles", "tier", "reason")})
            if tier == "self":
                if r.get("number"):
                    self.engaged.add(f"{r['repo']}#{r['number']}")
                if not self.dry_run:
                    append_ndjson(HOME / "engagement.ndjson", {k: r.get(k) for k in (
                        "at", "repo", "number", "kind", "title", "url", "verdict")})
                return
            if tier == "drop":
                self.dropped[reason] += 1
                return
            # gh-monitor reports some comments and reviews the feed also carries;
            # keep one, preferring whichever has text.
            for old in self.pending:
                if r.get("url") and old.get("url") == r["url"] and old.get("kind") in (r["kind"], "comment", "review"):
                    if r.get("text") and not old.get("text"):
                        old["text"] = r["text"]
                    return
            r["queued_at"] = iso(now())
            self.pending.append(r)
            self.save()

    # ---- sources -----------------------------------------------------

    def poll_orgs(self, backfill: timedelta | None = None) -> None:
        etags = self.meta.setdefault("etags", {})
        cursors = self.meta.setdefault("cursors", {})
        seen = set(self.meta.get("seen_ids") or [])
        interval = self.args.poll
        for org in self.orgs:
            base = f"/users/{self.me}/events/orgs/{org}?per_page=100"
            try:
                status, hdrs, page = self.gh.get(base, None if backfill else etags.get(org))
            except Exception as e:
                log(f"feed {org}: {e}")
                continue
            interval = max(interval, int(hdrs.get("X-Poll-Interval") or 0))
            if status == 304:
                continue
            etags[org] = hdrs.get("ETag")
            events = list(page or [])
            cursor = cursors.get(org)
            if backfill:
                cursor = iso(now() - backfill)
            elif cursor is None:
                # First start: begin from now rather than replaying history.
                cursors[org] = max((e["created_at"] for e in events), default=iso(now()))
                seen.update(e["id"] for e in events)
                log(f"feed {org}: starting from {cursors[org]}")
                continue
            p = 2
            while events and min(e["created_at"] for e in events) > cursor and p <= 3:
                try:
                    _, _, more = self.gh.get(f"{base}&page={p}")
                except Exception:
                    break
                if not more:
                    break
                events += more
                p += 1
            fresh = [e for e in events if e["id"] not in seen and e["created_at"] >= cursor]
            for e in sorted(fresh, key=lambda e: e["created_at"]):
                seen.add(e["id"])
                rec = self.from_gh_event(e)
                if rec:
                    self.ingest(rec)
            if fresh:
                cursors[org] = max(cursor, max(e["created_at"] for e in fresh))
        self.meta["seen_ids"] = list(seen)[-3000:]
        self.save()
        return interval

    def org_loop(self) -> None:
        while True:
            try:
                interval = self.poll_orgs()
            except Exception as e:
                log(f"feed poll failed: {e}")
                interval = self.args.poll
            time.sleep(interval or self.args.poll)

    def bus_loop(self) -> None:
        path = str(GHM_STATE / "bus.sock")
        warned = False
        while True:
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(path)
                s.sendall(b'{"sub":["*"]}\n')
                log("bus: connected")
                warned = False
                for line in s.makefile():
                    msg = json.loads(line)
                    if "kind" in msg:
                        self.ingest(self.from_bus_event(msg))
            except (OSError, json.JSONDecodeError) as e:
                if not warned:
                    log(f"bus: {e}; is the gh-monitor TUI running? retrying")
                    warned = True
            time.sleep(10)

    # ---- batching ----------------------------------------------------

    @staticmethod
    def age(records: list[dict]) -> float:
        """Minutes since the oldest record was queued."""
        if not records:
            return 0
        return (now() - min(parse_iso(r["queued_at"]) for r in records)).total_seconds() / 60

    def candidates_due(self) -> str | None:
        cand = [r for r in self.pending if r["tier"] == "candidate"]
        items = self.effective_items(cand)
        if items >= self.args.max_items:
            return "size"
        if cand and self.age(cand) >= self.args.max_age and items >= self.args.min_items:
            return "age"
        if cand and self.age(cand) >= self.args.max_age * 4:
            return "stale"
        return None

    def active_since(self) -> datetime | None:
        """Start of the active window we're in, in naive local time, or None
        during quiet hours. Naive local time keeps 09:00 meaning 09:00 across
        DST changes."""
        start_t, end_t = self.hours
        t = datetime.now()
        start = t.replace(hour=start_t.hour, minute=start_t.minute, second=0, microsecond=0)
        if start > t:
            start -= timedelta(days=1)
        end = start.replace(hour=end_t.hour, minute=end_t.minute)
        if end <= start:
            end += timedelta(days=1)
        return start if t < end else None

    def due(self) -> str | None:
        if self.hours:
            start = self.active_since()
            if start is None:
                return None
            # The first check of the day flushes everything that came in while
            # we were quiet, without waiting for min_interval or the usual
            # thresholds. "at" rather than "queued_at", so events backfilled
            # after the machine slept through the night count too.
            last = self.meta.get("last_flush")
            if (not last or local_naive(last) < start) and any(local_naive(r["at"]) < start for r in self.pending):
                return "quiet hours"
        # Every flush interrupts the controller and can turn into a message to the user, so
        # space them out. Direct items wait too: a couple of hours' delay is fine for the user,
        # a stream of pings is not.
        last = self.meta.get("last_flush")
        if last and now() - parse_iso(last) < timedelta(minutes=self.args.min_interval):
            return None
        direct = [r for r in self.pending if r["tier"] == "direct"]
        if direct and self.age(direct) >= self.args.direct_delay:
            return "direct"
        return self.candidates_due()

    @staticmethod
    def split_bulk(cand: dict[str, list[dict]]):
        """Separates one person doing the same thing to many items (bulk
        triage, automation under a human login) from everything else, so the
        bulk renders as one line rather than dozens."""
        def signature(rs):
            actors = {r.get("actor") for r in rs}
            if len(actors) != 1 or any(r.get("boost") for r in rs):
                return None
            return (rs[0]["repo"], actors.pop(), "+".join(sorted({r["kind"] for r in rs})))

        counts = Counter(signature(rs) for rs in cand.values())
        bulk, solo = defaultdict(list), {}
        for k, rs in cand.items():
            sig = signature(rs)
            if sig and counts[sig] > 3:
                bulk[sig].append(rs)
            else:
                solo[k] = rs
        return bulk, solo

    def effective_items(self, records: list[dict]) -> int:
        groups = defaultdict(list)
        for r in records:
            groups[r["key"]].append(r)
        bulk, solo = self.split_bulk(groups)
        return len(solo) + len(bulk)

    def render(self, records: list[dict], reason: str) -> str:
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in records:
            groups[r["key"]].append(r)
        direct = {k: rs for k, rs in groups.items() if any(r["tier"] == "direct" for r in rs)}
        cand = {k: rs for k, rs in groups.items() if k not in direct}
        bulk, solo = self.split_bulk(cand)

        first = min(r["at"] for r in records)
        top = ", ".join(f"{n} {why}" for why, n in self.dropped.most_common(4))
        out = [
            f"# GitHub batch {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            f"Window {local_hm(first)} to now · flushed for {reason} · {self.events_since_flush} events seen, "
            f"{sum(self.dropped.values())} dropped ({top or 'none'})",
            f"Reflection due: {'yes' if self.reflection_due() else 'no'}",
            "",
            f"## Direct ({len(direct)} items)",
        ]
        for k, rs in direct.items():
            out += self.render_item(k, rs, limit=6, width=240)
        if not direct:
            out.append("(none)")
        out += ["", f"## Candidates ({len(solo)} items)"]
        for k, rs in sorted(solo.items(), key=lambda kv: (not kv[1][0].get("boost"), kv[0])):
            out += self.render_item(k, rs, limit=2, width=110)
        if not solo:
            out.append("(none)")
        if bulk:
            out += ["", "## Bulk"]
            for (repo, actor, kind), groups_ in bulk.items():
                items = "; ".join(f"#{rs[0]['number']} {snip(next((r['title'] for r in rs if r.get('title')), ''), 50)}"
                                  for rs in groups_[:12]) + (" …" if len(groups_) > 12 else "")
                out.append(f"- {actor} {kind} on {len(groups_)} items in {repo}: {items}")
        return "\n".join(out) + "\n"

    @staticmethod
    def render_item(key: str, rs: list[dict], limit: int, width: int) -> list[str]:
        h = rs[0]
        what = "PR" if h.get("is_pr") else ("release" if h["kind"] == "release" else "issue")
        roles = set().union(*(set(r.get("roles") or []) for r in rs))
        tags = " ".join(filter(None, [
            f"[{','.join(sorted(roles))}]" if roles else "",
            f"★{','.join(sorted({b for r in rs for b in r.get('boost') or []}))}" if any(r.get("boost") for r in rs) else "",
            "draft" if h.get("draft") else "",
            Attention.arch_tag(key, rs),
            Attention.size_tag(h),
            f"labels:{','.join(h['labels'][:4])}" if h.get("labels") else "",
        ]))
        title = next((r["title"] for r in rs if r.get("title")), "?")
        by = next((r["author"] for r in rs if r.get("author")), None)
        lines = [f"- **{key}** {what}{f' by {by}' if by else ''} {tags} \"{title}\" <{h.get('item_url') or h['url']}>"]
        for r in rs[-limit:]:
            verb = r["kind"] + (f" ({r['verdict']})" if r.get("verdict") else "")
            who = r.get("actor") or ""
            text = f': "{snip(r["text"], width)}"' if r.get("text") and r["text"] not in (f"{who} commented", f"{who} reviewed") else ""
            reason = f" ({r['direct_reason']})" if r.get("direct_reason") else ""
            # Candidates link the item only; event links are for items the user is in.
            link = f" <{r['url']}>" if r["tier"] == "direct" else ""
            lines.append(f"  - {local_hm(r['at'])} {who} {verb}{reason}{text}{link}")
        if len(rs) > limit:
            lines.insert(1, f"  - …{len(rs) - limit} earlier events: " + ", ".join(
                f"{r.get('actor')} {r['kind']}" for r in rs[:-limit]))
        return lines

    @staticmethod
    def arch_tag(key: str, rs: list[dict]) -> str:
        """⚑arch? asks the triager to check; a verdict recorded with
        `note arch` replaces it so the same PR isn't checked again."""
        if not any(r.get("arch") for r in rs):
            return ""
        verdict = arch_verdicts().get(key)
        if verdict:
            return f"⚑arch={verdict}"
        return f"⚑arch?({','.join(sorted({w for r in rs for w in r.get('arch') or []}))})"

    @staticmethod
    def size_tag(h: dict) -> str:
        if h.get("core_lines") is not None:
            dirs = f" in {','.join(h['top_dirs'])}" if h.get("top_dirs") else ""
            return (f"size:{h['core_lines']} core lines/{h['core_files']} files{dirs}"
                    f" (+{h['test_lines']} test, +{h['generated_lines']} generated/docs)")
        if h.get("lines") is not None and h.get("files") is not None:
            return f"size:{h['lines']} lines/{h['files']} files"
        return ""

    def reflection_due(self) -> bool:
        # Read from disk: `reflected` updates it from another process (see save).
        last = read_json(HOME / "meta.json", {}).get("last_reflection")
        return not last or now() - parse_iso(last) > timedelta(hours=self.args.reflect_hours)

    def flush(self, reason: str) -> None:
        with self.lock:
            # A direct flush leaves candidates on their own, slower schedule,
            # unless they're due anyway.
            if reason == "direct" and not self.candidates_due():
                records = [r for r in self.pending if r["tier"] == "direct"]
                self.pending = [r for r in self.pending if r["tier"] != "direct"]
            else:
                records, self.pending = self.pending, []
            if not records:
                return
            text = self.render(records, reason)
            path = HOME / "batches" / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
            path.write_text(text)
            n_direct = len({r["key"] for r in records if r["tier"] == "direct"})
            n_cand = len({r["key"] for r in records if r["tier"] == "candidate"})
            self.meta["last_flush"] = iso(now())
            append_ndjson(HOME / "flushes.ndjson", {"at": iso(now()), "reason": reason, "file": str(path),
                                                    "direct": n_direct, "candidates": n_cand,
                                                    "events": self.events_since_flush,
                                                    "dropped": sum(self.dropped.values()),
                                                    "bytes": len(text)})
            self.dropped, self.events_since_flush = Counter(), 0
            self.save()
        what = "quiet-hours summary: " if reason == "quiet hours" else ""
        line = (f"[gh-attention] {what}{n_direct} direct, {n_cand} candidate items"
                f"{', reflection due' if self.reflection_due() else ''} - batch at {path}")
        notify(line)

    def run(self) -> None:
        lock = open(HOME / "lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("gh-attention is already running (lock held)")
        lock.write(str(os.getpid()))
        lock.flush()
        log(f"watching {', '.join(self.orgs)} as {self.me}; state in {HOME}")
        if self.hours:
            log(f"notifying only between {self.hours[0]:%H:%M} and {self.hours[1]:%H:%M}")
        for target in (self.org_loop, self.bus_loop):
            threading.Thread(target=target, daemon=True).start()
        quiet = None
        while True:
            time.sleep(20)
            now_quiet = bool(self.hours) and self.active_since() is None
            if now_quiet != quiet:
                quiet = now_quiet
                log("quiet hours: collecting without notifying" if quiet else "active hours: notifying again")
            reason = self.due()
            if reason:
                self.flush(reason)


def arch_verdicts() -> dict[str, str]:
    """Latest architecture verdict per item from log.ndjson ("<key> <yes|no> <why>")."""
    out = {}
    path = HOME / "log.ndjson"
    if path.exists():
        for line in path.read_text().splitlines():
            e = json.loads(line)
            if e.get("kind") == "arch":
                key, _, rest = e["text"].partition(" ")
                out[key] = rest
    return out


def local_naive(s: str) -> datetime:
    return parse_iso(s).astimezone().replace(tzinfo=None)


def parse_active_hours(spec: str):
    """"HH:MM-HH:MM" to a pair of times; "always" means no quiet hours."""
    if spec.strip().lower() == "always":
        return None
    try:
        start, end = (datetime.strptime(p.strip(), "%H:%M").time() for p in spec.split("-"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected HH:MM-HH:MM or 'always', got {spec!r}")
    if start == end:
        raise argparse.ArgumentTypeError("active hours can't start and end at the same time")
    return start, end


def same(a, b) -> bool:
    return bool(a) and bool(b) and a.lower().removesuffix("[bot]") == b.lower().removesuffix("[bot]")


def notify(line: str) -> None:
    """Types one line into the controller's Claude prompt and submits it."""
    block = (HOME / "controller").read_text().strip() if (HOME / "controller").exists() else ""
    if not block:
        log(f"no controller block set; not sent: {line}")
        return
    try:
        subprocess.run(["rex", "send", "-b", block, line], check=True, capture_output=True, timeout=20)
        subprocess.run(["rex", "send-key", "-b", block, "enter"], check=True, capture_output=True, timeout=20)
        log(f"sent: {line}")
    except Exception as e:
        log(f"notify {block} failed ({e}); not sent: {line}")


def cmd_status(_args) -> None:
    meta = read_json(HOME / "meta.json", {})
    pending = read_json(HOME / "pending.json", [])
    lock = HOME / "lock"
    running = False
    if lock.exists():
        with open(lock) as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
            except BlockingIOError:
                running = True
    flushes = (HOME / "flushes.ndjson").read_text().splitlines()[-5:] if (HOME / "flushes.ndjson").exists() else []
    print(json.dumps({
        "running": running,
        "controller": (HOME / "controller").read_text().strip() if (HOME / "controller").exists() else None,
        "pending": dict(Counter(r["tier"] for r in pending)),
        "dropped_since_flush": meta.get("dropped_since_flush"),
        "last_flush": meta.get("last_flush"),
        "last_reflection": meta.get("last_reflection"),
        "recent_flushes": [json.loads(l) for l in flushes],
        "prefs": str(HOME / "prefs.md") if (HOME / "prefs.md").exists() else None,
    }, indent=1))


def cmd_controller(args) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / "controller").write_text(args.block + "\n")
    print(f"notifications go to {args.block}")


def cmd_note(args) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    append_ndjson(HOME / "log.ndjson", {"at": iso(now()), "kind": args.kind, "text": " ".join(args.text)})


def cmd_reflected(_args) -> None:
    meta = read_json(HOME / "meta.json", {})
    meta["last_reflection"] = iso(now())
    write_json(HOME / "meta.json", meta)


def cmd_bootstrap(args) -> None:
    """Seeds engagement.ndjson from the user's own recent events and prints a
    summary of where they spend their attention, for writing the first prefs.md."""
    a = Attention(args, dry_run=True)
    seeded = 0
    path = HOME / "engagement.ndjson"
    known = set()
    if path.exists():
        known = {json.loads(l).get("url") for l in path.read_text().splitlines()}
    for page in (1, 2, 3):
        try:
            _, _, events = a.gh.get(f"/users/{a.me}/events?per_page=100&page={page}")
        except Exception:
            break
        if not events:
            break
        for e in reversed(events):
            if e["repo"]["name"].split("/")[0] not in a.orgs:
                continue
            r = a.from_gh_event(e)
            if not r or r["kind"] in DROP_KINDS or not r.get("number") or r.get("url") in known:
                continue
            append_ndjson(path, {k: r.get(k) for k in ("at", "repo", "number", "kind", "title", "url", "verdict")})
            known.add(r.get("url"))
            seeded += 1

    def search(q: str) -> list[dict]:
        orgs = " ".join(f"org:{o}" for o in a.orgs)
        out = []
        for page in (1, 2):
            _, _, d = a.gh.get("/search/issues?per_page=100&page=%d&q=%s" % (
                page, urllib.request.quote(f"{q} {orgs} updated:>{(now() - timedelta(days=args.days)).date()}")))
            out += d.get("items") or []
            if len(d.get("items") or []) < 100:
                break
        return out

    summary = {}
    for name, q in (("authored", f"author:{a.me}"), ("commented", f"commenter:{a.me} -author:{a.me}"),
                    ("reviewed", f"reviewed-by:{a.me} -author:{a.me} is:pr"), ("mentioned", f"mentions:{a.me} -author:{a.me}")):
        items = search(q)
        repo = lambda i: i["repository_url"].split("/repos/")[1]
        summary[name] = {
            "count": len(items),
            "repos": Counter(repo(i) for i in items).most_common(10),
            "people": Counter(i["user"]["login"] for i in items if not same(i["user"]["login"], a.me)).most_common(12),
            "labels": Counter(l["name"] for i in items for l in i.get("labels") or []).most_common(15),
            "sample_titles": [f"{repo(i)}#{i['number']} {i['title']}" for i in items[:15]],
        }
    print(json.dumps({"login": a.me, "orgs": a.orgs, "days": args.days,
                      "engagement_events_seeded": seeded, **summary}, indent=1))


def cmd_dry_run(args) -> None:
    a = Attention(args, dry_run=True)
    a.poll_orgs(backfill=timedelta(hours=args.hours))
    if not a.pending:
        print(f"nothing would be batched; dropped: {dict(a.dropped)}")
        return
    print(a.render(a.pending, "dry run"))
    print(f"<!-- {len(a.render(a.pending, 'dry run'))} bytes; dropped: {dict(a.dropped)} -->")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def tuning(p):
        p.add_argument("--org", action="append", help="org to watch (default: gh-monitor's orgs)")
        p.add_argument("--poll", type=int, default=120, help="org feed poll seconds (GitHub may ask for more)")
        p.add_argument("--direct-delay", type=float, default=3, help="minutes to collect direct events before a flush")
        p.add_argument("--min-interval", type=float, default=120, help="minimum minutes between flushes, direct ones included")
        p.add_argument("--max-items", type=int, default=25, help="flush when this many candidate items are pending")
        p.add_argument("--max-age", type=float, default=120, help="minutes before pending candidates are flushed")
        p.add_argument("--min-items", type=int, default=5, help="candidate items needed for an age flush (4x max-age flushes any)")
        p.add_argument("--reflect-hours", type=float, default=24, help="hours between reflection passes")
        p.add_argument("--active-hours", type=parse_active_hours, default="09:00-18:00",
                       help="local HH:MM-HH:MM to notify in, or 'always'; outside it, events are collected and "
                            "flushed together when it next starts")
        p.add_argument("--conflict-days", type=float, default=3, help="days before a standing conflict is reported again")

    p = sub.add_parser("run", help="watch and batch until stopped")
    tuning(p)
    p.set_defaults(fn=lambda a: Attention(a).run())
    p = sub.add_parser("dry-run", help="classify the last N hours of org activity and print the batch")
    tuning(p)
    p.add_argument("--hours", type=float, default=3)
    p.set_defaults(fn=cmd_dry_run)
    p = sub.add_parser("bootstrap", help="seed engagement history and summarise recent involvement as JSON")
    tuning(p)
    p.add_argument("--days", type=int, default=90)
    p.set_defaults(fn=cmd_bootstrap)
    sub.add_parser("status", help="show state as JSON").set_defaults(fn=cmd_status)
    p = sub.add_parser("controller", help="set the Rex block that batch notifications go to")
    p.add_argument("block")
    p.set_defaults(fn=cmd_controller)
    p = sub.add_parser("note", help="append to log.ndjson (kinds: surfaced, feedback, arch)")
    p.add_argument("kind", choices=["surfaced", "feedback", "arch"])
    p.add_argument("text", nargs="+")
    p.set_defaults(fn=cmd_note)
    sub.add_parser("reflected", help="record that a reflection pass finished").set_defaults(fn=cmd_reflected)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
