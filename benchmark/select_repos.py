#!/usr/bin/env python3
"""Picks the public repos the benchmark scans (DEV-214).

By default it searches GitHub for the most-starred repos in each language
(not forks, not archived, pushed to recently), takes an even share from each
language, and keeps only repos that commit a lockfile GitSwabbed can read.
With REPOS set it uses that fixed list instead, so a run can be repeated.

Each chosen repo is pinned to its current commit. The list is written to
OUTPUT_DIR/repos.json and, as the scan job's matrix, to the "matrix" step
output; what was skipped and why goes to the job summary.

Configured through environment variables:

  REPOS        owner/name or owner/name@sha values, comma or space separated
               (when set, nothing is searched for)
  COUNT        how many repos to pick (default 50, at most 256)
  LANGUAGES    comma separated GitHub languages to spread the picks across
  MIN_STARS    only repos with at least this many stars (default 1000)
  PUSHED_DAYS  only repos pushed to in this many days (default 180)
  SCAN_TIMEOUT the scan step's timeout in minutes, checked here because the
               scan job's own timeout is a fixed 120 (at most 100)
  OUTPUT_DIR   where repos.json goes (default benchmark-out)
  GH_TOKEN     token for the GitHub API (read-only use)
  GITHUB_API_URL  the API address (default https://api.github.com)
"""
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

DEFAULT_LANGUAGES = "JavaScript,TypeScript,Python,PHP,Java,Go,Ruby,Rust,C#"
# GitHub runs at most 256 jobs from one matrix.
MATRIX_LIMIT = 256
# The lockfiles and manifests osv-scanner reads, by file name.
LOCKFILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock",
    "composer.lock",
    "poetry.lock", "Pipfile.lock", "pdm.lock", "uv.lock", "requirements.txt", "pylock.toml",
    "Gemfile.lock", "gems.locked",
    "Cargo.lock",
    "go.mod",
    "pom.xml", "gradle.lockfile", "buildscript-gradle.lockfile", "verification-metadata.xml",
    "packages.lock.json", "deps.json",
    "mix.lock", "pubspec.lock", "renv.lock", "conan.lock", "Package.resolved", "cabal.project.freeze",
    "stack.yaml.lock",
}
# Lockfiles under these folders belong to dependencies, not to the repo.
SKIP_DIRS = {"node_modules", "vendor", "third_party", "third-party"}
# An owner starts with a letter or digit, and a repo name with a letter,
# digit, "_" or ".", so a name can't be read as an option anywhere.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.][A-Za-z0-9_.-]*$")
SHA = re.compile(r"^[0-9a-f]{40}$")
# Search allows 30 requests a minute with a token: one every 2 seconds, plus a margin.
SEARCH_INTERVAL = 2.2
SEARCH_PAGE = 50
# Candidates looked at per language before giving up on filling its share.
SEARCH_DEPTH = 150
RETRIES = 4


class SelectError(Exception):
    """A problem that stops the selection: the job fails with this message."""


class Api:
    """A small GitHub REST client: paces search calls to the search rate limit
    and retries rate limits and server errors with backoff."""

    def __init__(self, token, base="https://api.github.com", opener=None, sleep=time.sleep,
                 clock=time.monotonic, now=time.time):
        self.token, self.base = token, base.rstrip("/")
        self.opener = opener or urllib.request.urlopen
        self.sleep, self.clock, self.now = sleep, clock, now
        self.last_search = None
        self.calls = 0

    def get(self, path, params=None, search=False):
        url = f"{self.base}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        for attempt in range(RETRIES + 1):
            if search:
                self.pace()
            request = urllib.request.Request(url, headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "git-swabbed-benchmark",
                **({"Authorization": f"Bearer {self.token}"} if self.token else {}),
            })
            self.calls += 1
            try:
                with self.opener(request, timeout=60) as response:
                    return json.loads(response.read().decode())
            except urllib.error.HTTPError as e:
                wait = self.retry_wait(e, attempt)
                if wait is None or attempt == RETRIES:
                    raise SelectError(f"GET {path} failed: HTTP {e.code} {e.reason}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == RETRIES:
                    raise SelectError(f"GET {path} failed: {e}") from None
                wait = 5 * 2 ** attempt
            self.sleep(wait)
        raise AssertionError("unreachable")

    def pace(self):
        if self.last_search is not None:
            gap = self.clock() - self.last_search
            if gap < SEARCH_INTERVAL:
                self.sleep(SEARCH_INTERVAL - gap)
        self.last_search = self.clock()

    def retry_wait(self, error, attempt):
        """Seconds to wait before retrying, or None when a retry can't help."""
        headers = error.headers or {}
        limited = error.code == 429 or (
            error.code == 403 and (headers.get("Retry-After") or headers.get("X-RateLimit-Remaining") == "0"))
        if limited:
            if headers.get("Retry-After"):
                return min(int(headers["Retry-After"]), 300)
            reset = headers.get("X-RateLimit-Reset")
            if reset:
                return min(max(int(reset) - int(self.now()), 1) + 1, 300)
            return 60
        if error.code >= 500:
            return 5 * 2 ** attempt
        return None


def search_query(language, min_stars, pushed_since):
    """The search for one language's most-starred active repos."""
    lang = f'"{language}"' if re.search(r"[^A-Za-z0-9+-]", language) else language
    return (f"language:{lang} stars:>={min_stars} pushed:>={pushed_since} "
            "fork:false archived:false is:public")


def lockfiles_in(tree):
    """The paths of lockfiles in a git tree listing, leaving out those inside
    dependency folders such as node_modules."""
    found = []
    for entry in tree:
        path = entry.get("path") or ""
        parts = path.split("/")
        if entry.get("type") == "blob" and parts[-1] in LOCKFILES and not SKIP_DIRS & set(parts[:-1]):
            found.append(path)
    return found


def pin(api, repo, branch):
    """The commit SHA at the tip of branch, and the lockfiles in that commit."""
    quoted = urllib.parse.quote(branch, safe="")
    sha = api.get(f"/repos/{repo}/branches/{quoted}")["commit"]["sha"]
    tree = api.get(f"/repos/{repo}/git/trees/{sha}", {"recursive": "1"})
    return sha, lockfiles_in(tree.get("tree") or []), bool(tree.get("truncated"))


def parse_repos(text):
    """Reads a fixed list: owner/name or owner/name@sha, comma or space
    separated. Repeats are dropped, ignoring case."""
    repos, seen = [], set()
    for item in re.split(r"[\s,]+", text.strip()):
        if not item:
            continue
        name, _, sha = item.partition("@")
        if not NAME.match(name) or (sha and not SHA.match(sha)):
            raise SelectError(f"'{item}' is not owner/name or owner/name@<40-character sha>")
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        repos.append((name, sha))
    return repos


def fixed_list(api, text, count):
    chosen, skipped = [], []
    for name, sha in parse_repos(text)[:count]:
        try:
            info = api.get(f"/repos/{name}")
            if sha:
                tree = api.get(f"/repos/{name}/git/trees/{sha}", {"recursive": "1"})
                files = lockfiles_in(tree.get("tree") or [])
            else:
                sha, files, _ = pin(api, name, info["default_branch"])
        except SelectError as e:
            skipped.append({"repo": name, "reason": str(e)})
            continue
        if info.get("private"):
            skipped.append({"repo": name, "reason": "not public"})
            continue
        chosen.append(record(info, sha, files))
    return chosen, skipped


def record(info, sha, files):
    return {"repo": info["full_name"], "sha": sha, "language": info.get("language") or "",
            "stars": info.get("stargazers_count", 0), "lockfiles": len(files)}


def searched_list(api, languages, count, min_stars, pushed_since):
    """An even share of count from each language, most stars first, skipping
    repos without a lockfile and any already picked for another language."""
    unique = {}
    for lang in languages:
        unique.setdefault(lang.strip().lower(), lang.strip())
    languages = [lang for lang in unique.values() if lang]
    share = math.ceil(count / len(languages))
    picked, skipped, seen = {}, [], set()
    for language in languages:
        picked[language] = []
        query = search_query(language, min_stars, pushed_since)
        page, looked = 1, 0
        while len(picked[language]) < share and looked < SEARCH_DEPTH:
            items = api.get("/search/repositories", {
                "q": query, "sort": "stars", "order": "desc",
                "per_page": SEARCH_PAGE, "page": page}, search=True).get("items") or []
            if not items:
                break
            for info in items:
                if len(picked[language]) >= share or looked >= SEARCH_DEPTH:
                    break
                looked += 1
                name = info.get("full_name") or ""
                if name.lower() in seen:
                    continue
                seen.add(name.lower())
                if not NAME.match(name) or info.get("fork") or info.get("archived") or info.get("private"):
                    continue
                try:
                    sha, files, truncated = pin(api, name, info["default_branch"])
                except SelectError as e:
                    skipped.append({"repo": name, "reason": str(e)})
                    continue
                if not files:
                    skipped.append({"repo": name, "reason": "no lockfile found"
                                    + (" (file list truncated)" if truncated else "")})
                    continue
                picked[language].append(record(info, sha, files))
            page += 1
    # Round-robin across languages, so cutting to count keeps the spread.
    chosen = []
    for rank in range(share):
        for language in languages:
            if rank < len(picked[language]):
                chosen.append(picked[language][rank])
    short = {lang: len(picked[lang]) for lang in languages if len(picked[lang]) < share}
    return chosen[:count], skipped, short


def summary(chosen, skipped, short, fixed):
    lines = [f"## Benchmark repos: {len(chosen)} chosen", ""]
    lines.append("From the given list." if fixed else
                 "Most-starred public repos per language that commit a lockfile.")
    if short:
        lines += ["", "Languages with fewer repos than their share: "
                  + ", ".join(f"{lang} ({n})" for lang, n in short.items())]
    lines += ["", "| Repo | Language | Stars | Lockfiles | Commit |", "| -- | -- | --: | --: | -- |"]
    lines += [f"| {r['repo']} | {r['language']} | {r['stars']} | {r['lockfiles']} | `{r['sha'][:12]}` |"
              for r in chosen]
    if skipped:
        lines += ["", f"Skipped {len(skipped)}:", ""]
        lines += [f"- {s['repo']}: {s['reason']}" for s in skipped]
    return "\n".join(lines) + "\n"


def main():
    env = os.environ.get
    try:
        count = int(env("COUNT") or 50)
        min_stars = int(env("MIN_STARS") or 1000)
        pushed_days = int(env("PUSHED_DAYS") or 180)
        scan_timeout = int(env("SCAN_TIMEOUT") or 20)
    except ValueError:
        raise SelectError("COUNT, MIN_STARS, PUSHED_DAYS and SCAN_TIMEOUT must be whole numbers") from None
    if not 1 <= scan_timeout <= 100:
        raise SelectError("scan-timeout-minutes must be between 1 and 100")
    if not 1 <= count <= MATRIX_LIMIT:
        raise SelectError(f"COUNT must be between 1 and {MATRIX_LIMIT} (GitHub's matrix limit)")
    languages = [lang.strip() for lang in (env("LANGUAGES") or DEFAULT_LANGUAGES).split(",") if lang.strip()]
    api = Api(env("GH_TOKEN") or "", env("GITHUB_API_URL") or "https://api.github.com")
    fixed = bool((env("REPOS") or "").strip())
    if fixed:
        chosen, skipped = fixed_list(api, env("REPOS"), count)
        short = {}
    else:
        pushed_since = (datetime.now(timezone.utc) - timedelta(days=pushed_days)).date().isoformat()
        chosen, skipped, short = searched_list(api, languages, count, min_stars, pushed_since)
    if not chosen:
        raise SelectError("No repos were chosen; see the skipped list.\n" + summary(chosen, skipped, short, fixed))
    out = env("OUTPUT_DIR") or "benchmark-out"
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "repos.json"), "w") as f:
        json.dump({"fixed_list": fixed, "repos": chosen, "skipped": skipped}, f, indent=1)
    text = summary(chosen, skipped, short, fixed)
    print(text)
    if env("GITHUB_STEP_SUMMARY"):
        with open(env("GITHUB_STEP_SUMMARY"), "a") as f:
            f.write(text)
    if env("GITHUB_OUTPUT"):
        with open(env("GITHUB_OUTPUT"), "a") as f:
            matrix = [{"repo": r["repo"], "sha": r["sha"]} for r in chosen]
            f.write(f"matrix={json.dumps(matrix, separators=(',', ':'))}\n")
    print(f"{api.calls} API calls.")


if __name__ == "__main__":
    try:
        main()
    except SelectError as e:
        print(f"::error::{str(e).splitlines()[0]}")
        print(str(e))
        sys.exit(1)
