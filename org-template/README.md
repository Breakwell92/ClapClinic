# GitSwabbed for a whole organisation

This repo is a template. It runs [GitSwabbed](https://github.com/Breakwell92/GitSwabbed)
across every repo in a GitHub organisation or personal account, from one
central repo. Every day it checks each repo's dependencies for newly published
security advisories, and tells you about the ones that affect you: in Slack,
Jira, Linear, email, a webhook, GitHub issues or a Google Sheet. The other repos need
no changes.

> This repo is generated from [`org-template/`](https://github.com/Breakwell92/GitSwabbed/tree/main/org-template)
> in GitSwabbed, and its workflow from GitSwabbed's
> [`example-org-workflow.yml`](https://github.com/Breakwell92/GitSwabbed/blob/main/example-org-workflow.yml).
> Suggest changes there, not here.

## Set it up

### 1. Copy this repo

Click **Use this template** > **Create a new repository**. Pick the owner
whose repos you want watched (your organisation, or your own account), give
it a name such as `security`, and make it **Private**: its run logs list your
repos and their advisories.

Until you add the token in step 3, the daily run fails with "The token is
empty". If you won't finish today, disable **GitSwabbed (all repos)** in the
Actions tab and enable it again at step 5.

If your organisation only allows selected actions, allow
`Breakwell92/GitSwabbed/*` (Settings > Actions > General).

### 2. Make a token

The workflow needs a token that can reach the repos to watch. With a
fine-grained personal access token, the repos you give it are the repos that
get scanned.

[Open the token form, already filled in](https://github.com/settings/personal-access-tokens/new?name=GitSwabbed&description=GitSwabbed%20organisation-wide%20scan&expires_in=90&contents=write&issues=write&pull_requests=write)

The link fills in the name, a 90-day expiry and these permissions:

| Permission | Why |
|---|---|
| Contents: read and write | read each repo's lockfiles; write only to push a fix pull request's branch |
| Issues: read and write | open an issue per finding batch, with the `github-issue` channel |
| Pull requests: read and write | open fix pull requests, with `create-pr` |

The link can't choose repositories, so on the form:

- set **Resource owner** to the organisation if the repos belong to one
  (or add `&target_name=your-org` to the link). An organisation may need to
  approve the token before it works;
- under **Repository access**, choose **Only select repositories** and pick
  the repos to watch. Every private repo you pick is scanned.

If you'll only use Slack, email, Jira, Linear, a webhook or Google Sheets, read-only
access is enough: set Contents to read-only and leave out Issues and Pull
requests.

**Public repos** are left out unless you list them in
[`.github/git-swabbed.yml`](.github/git-swabbed.yml), because a fine-grained
token can read every public repo, not only the ones you picked.

A classic token works too, but it reaches every private repo its user can see.
GitHub App tokens aren't supported yet: an app's token lasts an hour, so it
can't be stored as a secret, and the workflow has no step to make one.

### 3. Add the secrets

In your new repo, add the token as the secret `SWAB_ORG_TOKEN`
(Settings > Secrets and variables > Actions), or with the GitHub CLI:

```
gh secret set SWAB_ORG_TOKEN
```

Then choose where findings go, in
[`.github/workflows/git-swabbed.yml`](.github/workflows/git-swabbed.yml).
It sends them to Slack and a webhook by default:

1. Set `notify:` to the channels you want, separated by commas. It appears
   twice, in the list step and in the scan step: keep both the same.
2. Add each channel's secrets, with `gh secret set NAME`.
3. Add each channel's lines to the scan step's `with:` block, below
   `notify:`. Slack and the webhook are already there.

| Channel | `notify` name | Secrets |
|---|---|---|
| Slack | `slack` | `SWAB_SLACK_WEBHOOK_URL` |
| Webhook | `webhook` | `SWAB_WEBHOOK_URL` |
| GitHub issues in each repo | `github-issue` | none: it uses `SWAB_ORG_TOKEN` |
| Jira | `jira` | `SWAB_JIRA_EMAIL`, `SWAB_JIRA_API_TOKEN` |
| Linear | `linear` | `SWAB_LINEAR_API_KEY` |
| Email | `email` | `SWAB_SMTP_USERNAME`, `SWAB_SMTP_PASSWORD` (if your server needs a login) |
| Google Sheets | `google-sheets` | `SWAB_GOOGLE_SERVICE_ACCOUNT_JSON` |

The lines to add for each channel:

```yaml
          # Jira
          jira-base-url: https://your-company.atlassian.net
          jira-project-key: SEC
          jira-email: ${{ secrets.SWAB_JIRA_EMAIL }}
          jira-api-token: ${{ secrets.SWAB_JIRA_API_TOKEN }}

          # Linear
          linear-api-key: ${{ secrets.SWAB_LINEAR_API_KEY }}
          linear-team: SEC

          # Email
          smtp-host: smtp.example.com
          smtp-port: 587
          smtp-username: ${{ secrets.SWAB_SMTP_USERNAME }}
          smtp-password: ${{ secrets.SWAB_SMTP_PASSWORD }}
          email-to: security@example.com
          email-from: gitswabbed@example.com   # needed if there's no login

          # Google Sheets (share the sheet with the service account's email)
          google-sheets-id: the-id-from-the-sheet-url
          google-service-account-json: ${{ secrets.SWAB_GOOGLE_SERVICE_ACCOUNT_JSON }}
```

`jira-base-url` and `smtp-host` must go here. `jira-project-key`,
`linear-team`, `email-to` and `google-sheets-id` can instead go in a repo's own
`.github/git-swabbed.yml`, to send that repo's findings elsewhere.

**Fix pull requests:** add `create-pr: "true"` in both places `notify:`
appears. The token needs Contents and Pull requests write access.

For AI triage and the other options, see the comments in the workflow and
[GitSwabbed's README](https://github.com/Breakwell92/GitSwabbed#settings).
The setup check in step 4 says which secret or setting is missing, and
where to add it.

### 4. Check the setup

Run **GitSwabbed setup check** from the Actions tab, or:

```
gh workflow run check-setup.yml
```

It scans nothing and sends nothing. For each repo the token reaches, it lists
every secret and setting your choices need, tests each credential with
read-only calls, and checks the token can write what it must (issues, fix
pull requests) there. Anything missing fails the run and says how to fix it.
It runs again by itself whenever you change the settings file or a workflow.

### 5. Run it

Run **GitSwabbed (all repos)** once by hand from the Actions tab. After that
it runs every day at 06:17 UTC.

The first run reports every advisory that currently affects each repo. Later
runs only report what's new.

## What happens on each run

- A first job lists the repos to scan, and its summary says what it found
  and what it skipped, and why. Archived repos and forks are skipped.
- Each repo then gets its own job, up to 5 at a time, which checks out that
  repo and scans it.
- Notifications go where you chose. GitHub issues and fix pull requests are
  opened in the scanned repo, not here.
- A repo's own `.github/git-swabbed.yml`, if it has one, applies to that repo.
  The workflow's `with:` settings win over it.

## Costs and limits

- One job per repo, every day. In private repos each job uses GitHub Actions
  minutes, usually a minute or two; public repos are free.
- One run can scan at most 256 repos, GitHub's limit for a matrix. Narrow the
  token's repository access if you reach it.
- Each repo's list of reported advisories is cached in this repo's Actions
  cache.

## Turning it off

Disable the **GitSwabbed (all repos)** workflow from the Actions tab, or
delete the token.
