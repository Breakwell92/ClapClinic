# gh-git-swabbed

A [GitHub CLI](https://cli.github.com) extension that sets up
[GitSwabbed](https://github.com/Breakwell92/GitSwabbed) in a repo. GitSwabbed
is a GitHub Action that checks your dependencies every day for newly published
security advisories and tells you where you choose: Slack, Jira, email, a
webhook, GitHub issues or Google Sheets.

## Install and run

From inside a local copy of the repo you want to watch:

```
gh extension install Breakwell92/gh-git-swabbed
gh git-swabbed init
```

It asks which notification channels and AI route you want, writes
`.github/workflows/git-swabbed.yml` and a starter `.github/git-swabbed.yml`,
and offers to set the secrets that setup needs through the CLI. It won't
overwrite an existing setup unless run with `--force`.

To update it later: `gh extension upgrade git-swabbed`.

## Source

This repo is a copy of the `installer/` folder in
[Breakwell92/GitSwabbed](https://github.com/Breakwell92/GitSwabbed), updated
automatically whenever that folder changes. Open issues and pull requests
there, not here.

## Licence

[MIT](LICENSE), the same as GitSwabbed.
