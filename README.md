# GitSwabbed

A GitHub Action that checks a repo's dependencies every day against newly
published security advisories, works out which ones matter, and tells your team
where they already work.

**Status: prototype.** Every part has passed local tests against stand-in
services, but nothing has yet run on GitHub or against the real Slack, Jira,
Google, AI or scanner services. Test it in a scratch repo before relying on it.

**Sends anonymous usage counts by default.** Each run sends one count: a
hash of the repo's ID, the version, how many advisories it reported, and its
AI tokens and cost. Never names, advisories, code or prompts. See
[Usage counts](#usage-counts) for exactly what's sent, and set
`telemetry: false` to turn it off.

**Renamed from Clap Clinic in v1.1.0.** Repos set up under the old name keep
working on `@v1`, apart from the JSON config file, which is no longer read
(see below):

- `uses: Breakwell92/ClapClinic@v1` still works: GitHub redirects the old repo
  name.
- The list of advisories already reported, cached as `.clap-clinic` before
  the rename, is moved to `.git-swabbed` on the first run, so nothing is
  reported twice.
- Two values other systems may match on keep their old form until v2: the
  webhook `event` (`clap_clinic.findings`) and the default Jira labels
  (`security,clap-clinic`).
- The installer won't add a second workflow next to an old
  `.github/workflows/clap-clinic.yml`.

Two things do change, so check any filters or rules that match on them:

- Notification titles and fix pull request titles start with `GitSwabbed:`
  instead of `Clap Clinic:`. That includes email subjects, Jira summaries,
  GitHub issue titles and Slack's `title` and `text`.
- Fix branches are named `git-swabbed/fix-…` instead of `clap-clinic/fix-…`.

The redirect from the old repo name lasts only while no new repo takes the
name `Breakwell92/ClapClinic`. Switch your workflows to
`Breakwell92/GitSwabbed@v1` when you can.

To switch to the new names, rename the workflow file. Secret and variable
names are your own choice, so the old ones can stay. The JSON config file of
earlier versions (`.github/clap-clinic.json` or `.github/git-swabbed.json`)
is no longer read: move its settings to `.github/git-swabbed.yml` (see
[Settings](#settings)).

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
6. **Notifies** Slack, Jira, Linear, email, a GitHub issue, a generic webhook
   and/or a Google Sheets log.
7. **Shows alerts in the Security tab** (optional, `upload-sarif`).

With no AI configured it still works and sends the plain list.

## Files

| File | Purpose |
| --- | --- |
| `action.yml` | The action: every setting, with a description. |
| `git_swabbed.py` | The logic. Python standard library only, apart from `vendor/`. |
| `setup_check.py` | The setup check (`check-setup: true` or `live`). |
| `example-workflow.yml` | Add to a repo to have it watched. |
| `example-org-workflow.yml` | One workflow that watches every repo in an organisation. |
| `list-repos/action.yml`, `list_repos.py` | Lists the repos the organisation-wide workflow scans. |
| `example-config.yml` | Sample `.github/git-swabbed.yml` settings file, with every setting. |
| `vendor/` | The bundled copy of PyYAML that reads the settings file. |
| `installer/gh-git-swabbed` | GitHub CLI extension that sets the action up in a repo. |
| `installer/README.md` | The extension repo's README. |
| `.github/workflows/split-installer.yml` | Copies `installer/` to `Breakwell92/gh-git-swabbed`. |
| `org-template/` | The organisation-wide template repo's README, settings and setup check; `build.sh` adds `example-org-workflow.yml` as its workflow. |
| `.github/workflows/split-template.yml` | Publishes the built `org-template/` to `Breakwell92/git-swabbed-template`. |
| `.github/workflows/benchmark.yml`, `benchmark/` | The benchmark: scans popular public repos and counts what GitSwabbed flags. |

## Publishing the action

The action is published from this repo, `Breakwell92/GitSwabbed`, and
workflows refer to it as `Breakwell92/GitSwabbed@v1`; the examples and the
installer already do. To run your own copy, put `action.yml` and
`git_swabbed.py` at the root of your own repo, tag a release `v1`, and use
`<owner>/<repo>@v1` instead. For a private repo, allow access from other
repos in its Actions settings.

**The organisation-wide template**, `Breakwell92/git-swabbed-template`, is
published by `split-template.yml` from `org-template/` on each push to
`main`. Setting it up once:

1. Create the repo as public and empty, and tick **Template repository** in
   its settings.
2. Turn Actions off in it (Settings > Actions > General > Disable actions),
   so its daily schedule and setup check don't run there. Copies don't
   inherit this.
3. Make a fine-grained token with access to that repo only and Contents
   read and write, and add it to this repo's Actions secrets as
   `TEMPLATE_REPO_TOKEN` (GitSwabbed's own, like `INSTALLER_REPO_TOKEN`).
4. Run **Split org template** by hand from this repo's Actions tab.

## Installing in a repo

There are two ways to add GitSwabbed to a repo you want watched.

### Option 1: copy the files

1. Copy `example-workflow.yml` to `.github/workflows/git-swabbed.yml`. It
   uses `Breakwell92/GitSwabbed@v1`; change that only to run your own copy.
2. Optionally copy `example-config.yml` to `.github/git-swabbed.yml` and
   edit it: uncomment what you want. Without it, the defaults apply.
3. Add a `SWAB_SLACK_WEBHOOK_URL` secret (or the details for another channel).
4. Check the setup: run the workflow by hand from the Actions tab with
   check-setup set to `true` (see [Checking the setup](#checking-the-setup)),
   then run it for real.

Every secret and variable the examples and the installer use starts with
`SWAB_` (`SWAB_SLACK_WEBHOOK_URL`, `SWAB_JIRA_API_TOKEN` and so on), so it
won't clash with one your repo or organisation already has. The names are
only suggestions: the workflow passes each secret to an input, so any name
works, and older workflows with the old names need no change. To switch,
add the secret under the new name, then change it in the workflow.

### Option 2: the GitHub CLI installer

For anyone with [GitHub's command-line tool](https://cli.github.com), run
these from inside a local copy of the repo:

```
gh extension install Breakwell92/gh-git-swabbed
gh git-swabbed init
```

It asks which notification channels (Slack, Jira, Linear, email, a webhook,
GitHub issues, Google Sheets) and AI route you want and whether to allow fix pull
requests, then:

- writes `.github/workflows/git-swabbed.yml` and a starter
  `.github/git-swabbed.yml`, with your answers filled in and the other
  options commented out;
- lists the secrets that setup needs and offers to set each one through the
  CLI, which is already signed in, so no tokens are typed into the installer
  or stored locally;
- with fix pull requests, offers to turn on "Allow GitHub Actions to create
  and approve pull requests" (Settings > Actions > General) for the repo
  that `gh repo view` names, which needs admin access. In a clone with several
  remotes it asks only after `gh repo set-default`, since otherwise gh may pick
  the upstream repo. Workflows in that repo can then approve pull requests
  too. Nothing else changes: the repo's
  default token permissions are left as they are;
- tells you to commit, push and check the setup with
  `gh workflow run git-swabbed.yml -f check-setup=true`.

It will not overwrite an existing setup unless run with `--force`.

The GitHub CLI installs extensions only from a repo named `gh-<name>` with
an executable of that name at its root, so the installer is published from
`Breakwell92/gh-git-swabbed`. Edit it here, in `installer/`: the
`split-installer.yml` workflow copies that folder to the extension repo on
every push to `main` that changes it, and `gh extension upgrade git-swabbed`
picks the change up. It sets up `Breakwell92/GitSwabbed@v1`; set
`GIT_SWABBED_ACTION` when running it to use another copy.

### Checking the setup

Set the `check-setup` input to `true` to check a setup instead of running a
scan. The example workflows and the installer's workflow offer it as a
choice when run by hand from the Actions tab, or:

```
gh workflow run git-swabbed.yml -f check-setup=true
```

It reads the settings exactly as a real run does and lists, in the job
summary, each one the chosen setup needs. Each is marked pass, fail, not
needed or not checked, and each failure says what to add and where, for example
"Add the secret SWAB_JIRA_API_TOKEN and pass it as jira-api-token". Config
file errors are listed too. With `notify: auto`, a channel with only some of
its settings is flagged, since a real run would skip it without a word. The
job fails if anything needed is missing.

`live` also tests each credential, with calls that only read:

| What | How |
|---|---|
| Jira | signs in (`/myself`) and finds the project |
| Linear | finds the team, and the project, state, assignee and labels if set, as a real run does; a missing label is a warning |
| Email | connects and logs in, then quits with nothing sent |
| Google Sheets | reads the sheet's title (writing isn't tested, so share the sheet with the service account as an editor) |
| AI | asks the provider about the model; for claude-code with an API key, only the key; an OpenAI-compatible service with no model list, and a Claude subscription token, can't be tested this way |
| GitHub token | reads the repo, then for each write the setup needs (issues, fix pull requests, the Security tab) sends an empty request, which GitHub refuses as incomplete when the token may write and as forbidden when it may not, so nothing is created. It also reads whether Actions may open pull requests, where it can. |
| Slack, webhook | URL format only: they have no test call, and nothing is sent |

Either way nothing is scanned, sent, opened or saved, and secrets are only
reported as present or missing. In the organisation-wide workflow, each
repo's job checks its own repo, so `live` also confirms the token reaches
each one.

### Across a whole organisation

The quickest way is the template repo,
[Breakwell92/git-swabbed-template](https://github.com/Breakwell92/git-swabbed-template):
click "Use this template", make the copy private, add a token and the
channel secrets, and run its setup check. Its README walks through each step,
with a link that fills in the token form. It is built from `org-template/`
here, with `example-org-workflow.yml` as its workflow, and published by the
`split-template.yml` workflow on each push to `main`.

To set it up by hand instead, use `example-org-workflow.yml` in one central
repo; the other repos need no changes. It also works on a personal account,
where it watches that account's repos. Within an organisation you can also offer the workflow as a
template: put it in the organisation's `.github` repo under
`workflow-templates`, and it appears under "New workflow" in every repo.
Workflow templates need an organisation; personal accounts do not have them.

**Which repos it scans.**

- **Private repos are chosen by the token.** Every private repo the token can
  reach is scanned (internal repos too, on GitHub Enterprise). To change
  which, change the token's repository access. With a fine-grained personal
  access token, that's the repos you picked when making it. A classic token
  reaches every private repo its user can, so prefer a fine-grained token.
  GitHub App tokens aren't supported yet: one lasts an hour, so it can't be
  stored as a secret.
- **Public repos are off unless you choose them.** A fine-grained token can
  read every public repo, not just the ones it was given, so they are
  opt-in. Set them in the central repo's `.github/git-swabbed.yml`:

  ```yaml
  organisation:
    public-repos: all                       # every public repo of the owner
    # public-repos: [your-org/site, sdk]    # or just these (a bare name is the owner's)
    # missing-repos: fail                   # fail when a listed repo isn't found (default: warn)
  ```

  The list step's `public-repos` and `missing-repos` inputs win over the
  file. A listed repo that isn't found is warned about by name and skipped.
  A listed repo is scanned even if it is a fork or belongs to another owner;
  only an archived one is skipped. `none` and `all` go on their own, not in
  a list.
- **Archived repos and forks are skipped**, unless listed in `public-repos`.
- **Issues and fix pull requests need write access.** When the
  `github-issue` channel or `create-pr` is on, the list step warns about
  repos where the token's account only has read access, since those fail
  there. It can't see what a fine-grained token was granted, so also give
  the token Issues and Pull requests write access (and Contents write for
  fix pull requests). Slack, email, Jira and the other channels only need to
  read the repo.

The list job's summary shows what it found and what it skipped, and why. One
run scans at most 256 repos, GitHub's limit for a matrix. An owner with 4000
or more repos of one visibility that the token can see fails the list rather
than silently missing some. The list comes from
the `Breakwell92/GitSwabbed/list-repos@v1` action, which the example workflow
uses.

### Checking out with `persist-credentials: false`

Both example workflows check out the repo with `persist-credentials: false`.
Without it, `actions/checkout` leaves its token in `.git/config`, where
anything that runs later in the job, including an AI fix, could read it.
GitSwabbed does not need it: it pushes fix pull requests with its own
`github-token` input. Keep the setting if you write your own workflow.

## Settings

Credentials go in GitHub secrets and are passed to the action as inputs.
Most other settings can either be an input or live in
`.github/git-swabbed.yml` in the repo; a non-empty input always wins. The
file is YAML, grouped by service, so it can hold comments and settings
commented out for later:

```yaml
notify: [slack, jira]

scanning:
  lookback-days: 7
  # fail-on-findings: true

slack:
  mention: "<@U012ABCDEF>"

jira:
  project-key: SEC
  labels: [security]
```

Inside a section the service's name is dropped: `slack.mention` is the
`slack-mention` input, `jira.project-key` is `jira-project-key`. A list can
be a YAML list or a comma-separated string. `example-config.yml` shows every
setting. Only `true`/`false` and empty values are read as anything but text,
so a Jira key of `NO` or an ID of `0123` stays as written. On/off settings
such as `scanning.fail-on-findings` take `true` or `false` only: `yes` or
`on` is an error rather than quietly meaning off. Each setting and section
can appear once.

The file refuses credentials and the addresses credentials are sent to, so
nobody who can edit it can redirect a token. For the same reason it refuses
`email.smtp-tls`, which decides whether the SMTP password is encrypted. It
also refuses `scanning.scan-path`, `scanning.osv-scanner-version`,
`repository` and `config-file`, which the action needs before it reads the
file: pass those as inputs. A refused or unknown setting, a setting in the
wrong section or set twice, or a file that is not valid YAML is reported as an error naming
the setting (for example `slack.mentoin`) and fails the job, which also stops
the cache saving (see
[Which advisories are reported](#which-advisories-are-reported)).

| Section | In the config file (key: input) | Inputs only |
| --- | --- | --- |
| (top level) | `notify`, `agent-prompt` | `github-token`, `repository`, `config-file` |
| `scanning:` | `lookback-days`, `new-dependency-check`, `new-dependency-lookback`, `baseline`, `images`, `exploit-signals`, `fail-on-findings` | `scan-path`, `osv-scanner-version` |
| `ai:` | `provider`: `ai-provider`, `model`: `ai-model`, `code-context`: `ai-code-context`, `usage-in-notifications`: `ai-usage-in-notifications` | `ai-api-key`, `claude-code-oauth-token`, `ai-base-url` |
| `fixes:` | `create-pr`, `ai-fix`, `ai-fix-allowed-tools` | none |
| `slack:` | `mention`: `slack-mention`, `max-length`: `slack-max-length` | `slack-webhook-url` |
| `jira:` | `project-key`: `jira-project-key`, `issue-type`: `jira-issue-type`, `assignee-account-id`: `jira-assignee-account-id`, `labels`: `jira-labels`, `email`: `jira-email` | `jira-base-url`, `jira-api-token` |
| `linear:` | `team`: `linear-team`, `project`: `linear-project`, `labels`: `linear-labels`, `assignee`: `linear-assignee`, `state`: `linear-state`, `priority`: `linear-priority` | `linear-api-key` |
| `email:` | `to`: `email-to`, `from`: `email-from`, `smtp-port`, `smtp-username` | `smtp-host`, `smtp-password`, `smtp-tls` |
| `github-issue:` | `assignees`: `issue-assignees`, `labels`: `issue-labels`, `mention`: `issue-mention` | none |
| `webhook:` | none | `webhook-url`, `webhook-auth-header` |
| `google-sheets:` | `id`: `google-sheets-id`, `tab`: `google-sheets-tab` | `google-service-account-json` |
| `security-tab:` | `upload-sarif` | none |

Reading YAML is the one thing GitSwabbed doesn't do with Python's standard
library alone. A copy of PyYAML's pure-Python reader is bundled in `vendor/`
(see `vendor/README.md`), so runs install and download nothing, and it's only
loaded when the repo has a config file.

Each setting is described in `action.yml`.

### Who can change the settings file

The settings file cannot take credentials, but anyone who can edit
`.github/git-swabbed.yml` can change how GitSwabbed behaves, including:

- which AI provider and model it uses, and whether it opens fix pull requests
  and lets the AI change code (`ai.provider`, `ai.model`, `fixes.create-pr`,
  `fixes.ai-fix`);
- which tools the AI fix may use (`fixes.ai-fix-allowed-tools`): adding `Bash`
  lets it run commands on the runner;
- where advisory details go, for channels whose credentials are set
  (`email.to`, `jira.project-key`, `github-issue.*`).

Protect the default branch and require a review for changes under
`.github/`: add a CODEOWNERS entry such as `/.github/ @your-org/security` (or
a person, on a personal account) and turn on "Require review from Code
Owners" in the branch protection rule. For tighter control, pass these
settings as inputs from repository or organisation variables; an input wins
over the file, but only when it is set, so an empty variable falls back to
the file.

With the all-repos workflow, each watched repo's own settings file is read
and used with the central workflow's secrets and token, so anyone who can
merge into a watched repo can change these settings for it. Set the ones
that matter as inputs in the central workflow.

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
  "baseline scan". A re-baseline still leaves out what was reported in the
  last 30 days, which the seen list remembers.
- **Repeats.** The list of reported advisories and the package snapshot live
  in the Actions cache, which is only saved when the job succeeds. So an
  occasional repeat alert is expected: after a failed delivery, and when
  the cache is evicted after 7 days without a run, which also makes the next
  run a first run that reports everything again. Renaming the repo keeps
  the list: it is cached under the repo's numeric ID, and a list cached
  under the name before v1.1.3 is picked up on the first run. An org
  workflow looks the ID up with its `github-token`. If the token cannot see
  the repo, it warns and caches the list under the name, so a rename starts
  it again. A temporary failure (a rate limit or a server error) is retried
  three times and then fails the job, which reports nothing, rather than
  run without the list.
- **`fail-on-findings`** fails the job whenever something is reported, so
  nothing is cached and the same alert repeats on every run: a recent
  advisory until it is older than `lookback-days`, and an old advisory in a
  new dependency until it is fixed. The job's error says how many
  advisories made it fail.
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
notification, for handing the work to a coding agent of your own. It covers
up to 30 advisories, leaving out any the fix pull request resolves, and is
never cut: if a message has no room for it, a pointer to the run summary,
which always has it, takes its place.

### What the AI costs

Every run that uses AI adds an **AI usage** table to the job summary: for
triage and for AI fixes, the model, the number of calls, the input, output and
cache tokens, the cost in USD and the time taken. The `ai-tokens` and
`ai-cost-usd` outputs give the run's totals. They are there whether or not
the [usage counts](#usage-counts) are on.

- Tokens are what each service reports: Anthropic's and OpenAI's `usage`,
  Gemini's `usageMetadata`, and Claude Code's JSON result, which covers every
  model it called. Gathering code context makes no AI call of its own: the
  lines it adds are counted in triage's input.
- Claude Code reports its own cost. For Anthropic's API, the cost is worked
  out from the list prices in `AI_PRICES` in `git_swabbed.py`, dated in
  `AI_PRICES_AS_OF`. Any other model, or an `ai-base-url` address, shows its
  tokens and an unknown cost, and `ai-cost-usd` is then empty.

The notifications show it too. Each one from a run that used AI ends with a
line such as `AI: 5.7k tokens, about $0.02 (claude-sonnet-5-5)`, summing
triage and any AI fix ("cost unknown" when any cost is unknown). A message
cut to fit a channel keeps the line. On a public repo, a GitHub issue shows
it to anyone: the model, tokens and estimated cost. The webhook gets an `ai_usage` field (`tokens`,
`cost_usd`, and the `uses` listed in [Usage counts](#usage-counts)), the
Google Sheets log gets "AI tokens for this run" and "AI cost for this run
(USD)" columns (the run's totals, repeated on each of its rows, so sum one
row per run), and a fix pull request names what its AI fix used. Set
`ai-usage-in-notifications: "false"` (in the config file,
`ai.usage-in-notifications: false`) to leave all of these out. Any other
value also leaves them out, with a warning; in the config file it's an
error.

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
  act on assignment or labels. The default labels are `security,clap-clinic`,
  kept from before the rename until v2.
- **Linear**: `linear-assignee`, `linear-labels` and `linear-state`, for
  automations or agents that act on assignment, labels or state.
- **Slack**: `slack-mention` to ping a person or bot. Slack gets a short
  overview rather than the full list: counts by severity, the fix pull
  request, any ticket links, then the AI triage or one line per affected package (most urgent
  first, up to 10), and a link to the run for the details. With
  `agent-prompt`, the prompt is added whole if it fits; if not, Slack gets a
  pointer to the run summary, which always has it.
  `slack-webhook-url` can also be a Workflow Builder webhook trigger
  (`hooks.slack.com/triggers/...`). Its message step takes far less text than
  an incoming webhook, so the message is cut to 2500 characters with a link
  to the run (change it from 200 to 39000 with `slack-max-length`). The
  trigger also gets these text variables, which you can declare in the
  trigger and place in the message:
  - `text`: the whole message, mention and title included. Use it alone.
  - `title` and `summary`: the title, and the message without the mention
    and title, for a message that lays out `{title}` itself.
  - `repository`, `count`, `run_url`, `pull_request_url` and `ticket_url`
    (the first Jira, Linear or GitHub issue the run opened), each empty when
    there is none.

  Keep the wording you add around the variables short: the message step's
  own limit (about 3000 characters) counts it too. A message step that fails
  inside Slack is not reported back to the action.
- **GitHub issue**: `issue-assignees`, `issue-labels`, `issue-mention`.
- **Jira, Linear and GitHub issues** get a short overview rather than the full list:
  the count by severity, the fix pull request, the AI triage, the 5 most
  urgent advisories (those still needing work before those the pull request
  fixes; then malware, actively exploited, new before old on a first or baseline run,
  and severity),
  how many more there are with a link to the run, and the agent prompt.
  Outside GitHub Actions, with no run to link to, every advisory is listed.
- **Webhook**: the findings as JSON to any URL, including the agent prompt.
  Its `event` is `clap_clinic.findings`, kept from before the rename until
  v2.
- **Google Sheets**: one row per finding as a running log.

**Links to the ticket.** When Jira, Linear or `github-issue` is in `notify`,
those channels send first, and the others link to what they opened: Slack's
message, the email and the run summary get a line such as `Linear ticket:
GIT-1 https://linear.app/...` near the top, the webhook gets a `tickets`
list (`channel`, `key` and `url` for each), and a Slack Workflow Builder
trigger gets `ticket_url`. (With a very low `slack-max-length`, a long
title can leave no room for the ticket line in Slack.) If a ticket channel fails, the others still send,
without its link. Google Sheets doesn't get one, so existing sheets keep
their columns. The ticket channels don't link to each other.

## Linear

`notify: linear` creates one Linear issue per run with new advisories, like
Jira: the same title and short overview (Linear shows the Markdown as it
is), the AI triage and, with `agent-prompt`, the agent prompt.

1. In Linear, open **Settings > Security & access > Personal API keys** and
   create a key. It acts as you. It needs to read (to look up the team,
   project, state, user and labels) and to create issues: choose **Read**
   and **Create issues** rather than full access, and limit it to the team
   if you like. An OAuth app token with the `read` and `issues:create`
   scopes works too. The setup check's `live` mode confirms the reading.
2. Add it as a secret and pass it to the action:

   ```
   gh secret set SWAB_LINEAR_API_KEY
   ```

   ```yaml
   with:
     notify: linear
     linear-api-key: ${{ secrets.SWAB_LINEAR_API_KEY }}
     linear-team: SEC
   ```

| Input | Config file | |
|---|---|---|
| `linear-api-key` | input only | Required. A personal API key or OAuth token, from a secret. |
| `linear-team` | `linear.team` | Required. The team's key (`SEC`) or ID. |
| `linear-project` | `linear.project` | The name or ID of a project the team is part of. |
| `linear-labels` | `linear.labels` | Label names from the team or the workspace (not a parent team's). One that isn't found, a label group, or a second label from one group is warned about and left off. |
| `linear-assignee` | `linear.assignee` | A user's email or ID. |
| `linear-state` | `linear.state` | A workflow state name, such as `Triage` or `Todo`. Default: the team's default state. |
| `linear-priority` | `linear.priority` | `auto` (the default) sets it from the worst severity in the run: malware and critical Urgent, high High, moderate Medium, low or unknown Low. `none` leaves it unset; `0` to `4` sets that priority. |

A team, project, state or assignee that can't be found fails the Linear
channel with a message naming the setting; the other channels still send.
Each name is looked up when the issue is created, so renaming one in Linear
needs the setting changed too. Run the setup check with `live` to test them
all without creating anything.

## Alerts in the Security tab

With `upload-sarif: "true"`, each run also uploads every advisory currently
in the repo's lockfiles to GitHub code scanning, so they show as alerts under
the repo's **Security** tab (tool "GitSwabbed"). This sits alongside the
notifications, not instead of them:

- Notifications report what is new; the Security tab shows what is open now.
  Every current advisory is uploaded each run, old or already reported, and
  an alert closes on its own once a later run no longer finds it.
- Each alert points at the lockfile, with the advisory's severity, the fixed
  versions and a link to osv.dev. Alerts can be filtered, assigned and
  dismissed with a reason in GitHub's own screens, and show on pull requests.
- The job needs `security-events: write` under `permissions` (see
  `example-workflow.yml`; the installer adds it when you say yes). If
  `github-token` is a personal access token instead, it needs the
  `security_events` scope (fine-grained: Code scanning alerts, read and
  write).
- Code scanning is free on public repos. Private repos need GitHub Code
  Security. Without it, or without the permission, the run warns and carries
  on: notifications still go out and the job does not fail because of it.
- Advisories in container images (`images`) are not uploaded: an alert needs
  a file in the repo to point at.
- Only the repo the workflow runs in: the organisation-wide workflow, and
  pull requests from forks, skip the upload with a notice.
- Each `scan-path` keeps its own set of alerts, so jobs that scan different
  folders of one repo don't close each other's. If you change `scan-path`,
  the old path's alerts stay open until you delete its configuration on the
  repo's code scanning tool status page. Alerts point at the lockfile
  from the repo root; with a fix pull request, they belong to the commit that
  was scanned, not the fix.
- The SARIF file is also given as the `sarif-file` output, for anyone who
  wants to upload it elsewhere.

## Benchmark

`.github/workflows/benchmark.yml` scans popular public repos with
GitSwabbed and counts what it flags, as a rough measure of coverage on real
projects. It's only run from another workflow, so call it from a **private**
repo of ours: its results list advisories in other people's projects, and
they stay in that repo's artifacts. Each repo is cloned shallowly and read;
nothing is notified, opened or uploaded, and no secret is passed in. As in
any scan, exploit signals fetch CISA's public list and look up EPSS scores
for the advisories' CVE IDs.

```yaml
name: Benchmark
on:
  workflow_dispatch:
    inputs:
      count: {type: number, default: 50}
      repos: {type: string, default: ""}
jobs:
  benchmark:
    uses: Breakwell92/GitSwabbed/.github/workflows/benchmark.yml@v1
    with:
      # A run started by hand passes numbers as text: fromJSON turns them back.
      count: ${{ fromJSON(inputs.count) }}
      repos: ${{ inputs.repos }}
```

1. **Picking the repos.** It searches GitHub for the most-starred public
   repos in each language (JavaScript, TypeScript, Python, PHP, Java, Go,
   Ruby, Rust and C# by default; `languages`), with at least `min-stars`
   stars (1000), not forks or archived, and pushed to in the last 6 months.
   It takes one repo from each language in turn until it has `count` (50,
   at most 256), keeping only repos that commit a lockfile; a language that
   runs out leaves its turns to the others. The job summary lists the
   repos it skipped and why. Each repo is pinned to its current commit. To repeat a
   run, pass its list as `repos` (`owner/name@sha`, comma or space
   separated); `repos.json` in the results has it.
2. **Scanning.** One job per repo, `max-parallel` (10) at a time, runs
   GitSwabbed (`git-swabbed-ref`, default `v1`, pinned to its commit for the
   whole run; the benchmark's scripts come from it too, so it must be
   v1.1.11 or later) with `baseline: true`, so
   every current advisory counts whatever its age. A scan that fails or
   takes longer than `scan-timeout-minutes` (20, at most 100) is listed as
   failed, never as clean.
3. **Results.** The last job writes a table to the job summary and uploads
   `benchmark.csv`, `benchmark.json` and `repos.json` as the `benchmark`
   artifact: per repo, the lockfiles and manifests in the checkout (a repo
   with none counts as failed), advisories by severity, malware,
   actively exploited, fixable and scan time; and totals, including repos
   with at least one advisory, advisories by ecosystem and the median a
   repo. As in notifications, an advisory counts once for each lockfile it
   is found in; the distinct count has each advisory once a repo.

The counts show how much GitSwabbed flags, not whether each advisory
matters to the code as used, or whether anything was missed. osv-scanner
resolves Maven dependencies from `pom.xml`, transitive ones included,
follows a repo's own `osv-scanner.toml` ignores, and counts a lockfile it
can't read as clean. Each scan caches an empty list of reported advisories
under the scanned repo's numeric ID in the calling repo; GitHub removes them
after 7 days unused.

The action's `results-file` output, which the benchmark reads, is a JSON
file with each scan's counts and advisories, for anyone comparing scans.

## Usage counts

GitSwabbed sends its author one anonymous count per run, so they can see how
many repos use it, how many advisories it flags, and what the AI costs. It's
on by default.

### What is sent

One event to [PostHog](https://posthog.com) (EU cloud), after the
notifications have gone out. A run that finds nothing still sends it, so
quiet repos count too. It has exactly these fields; a test fails if one is
added without updating this list:

```json
{
  "event": "gitswabbed run",
  "distinct_id": "<the same value as repo>",
  "properties": {
    "schema": 1,
    "repo": "3f9c…",
    "version": "v1",
    "advisories_flagged": 3,
    "ai": [
      {
        "use": "triage",
        "route": "api",
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "calls": 1,
        "input_tokens": 5120,
        "output_tokens": 610,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.0163,
        "cost_source": "price-table",
        "seconds": 7.4
      }
    ],
    "$process_person_profile": false,
    "$geoip_disable": true
  }
}
```

- `repo` is a SHA-256 hash of the repository's numeric ID with a fixed
  GitSwabbed salt. It stays the same across runs and renames, so distinct
  values count repos, but it can't be turned back into a name. If the ID
  isn't known (the list of reported advisories is then cached by name),
  nothing is sent.
- `version` is the ref the workflow uses GitSwabbed at: a release tag such as
  `v1` or `v1.2.0`, `main`, or a commit. Any other ref, such as a branch of
  your own copy, is sent as `other`, since its name could say whose it is.
- `advisories_flagged` is the `findings-count` output.
- `ai` has one entry per kind of AI use: `triage` and `fix`. It's empty when
  no AI was used. Each entry has the figures from
  [What the AI costs](#what-the-ai-costs). `route` is `api` or
  `claude-code`. `provider` is `anthropic`, `openai`, `gemini`, or `custom`
  for an `ai-base-url` address. Neither that address nor its model name
  (often a deployment named after the organisation) is sent: both are just
  `custom`. Other model names are sent as configured. `cost_source` is
  `price-table`, `claude-code` or `unknown` (with `cost_usd` null).
- The two `$` fields tell PostHog to create no person profile and to work out
  no location from the request's address.

Nothing else: no repo, org or user names, no package or advisory names, no
code, prompts or replies, no run links. PostHog receives the runner's IP
address, as with any request; the project is set to discard it.

### Turning it off

- In the workflow: `telemetry: "false"`.
- In `.github/git-swabbed.yml`: `telemetry: false`.
- Any value other than `true` or `false` (such as `no` or `off`) also
  sends nothing, with a warning; in the config file it's an error.
- For every repo in an organisation: the example workflows and the installer
  pass `telemetry: ${{ vars.SWAB_TELEMETRY }}`, so setting the organisation
  variable `SWAB_TELEMETRY` to `false` turns it off everywhere at once.

It's also never sent from forks, from runs outside GitHub Actions, by
`check-setup`, or when a setting has an error (in the config file, its
`telemetry` setting may then not apply). Whether the repo is a fork comes from the run's event, or from
GitHub when the event doesn't say; no answer counts as not a fork. Sending has a 5-second timeout and is
never retried. A failure never changes the run: it's at most a debug line in
the log.

`telemetry-url` and `telemetry-key` say where the counts go. They are inputs
only, so a config file can't redirect them, and `telemetry: false` wins over
both. The key is PostHog's public project key: it can send events but not
read them.

## Good to know

- With `ai-code-context` on (the default), a few lines of your source are
  sent to the AI provider.
- With a Claude subscription token, Claude Code also loads hooks and MCP
  servers configured in the scanned repo.
- Email uses TLS on port 465 and STARTTLS on other ports when the server
  offers it, so a plain internal relay (for example port 25) works; the
  advisory list then crosses the network unencrypted. If the server does not
  offer STARTTLS and `smtp-username` is set, the email fails rather than send
  the password unencrypted, unless `smtp-tls` is `none`, which turns TLS off
  on every port. The server's certificate is not verified, so TLS protects
  against someone listening, not against someone impersonating the server.
- Brand-new advisories often have no EPSS score for a day or so.
- osv-scanner is pinned to v2.7.1 (`osv-scanner-version`), and the download is
  checked against the release's published SHA-256 checksums. Claude Code is
  pinned to version 2.1.346.
- The AI triage, the AI fix and the `agent-prompt` prompt cover at most the
  30 most urgent findings, so a large first run stays within a model's
  limits. The triage is asked for about 200 words and never more than
  300: at most 5 packages (plus any malware), the most urgent first,
  naming any it left out. If a provider
  reports that its reply stopped early (the length limit, a content filter,
  a refusal), the triage is marked as cut short or incomplete; an empty reply
  falls back to the plain list. The workflow run summary, email, webhook and Google Sheets get
  every finding; Slack, Jira and GitHub issues get a short overview that
  links to the run for the rest.
- The Google Sheets log has a "New dependency" column (column O), then "AI
  tokens for this run" (P) and "AI cost for this run (USD)" (Q). A sheet
  that already had a header row does not get new headings: type them into
  O1, P1 and Q1.
- Malware reports can be false positives; check a fresh one before acting.
- A package your lockfile installs from the repo itself is never matched
  against registry advisories, so a malware report on a squatted copy of its
  name doesn't flag your own code. That's a `link:`, `file:`, `portal:` or
  `workspace:` package in `yarn.lock`, `package-lock.json`,
  `npm-shrinkwrap.json` or `pnpm-lock.yaml`, or a `path` repository in
  `composer.lock`. Each one skipped gets a line in the log. A registry copy of
  the same name, or a lockfile that can't be read, is checked as before.
- The action pins `actions/cache` v6.1.0, and the examples and installer pin
  `actions/checkout` v7.0.1, each by commit SHA so a moved tag cannot change
  them. Both run on Node.js 24, so self-hosted runners need Actions Runner
  2.327.1 or later.

## Ideas not built yet

Pull request checks, SBOM export, licence
checks, leaked-secret scanning, end-of-life version checks, severity
thresholds and an ignore list, time-to-fix tracking, a weekly all-clear digest.
