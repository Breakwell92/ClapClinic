#!/usr/bin/env python3
"""Lists the repos GitSwabbed's organisation-wide workflow scans.

Private and internal repos are chosen by the token: every one it can reach,
except archived repos and forks. Public repos are left out unless
organisation.public-repos (in the central repo's .github/git-swabbed.yml, or
the public-repos input) is "all" or a list, because a fine-grained token can
read every public repo, not just the ones it was given.

Run by list-repos/action.yml. Writes the list as JSON to the step's "list"
output and a summary of what was found and skipped to the job summary.
Configured through environment variables:

  OWNER           whose repos to list (an organisation or a username)
  CONFIG_FILE     the central repo's config file (default .github/git-swabbed.yml)
  PUBLIC_REPOS    none, all, or owner/name values, comma separated (wins over the file)
  MISSING_REPOS   warn or fail (wins over the file)
  NOTIFY, CREATE_PR  as given to the scan, to tell whether write access is needed
  GH_TOKEN        the token gh uses
"""
import json
import os
import re
import subprocess
import sys

# GitHub runs at most 256 jobs from one matrix.
MATRIX_LIMIT = 256
# An owner starts with a letter or digit, and a repo name can't start with
# "-", so no listed name can be read as a gh flag.
NAME = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]*/)?[A-Za-z0-9_.][A-Za-z0-9_.-]*$")
# gh repo list returns at most this many repos a call, newest pushed first.
LIST_LIMIT = 4000
# Internal repos are listed through GitHub search, which stops at 1000.
SEARCH_LIMIT = 1000
SETTINGS = {"public-repos", "missing-repos"}


class ListError(Exception):
    """A problem that stops the list: the job fails with this message."""


def env(name, default=""):
    return (os.environ.get(name) or default).strip()


def read_config(path):
    """The organisation section of the config file as {setting: value}, or
    raises ListError. A missing file, or "none", gives {}."""
    if path.lower() == "none" or not os.path.isfile(path):
        return {}
    # git_swabbed holds the YAML loader. CONFIG_FILE=none stops it reading
    # this file as a scanned repo's settings while it is imported.
    saved = os.environ.get("CONFIG_FILE")
    os.environ["CONFIG_FILE"] = "none"
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import git_swabbed
    finally:
        if saved is None:
            os.environ.pop("CONFIG_FILE", None)
        else:
            os.environ["CONFIG_FILE"] = saved
    yaml, Loader = git_swabbed.yaml_loader()
    try:
        with open(path, encoding="utf-8") as f:
            config = yaml.load(f, Loader=Loader)
    except (OSError, UnicodeDecodeError) as e:
        raise ListError(f"Could not read {path}: {e}")
    except yaml.YAMLError as e:
        raise ListError(git_swabbed.yaml_error(path, e))
    except RecursionError:
        raise ListError(f"{path} is nested too deeply to read")
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ListError(f"{path}: the top level must be settings (key: value), not a list or a value")
    section = config.get("organisation")
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ListError(f"{path}: 'organisation' is a section; put its settings under it, indented")
    for key in section:
        if key not in SETTINGS:
            raise ListError(f"{path}: unknown setting 'organisation.{key}' "
                            f"(known: {', '.join(sorted(SETTINGS))})")
    return section


def public_setting(value, owner, where):
    """"none", "all", or a list of owner/name, from a config value or an
    input string. Raises ListError naming where it came from."""
    if value is None:
        return "none"
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in ("none", "all", ""):
            return text.lower() or "none"
        items = [item.strip() for item in text.split(",") if item.strip()]
    elif isinstance(value, list):
        items = value
    else:
        raise ListError(f"{where} must be none, all or a list of repos, not {value!r}")
    names = []
    for item in items:
        if not isinstance(item, str) or not NAME.match(item.strip()):
            raise ListError(f"{where}: {item!r} is not a repo name like owner/name")
        item = item.strip()
        if item.lower() in ("none", "all"):
            raise ListError(f"{where}: {item!r} can't be in a list; use it on its own, "
                            f"or write owner/{item} for a repo of that name")
        names.append(item if "/" in item else f"{owner}/{item}")
    unique = {}
    for name in names:
        unique.setdefault(name.lower(), name)
    return list(unique.values())


def missing_setting(value, where):
    text = "warn" if value is None else str(value).strip().lower()
    if text in ("warn", "fail"):
        return text
    raise ListError(f"{where} must be warn or fail, not {value!r}")


def gh(*args):
    """Runs gh and returns (exit code, stdout, stderr)."""
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    return result.returncode, result.stdout, result.stderr


FIELDS = "nameWithOwner,visibility,isArchived,isFork,viewerPermission"
WRITE = {"ADMIN", "MAINTAIN", "WRITE"}


def owner_repos(owner, visibility):
    """Every repo of owner with this visibility (private, internal or public)
    that the token can see, archived repos and forks included (they are
    filtered later, so they can be counted). Asking by visibility keeps a
    owner's many public repos from crowding private ones past the limit."""
    code, out, err = gh("repo", "list", owner, "--visibility", visibility,
                        "--limit", str(LIST_LIMIT), "--json", FIELDS)
    if code:
        raise ListError(f"Could not list the {visibility} repos of {owner}: {err.strip() or out.strip()}")
    repos = json.loads(out or "[]")
    limit = SEARCH_LIMIT if visibility == "internal" else LIST_LIMIT
    if len(repos) >= limit:
        raise ListError(f"{owner} has {limit} or more {visibility} repos the token can see, "
                        "more than can be listed. Narrow the token's repository access.")
    return repos


def one_repo(name):
    """The repo's details, or None when it doesn't exist or the token can't
    see it. Any other failure raises ListError."""
    code, out, err = gh("repo", "view", "--json", FIELDS, "--", name)
    if code == 0:
        return json.loads(out)
    if "Could not resolve to a Repository" in err or "HTTP 404" in err:
        return None
    raise ListError(f"Could not look up {name}: {err.strip() or out.strip()}")


def needs_write():
    notify = {n.strip().lower() for n in env("NOTIFY").split(",")}
    return "github-issue" in notify or env("CREATE_PR").lower() == "true"


def build(owner, public, write_needed, list_owner=owner_repos, view=one_repo):
    """Returns (repos, notes, missing): the repo names to scan, lines for the
    summary, and listed public repos that weren't found. The owner's public
    repos are only listed when public is "all"."""
    chosen, owner_public, notes, missing = {}, [], [], []
    archived = forks = 0
    listed = list_owner(owner, "private") + list_owner(owner, "internal")
    if public == "all":
        listed += list_owner(owner, "public")
    for repo in listed:
        if repo.get("isArchived"):
            archived += 1
        elif repo.get("isFork"):
            forks += 1
        elif repo.get("visibility") == "PUBLIC":
            owner_public.append(repo)
        else:
            chosen[repo["nameWithOwner"].lower()] = repo
    notes.append(f"{len(chosen)} private or internal repo(s) the token can reach.")
    if public == "all":
        for repo in owner_public:
            chosen[repo["nameWithOwner"].lower()] = repo
        notes.append(f"{len(owner_public)} public repo(s): public-repos is all.")
    elif isinstance(public, list):
        found = 0
        for name in public:
            if name.lower() in chosen:
                continue
            repo = view(name)
            if repo is None:
                missing.append(name)
                notes.append(f"Listed but not found: {name}. Check the name, and that the token can see it.")
            elif repo.get("isArchived"):
                notes.append(f"Listed but archived, so skipped: {name}.")
            else:
                chosen[repo["nameWithOwner"].lower()] = repo
                found += 1
        notes.append(f"{found} listed public repo(s) added.")
    if public == "none":
        notes.append(f"Public repos of {owner} are left out: public-repos is none.")
    elif public != "all":
        notes.append(f"Other public repos of {owner} are left out: not listed in public-repos.")
    if archived:
        notes.append(f"Skipped {archived} archived repo(s).")
    if forks:
        notes.append(f"Skipped {forks} fork(s).")
    if write_needed:
        # viewerPermission is the token's account's role on the repo, not
        # what a fine-grained token was granted, so this catches only some.
        read_only = sorted((r["nameWithOwner"] for r in chosen.values()
                            if r.get("viewerPermission") not in WRITE), key=str.lower)
        if read_only:
            notes.append(f"The token's account can only read {len(read_only)} repo(s), so GitHub "
                         f"issues and fix pull requests will fail there: {', '.join(read_only)}.")
    names = sorted((r["nameWithOwner"] for r in chosen.values()), key=str.lower)
    if len(names) > MATRIX_LIMIT:
        raise ListError(f"{len(names)} repos to scan, but one workflow run can only scan "
                        f"{MATRIX_LIMIT}. Narrow the token's repository access or public-repos.")
    return names, notes, missing


def main():
    owner = env("OWNER")
    if not owner:
        raise ListError("OWNER is empty: set the owner input to an organisation or username")
    if not env("GH_TOKEN"):
        raise ListError("The token is empty: add the secret SWAB_ORG_TOKEN and pass it as token")
    path = env("CONFIG_FILE", ".github/git-swabbed.yml")
    section = read_config(path)
    if env("PUBLIC_REPOS"):
        public = public_setting(env("PUBLIC_REPOS"), owner, "the public-repos input")
    else:
        public = public_setting(section.get("public-repos"), owner, f"{path}: 'organisation.public-repos'")
    if env("MISSING_REPOS"):
        missing_mode = missing_setting(env("MISSING_REPOS"), "the missing-repos input")
    else:
        missing_mode = missing_setting(section.get("missing-repos"), f"{path}: 'organisation.missing-repos'")
    names, notes, missing = build(owner, public, needs_write())

    for note in notes:
        level = "warning" if note.startswith(("Listed but not found", "The token's account can only read")) else "notice"
        print(f"::{level}::{note}")
    summary = env("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### Repos to scan for {owner}: {len(names)}\n\n")
            f.writelines(f"- {note}\n" for note in notes)
            if names:
                f.write("\n<details><summary>The list</summary>\n\n")
                f.writelines(f"- {name}\n" for name in names)
                f.write("\n</details>\n")
    if missing and missing_mode == "fail":
        raise ListError(f"Listed in public-repos but not found: {', '.join(missing)} "
                        "(missing-repos is fail)")
    output = env("GITHUB_OUTPUT")
    line = f"list={json.dumps(names)}\n"
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write(line)
    else:
        sys.stdout.write(line)


if __name__ == "__main__":
    try:
        main()
    except ListError as e:
        print(f"::error::{e}")
        sys.exit(1)
