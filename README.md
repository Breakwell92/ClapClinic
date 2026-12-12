# Clap Clinic

A GitHub Action that checks a repo's dependencies every day against newly
published security advisories, works out which ones matter, and tells your team
where they already work.

**Status: prototype.** Every part has passed local tests against stand-in
services, but nothing has yet run on GitHub or against the real Slack, Jira,
Google, AI or scanner services. Test it in a scratch repo before relying on it.

## What it does

1. **Scans** the repo's lockfiles with Google's
   [OSV-Scanner](https://github.com/google/osv-scanner) (npm, Composer, Python,
   Go, Rust, Ruby, Java, .NET and more), and optionally container images.
2. **Filters** to advisories published in the last 7 days (`lookback-days`)
   that it has not already reported, plus advisories of any age for packages
   added since the last run. Packages reported as malware are always
   reported. The first run reports everything once (see
   [Which advisories are reported](#which-advisories-are-reported)).
3. **Adds exploit signals**: whether a flaw is on CISA's Known Exploited
   Vulnerabilities list, and its EPSS score. The most dangerous come first.
4. **Triages with AI** (optional), using your own provider.
5. **Opens a fix pull request** (optional).
6. **Notifies** Slack, Jira, email, a GitHub issue, a generic webhook and/or a
   Google Sheets log.

With no AI configured it still works and sends the plain list.

## Files

| File | Purpose |
| --- | --- |
| `action.yml` | The action: every setting, with a description. |
| `clap_clinic.py` | The logic. Python standard library only. |
| `example-workflow.yml` | Add to a repo to have it watched. |
| `example-org-workflow.yml` | One workflow that watches every repo in an organisation. |
| `example-config.json` | Sample `.github/clap-clinic.json` settings file. |
| `installer/gh-clap-clinic` | GitHub CLI extension that sets the action up in a repo. |

## Publishing the action

Put `action.yml` and `clap_clinic.py` at the root of their own repo, for
example `your-org/clap-clinic`, and tag a release `v1`. Workflows then
refer to it as `your-org/clap-clinic@v1`. For a private repo, allow access
from other repos in its Actions settings.

## Installing in a repo

There are two ways to add Clap Clinic to a repo you want watched.

### Option 1: copy the files

1. Copy `example-workflow.yml` to `.github/workflows/clap-clinic.yml` and
   replace `your-org/clap-clinic@v1` with the published action.
2. Optionally copy `example-config.json` to `.github/clap-clinic.json` and
   edit it. Without it, the defaults apply.
3. Add a `SLACK_WEBHOOK_URL` secret (or the details for another channel).
4. Run the workflow by hand from the Actions tab to check it works.

### Option 2: the GitHub CLI installer

For anyone with [GitHub's command-line tool](https://cli.github.com), run
these from inside a local copy of the repo:

```
gh extension install your-org/gh-clap-clinic
gh clap-clinic init
```

It asks which notification channels and AI route you want and whether to
allow fix pull requests, then:

- writes `.github/workflows/clap-clinic.yml` and a starter
  `.github/clap-clinic.json`;
- lists the secrets that setup needs and offers to set each one through the
  CLI, which is already signed in, so no tokens are typed into the installer
  or stored locally;
- tells you to commit, push and run the workflow once.

It will not overwrite an existing setup unless run with `--force`.

To publish the installer, put `installer/gh-clap-clinic` at the root of a
separate repo named `gh-clap-clinic`, keep it executable, and change the
action name at the top of the script. It has been tested locally with a
stand-in for the CLI, not yet as an installed extension.

### Across a whole organisation

Use `example-org-workflow.yml` in one central repo; the other repos need no
changes. It also works on a personal account, where it watches that
account's repos. Within an organisation you can also offer the workflow as a
template: put it in the organisation's `.github` repo under
`workflow-templates`, and it appears under "New workflow" in every repo.
Workflow templates need an organisation; personal accounts do not have them.

### Checking out with `persist-credentials: false`

Both example workflows check out the repo with `persist-credentials: false`.
Without it, `actions/checkout` leaves its token in `.git/config`, where
anything that runs later in the job, including an AI fix, could read it.
Clap Clinic does not need it: it pushes fix pull requests with its own
`github-token` input. Keep the setting if you write your own workflow.

## Settings

Credentials go in GitHub secrets and are passed to the action as inputs.
Everything non-sensitive can either be an input or live in
`.github/clap-clinic.json` in the repo; an input always wins. The file
refuses credentials and the addresses credentials are sent to, so nobody who
can edit it can redirect a token.

| Group | Settings |
| --- | --- |
| Scanning | `lookback-days` (default 7), `new-dependency-check`, `new-dependency-lookback`, `baseline`, `scan-path`, `images`, `exploit-signals`, `fail-on-findings`, `osv-scanner-version` |
| AI | `ai-provider`, `ai-model`, `ai-api-key`, `ai-base-url`, `claude-code-oauth-token`, `ai-code-context` |
| Fixes | `create-pr`, `ai-fix`, `ai-fix-allowed-tools`, `github-token` |
| Notifications | `notify`, `agent-prompt` |
| Slack | `slack-webhook-url`, `slack-mention` |
| Jira | `jira-base-url`, `jira-email`, `jira-api-token`, `jira-project-key`, `jira-issue-type`, `jira-assignee-account-id`, `jira-labels` |
| Email | `smtp-host`, `smtp-port`, `smtp-username`, `smtp-password`, `email-from`, `email-to` |
| GitHub issue | `issue-assignees`, `issue-labels`, `issue-mention` |
| Webhook | `webhook-url`, `webhook-auth-header` |
| Google Sheets | `google-sheets-id`, `google-sheets-tab`, `google-service-account-json` |
| Organisation-wide | `repository`, `config-file` |

Each setting is described in `action.yml`.

### Who can change the settings file

The settings file cannot take credentials, but anyone who can edit
`.github/clap-clinic.json` can change how Clap Clinic behaves: which AI
provider and model it uses, whether it opens fix pull requests, and whether
the AI may change code. Protect the default branch and add a CODEOWNERS
entry such as `/.github/ @your-org/security` so changes need a review. For
tighter control, pass those settings as inputs from repository or
organisation variables instead, since an input always wins over the file.

## Which advisories are reported

- **Normal runs** report advisories published in the last `lookback-days`
  (default 7) that have not been reported before, and installed malware
  whatever its age.
- **New dependencies.** A package or version added since the last run is
  checked against advisories of any age (`new-dependency-check`, on by
  default), or as far back as `new-dependency-lookback`. So an advisory from
  years ago can show up the day someone adds the package. These are labelled
  "NEW DEPENDENCY" in the message, and the title counts them.
- **The first run** reports every current advisory once, whatever its age, so
  existing problems show up at install. This is the `baseline` setting:
  `auto` (the default) does it when there is no package snapshot from an
  earlier run; `false` never does; `true` does it on every run while set, so
  set it for one run to re-baseline. The title says "first scan" or
  "baseline scan".
- **Repeats.** The list of reported advisories and the package snapshot live
  in the Actions cache, which is only saved when the job succeeds. So an
  occasional repeat alert is expected: after a failed delivery, and when
  the cache is evicted after 7 days without a run, which also makes the next
  run a first run that reports everything again.
- **`fail-on-findings` on a first run** fails the job only for what a normal
  run would report (a recent advisory, malware or a new dependency), so the
  cache is still saved. While one of those is present, each run fails, the
  cache is not saved, and the whole first-run report repeats.
- A first run with no notification channel configured, or before the repo has
  any lockfiles, still counts as the first run: the next run does not report
  everything again. Lockfiles added later are checked as new dependencies
  (unless `new-dependency-check` is off).

## Connecting an AI

| Route | Setting | What the AI can do |
| --- | --- | --- |
| API key | `ai-provider: anthropic`, `openai` or `gemini` | **Advisor.** Sees the findings and a few lines of your code. Ranks urgency, estimates exposure, writes the summary. |
| OpenAI-compatible service | `ai-provider: openai` with `ai-base-url` | Advisor, as above. |
| Claude subscription | `ai-provider: claude-code` with `claude-code-oauth-token` | **Agent.** Runs on the runner, reads the repo to confirm exposure, and with `ai-fix` writes the fix. |
| Claude Code with an API key | `ai-provider: claude-code` with `ai-api-key` | Agent, as above. |

`agent-prompt: true` adds a ready-made investigation prompt to each
notification, for handing the work to a coding agent of your own.

## Fix pull requests

`create-pr: true` updates npm (`package-lock.json`) and Composer
(`composer.lock`) lockfiles within your existing version ranges, re-scans, and
opens a pull request only if an advisory was cleared. Advisories in other
ecosystems (Python, Go, Ruby and so on) and in container images are reported
but not fixed. On a first run the pull request covers every fixable
advisory found. `ai-fix: true` (Claude Code only) then lets the AI change version
constraints and code for whatever is left; the pull request lists the files it
changed.

- The job needs `contents: write` and `pull-requests: write`, and the repo
  must allow GitHub Actions to create pull requests.
- Pull requests opened with the default token do not trigger CI.
- By default the AI can edit files but not run commands, so it cannot run
  your tests.
- Nothing under `.github` is ever changed by the AI.

## Hand-offs to your own automation

- **Jira**: `jira-assignee-account-id` and `jira-labels`, for automations that
  act on assignment or labels.
- **Slack**: `slack-mention` to ping a person or bot.
- **GitHub issue**: `issue-assignees`, `issue-labels`, `issue-mention`.
- **Webhook**: the findings as JSON to any URL, including the agent prompt.
- **Google Sheets**: one row per finding as a running log.

## Good to know

- With `ai-code-context` on (the default), a few lines of your source are
  sent to the AI provider.
- With a Claude subscription token, Claude Code also loads hooks and MCP
  servers configured in the scanned repo.
- Brand-new advisories often have no EPSS score for a day or so.
- osv-scanner is pinned to v2.7.1 (`osv-scanner-version`), and the download is
  checked against the release's published SHA-256 checksums. Claude Code is
  pinned to version 2.1.346.
- The AI triage and the AI fix see at most the 30 most urgent findings, so a
  large first run stays within the model's limits. The message still lists
  every finding.
- The Google Sheets log has a "New dependency" column at the end (column O).
  A sheet that already had a header row does not get the new heading: type
  "New dependency" into O1.
- Malware reports can be false positives; check a fresh one before acting.
- The action versions used (`actions/checkout@v4`, `actions/cache@v4`) have
  not been checked against the latest releases.

## Ideas not built yet

Pull request checks, results in GitHub's Security tab, SBOM export, licence
checks, leaked-secret scanning, end-of-life version checks, severity
thresholds and an ignore list, time-to-fix tracking, a weekly all-clear digest.
