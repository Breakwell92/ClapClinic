#!/usr/bin/env python3
"""Records and combines the benchmark's results (DEV-214).

  results.py record     run by each scan job, even when the scan failed or
                        timed out: writes one repo's result as JSON.
  results.py summarise  run once at the end: combines every repo's result
                        into a job summary table, benchmark.csv and
                        benchmark.json, with totals. A repo with no result
                        (its job was cancelled or timed out) counts as
                        failed, never as clean.

Configured through environment variables, listed with each command below.
"""
import csv
import glob
import json
import os
import statistics
import sys
import time

from select_repos import LOCKFILES, SKIP_DIRS

SEVERITIES = ("malicious", "critical", "high", "moderate", "low", "unknown")
CSV_FIELDS = ["repo", "sha", "language", "stars", "status", "seconds", "lockfiles",
              "lockfiles_with_advisories", "advisories",
              "distinct_advisories", *SEVERITIES, "known_exploited", "with_fix", "packages", "error"]
CAVEAT = ("These counts show how much GitSwabbed flags in each repo's lockfiles and "
          "manifests, every current advisory whatever its age. osv-scanner resolves Maven "
          "dependencies from pom.xml files, transitive ones included, and follows a repo's own "
          "osv-scanner.toml ignores; a lockfile it can't read counts as clean. The counts are "
          "not a measure of accuracy: they don't say whether each advisory affects the code "
          "as used, or whether anything was missed.")


def count_lockfiles(folder):
    """The lockfiles and manifests in a checkout, by the names osv-scanner
    reads, leaving out dependency folders such as node_modules."""
    found = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d != ".git"]
        found += sum(1 for name in files if name in LOCKFILES)
    return found


def record(env):
    """Writes one repo's result to OUT.

    REPO, SHA       the repo and commit scanned
    CHECKOUT        the checkout step's outcome (success, failure, ...)
    SCAN            the scan step's outcome
    RESULTS_FILE    GitSwabbed's results-file output (empty if the scan failed)
    STARTED         Unix time the scan started (empty if it never did)
    TARGET          the checkout, whose lockfiles are counted
    OUT             where to write the result
    """
    result = {"repo": env.get("REPO", ""), "sha": env.get("SHA", "")}
    if env.get("TARGET") and os.path.isdir(env["TARGET"]):
        result["lockfiles"] = count_lockfiles(env["TARGET"])
    started = env.get("STARTED") or ""
    if started.isdigit():
        result["seconds"] = max(int(time.time()) - int(started), 0)
    if env.get("CHECKOUT") != "success":
        result.update(status="failed", error=f"checkout {env.get('CHECKOUT') or 'skipped'}")
    elif env.get("SCAN") != "success":
        result.update(status="failed", error=f"scan {env.get('SCAN') or 'skipped'} (see the job's log)")
    else:
        try:
            with open(env.get("RESULTS_FILE") or "") as f:
                result.update(status="ok", results=json.load(f))
        except (OSError, ValueError) as e:
            result.update(status="failed", error=f"no results file: {e}")
        else:
            if not result.get("lockfiles"):
                # Nothing was scanned, so it must not count as clean.
                result.update(status="failed", error="no lockfile found in the checkout")
    with open(env["OUT"], "w") as f:
        json.dump(result, f)
    print(f"{result['repo']}: {result['status']}" + (f" ({result['error']})" if "error" in result else ""))


def load_results(folder):
    """Every result file in folder, by repo name (lower case)."""
    found = {}
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            with open(path) as f:
                item = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(item, dict) and item.get("repo"):
            found[item["repo"].lower()] = item
    return found


def rows(repos, found):
    """One row per chosen repo, in the chosen order."""
    out = []
    for repo in repos:
        item = found.get(repo["repo"].lower())
        row = {"repo": repo["repo"], "sha": repo["sha"], "language": repo.get("language", ""),
               "stars": repo.get("stars", ""), "seconds": "", "error": ""}
        if item is None:
            row.update(status="failed", error="no result (the job was cancelled, timed out or couldn't record it)")
        elif item.get("sha") and item["sha"] != repo["sha"]:
            row.update(status="failed", error=f"scanned {item['sha']}, not the chosen commit")
        else:
            row.update(status=item.get("status", "failed"), seconds=item.get("seconds", ""),
                       error=item.get("error", ""))
        res = (item or {}).get("results") if row["status"] == "ok" else None
        if res:
            row.update(lockfiles=item.get("lockfiles", 0),
                       lockfiles_with_advisories=len(res.get("lockfiles_with_advisories") or []),
                       advisories=res.get("advisories", 0),
                       distinct_advisories=res.get("distinct_advisories", res.get("advisories", 0)),
                       known_exploited=res.get("known_exploited", 0), with_fix=res.get("with_fix", 0),
                       packages=res.get("packages", 0),
                       **{s: (res.get("by_severity") or {}).get(s, 0) for s in SEVERITIES})
            row["by_ecosystem"] = res.get("by_ecosystem") or {}
        elif row["status"] == "ok":
            row.update(status="failed", error="empty results")
        out.append(row)
    return out


def totals(table):
    scanned = [r for r in table if r["status"] == "ok"]
    counts = [r["advisories"] for r in scanned]
    by_ecosystem = {}
    for r in scanned:
        for eco, n in r.get("by_ecosystem", {}).items():
            by_ecosystem[eco] = by_ecosystem.get(eco, 0) + n
    return {
        "repos": len(table),
        "scanned": len(scanned),
        "failed": len(table) - len(scanned),
        "with_advisories": sum(1 for n in counts if n),
        "advisories": sum(counts),
        "distinct_advisories": sum(r["distinct_advisories"] for r in scanned),
        "median_per_repo": statistics.median(counts) if counts else 0,
        "by_severity": {s: sum(r[s] for r in scanned) for s in SEVERITIES},
        "by_ecosystem": dict(sorted(by_ecosystem.items(), key=lambda kv: (-kv[1], kv[0]))),
        "known_exploited": sum(r["known_exploited"] for r in scanned),
        "with_fix": sum(r["with_fix"] for r in scanned),
        "lockfiles": sum(r["lockfiles"] for r in scanned),
    }


def number(value):
    return f"{value:g}" if isinstance(value, float) else str(value)


def markdown(table, total, meta):
    sev = total["by_severity"]
    lines = [
        "## GitSwabbed benchmark", "",
        f"GitSwabbed `{meta.get('git_swabbed', '?')}`, {meta.get('when', '')}.", "",
        f"**{total['scanned']}** of {total['repos']} repos scanned; **{total['with_advisories']}** "
        f"have at least one advisory. **{total['advisories']}** advisories in all, counting one "
        f"per lockfile ({total['distinct_advisories']} counting each advisory once a repo; "
        f"median {number(total['median_per_repo'])} a repo): "
        + ", ".join(f"{sev[s]} {s}" for s in SEVERITIES if sev[s]) + "."
        + f" {total['known_exploited']} actively exploited; {total['with_fix']} have a fixed version."
        + f" {total['lockfiles']} lockfiles and manifests in the checkouts.",
    ]
    if total["by_ecosystem"]:
        lines += ["", "By ecosystem: " + ", ".join(f"{e} {n}" for e, n in total["by_ecosystem"].items()) + "."]
    lines += ["", f"_{CAVEAT}_", "",
              "| Repo | Language | Lockfiles | Advisories | Distinct | Malicious | Critical | High | Moderate "
              "| Low | Unknown | Exploited | Fixable | Seconds |",
              "| -- | -- | --: | --: | --: | --: | --: | --: | --: | --: | --: | --: | --: | --: |"]
    for r in sorted((r for r in table if r["status"] == "ok"), key=lambda r: (-r["advisories"], r["repo"].lower())):
        lines.append(f"| {r['repo']} | {r['language']} | {r['lockfiles']} | {r['advisories']} | "
                     f"{r['distinct_advisories']} | "
                     + " | ".join(str(r[s]) for s in SEVERITIES)
                     + f" | {r['known_exploited']} | {r['with_fix']} | {r['seconds']} |")
    failed = [r for r in table if r["status"] != "ok"]
    if failed:
        lines += ["", f"### Failed ({len(failed)})", "",
                  "Not counted as clean: these repos have no result.", ""]
        lines += [f"- {r['repo']} (`{r['sha'][:12]}`): {r['error']}" for r in failed]
    return "\n".join(lines) + "\n"


def summarise(env):
    """Combines every result.

    REPOS_FILE    repos.json from select_repos.py
    RESULTS_DIR   the folder holding every record's JSON
    OUT_DIR       where benchmark.csv and benchmark.json go
    GIT_SWABBED   the GitSwabbed commit or tag the scans used
    """
    with open(env["REPOS_FILE"]) as f:
        chosen = json.load(f)
    table = rows(chosen["repos"], load_results(env["RESULTS_DIR"]))
    total = totals(table)
    meta = {"git_swabbed": env.get("GIT_SWABBED", ""),
            "when": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())}
    out = env.get("OUT_DIR") or "."
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "benchmark.json"), "w") as f:
        json.dump({**meta, "caveat": CAVEAT, "totals": total, "repos": table,
                   "skipped": chosen.get("skipped", [])}, f, indent=1)
    with open(os.path.join(out, "benchmark.csv"), "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(table)
    text = markdown(table, total, meta)
    print(text)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)


if __name__ == "__main__":
    commands = {"record": record, "summarise": summarise}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(f"usage: {sys.argv[0]} {'|'.join(commands)}")
    commands[sys.argv[1]](dict(os.environ))
