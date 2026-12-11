# Profile statistics

The collector uses GitHub's official APIs for `m-mehdi-sec` and writes a versioned JSON snapshot. GitHub Actions renders the snapshot into three SVG cards and publishes changed cards to the default branch. The profile README displays GitHub Activity, Programming Languages, and Repository Traffic.

## What the snapshot measures

| Field | Method |
| --- | --- |
| `schema_version`, `github_login`, `collected_at` | Schema version, target GitHub login, and the UTC time collection began. |
| `contributions` | GitHub GraphQL's `contributionCalendar.totalContributions` for 365 UTC calendar days, including the current day up to the collection time. The object contains the inclusive `from` and `to` timestamps and the calendar `total`. GitHub decides what counts as a contribution. The total can include anonymized activity if GitHub exposes it under the profile's contribution settings. The query requests only the aggregate. The automated workflow uses public read access to reflect publicly visible contribution activity. [GitHub GraphQL user schema](https://docs.github.com/en/graphql/reference/users) · [Contribution visibility](https://docs.github.com/en/account-and-profile/concepts/contributions-on-your-profile) |
| `public_repository_count` | The REST `public_repos` field. The collector checks it against the complete, paginated list of public repositories owned by the account. This count includes public forks, archives, and the profile repository. [REST user endpoint](https://docs.github.com/en/rest/users/users#get-a-user) · [REST repository listing](https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user) |
| `public_code_project_count` | A project is a public, non-forked repository owned by the account that reports at least one byte in a language classified as `programming` by GitHub Linguist. Archived and disabled repositories and `m-mehdi-sec/m-mehdi-sec` are excluded. The same set of projects supplies the language totals. [Linguist classifications at v9.8.2](https://github.com/github-linguist/linguist/blob/ebda35ed17a8c60935e25f0a9845507b1417e479/lib/linguist/languages.yml) |
| `language_bytes`, `language_total_bytes` | Sum the byte counts from each qualifying repository's REST language endpoint by language name. The total is the sum of those sums. Markup, prose, and data are excluded. GitHub's endpoint determines what files count, including repository-specific Linguist overrides. The snapshot contains raw counts and does not calculate percentages. [REST language endpoint](https://docs.github.com/en/rest/repos/repos#list-repository-languages) · [Linguist overrides](https://github.com/github-linguist/linguist/blob/main/docs/overrides.md) |

REST requests for the account, repositories, and language totals are unauthenticated and read data that GitHub exposes publicly at the time of each request. The only fetched file is the public language catalog at the pinned Linguist revision. Bump that revision after reviewing upstream classifications when the collector encounters a new language.

## Repository traffic

The optional `repository_traffic` snapshot uses GitHub's daily views and clones endpoints for all discovered public repositories owned by `m-mehdi-sec`. GitHub reports a 14-day API window in daily UTC buckets. Each response can span up to 15 UTC dates. Live responses can end on different dates, so the collector allows the earliest expected bucket to shift back one day. The chart includes all validated dates and can span 16 UTC dates when delayed and current windows overlap. A chart point sums the traffic GitHub returned for that date. Repositories whose response windows omit the date do not contribute to that point. Both metrics use the same repositories, each with validated data from both endpoints. [GitHub REST traffic endpoints](https://docs.github.com/en/rest/metrics/traffic)

| Metric | Definition |
| --- | --- |
| Views | Sum of GitHub's view counts across covered repositories. |
| Unique visitors | Sum of GitHub's full-window unique visitor counts for each covered repository. |
| Clones | Sum of GitHub's clone counts across covered repositories. |
| Unique cloners | Sum of GitHub's full-window unique cloner counts for each covered repository. |
| Daily chart | Views and clones summed across covered repositories for each UTC date. |

Totals and unique counts use GitHub's window-level values for each repository. Daily unique counts are used only for validation. The same person can be included in the unique count for more than one repository. The coverage label shows how many public repositories contributed data. If some repositories are inaccessible, the card displays **Partial data** and the collection log lists each exclusion with its HTTP status. HTTP 403 indicates denied access. HTTP 404 can indicate unavailable access or a repository that moved or disappeared. Excluded repositories contribute no rows or counts.

Create a fine-grained personal access token with `m-mehdi-sec` as the resource owner. Select **Only select repositories**, include the public repositories to cover, and grant **Administration: Read-only**. Save it as the repository Actions secret `PROFILE_TRAFFIC_TOKEN` under **Settings / Secrets and variables / Actions**. The workflow supplies it only to the collection step. [GitHub traffic endpoint permissions](https://docs.github.com/en/rest/metrics/traffic) and [managing fine-grained personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).

Set an expiration and rotate the token before it expires. Replace the Actions secret with the replacement token, then run the workflow manually to verify coverage. New public repositories are discovered automatically. Edit the token's repository selection to include each new public repository you want counted. Until it has access to both endpoints, the new repository appears as an exclusion.

## Scheduled updates and GitHub settings

The **Update profile statistics** workflow runs every six hours at 00:23, 06:23, 12:23 and 18:23 UTC and supports **Run workflow** on the default branch of the public profile repository. Enable GitHub Actions and allow the pinned GitHub checkout and artifact actions if repository policy restricts them. The default branch's protection rules must permit the workflow token's direct push for automatic publishing to succeed. The publishing job requests `contents: write` itself, so the repository-wide default token permissions can stay read-only. [Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [Branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)

The GitHub GraphQL API requires a bearer token. The collection step attempts the query with the job's built-in `GITHUB_TOKEN` unless the optional `PROFILE_STATS_TOKEN` repository secret is set. If GraphQL rejects the built-in token, create an expiring fine-grained token with **Public repositories** access and add it under **Settings → Secrets and variables → Actions** as `PROFILE_STATS_TOKEN`. Use public read access for this token. It is supplied only to the collection step. GitHub REST repository and language requests remain unauthenticated. [GraphQL authentication](https://docs.github.com/en/graphql/guides/forming-calls-with-graphql) · [Fine-grained token setup](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

The collection job runs with `contents: read`. It saves the snapshot and all three validated SVGs in runner temporary storage, compares the SVGs with the checkout, and uploads the files as an immutable artifact. When at least one card changes, the publishing job downloads that run's artifact, checks that the default branch still points to the SHA used for collection, and validates all three downloaded SVGs before staging them. It checks the staged diff again before committing and pushing with the built-in token. A concurrent branch update can reject the normal push. A new run can collect from the new branch tip.

If traffic is unavailable or invalid, the renderer retains the previous traffic SVG byte-for-byte if that file passes SVG validation. If no valid previous SVG is available, the renderer produces the **Traffic data unavailable** card. GitHub Activity and Programming Languages can still be published. The current snapshot and log describe current traffic availability, so a retained card may show an older date range.

The workflow has schedule and manual triggers. Its commits do not trigger another run. A base statistics collection failure, SVG validation failure in the publication job, or rejected push leaves the published cards in place. Successful collection jobs upload `profile-stats.json` and all three SVGs in an artifact named `profile-stats-<run-id>-<attempt>`. [GitHub token events and permissions](https://docs.github.com/en/actions/concepts/security/github_token) and [GitHub Actions artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts).

## Local collection

For a local run, set `GITHUB_TOKEN` in the environment from a secure source. Set `PROFILE_TRAFFIC_TOKEN` in the environment as well to collect traffic. Run with Python 3.10 or later.

```sh
python scripts/collect_profile_stats.py --output profile-stats.json
```

The script uses the Python standard library. It retries transient network and API failures within a bounded wait, validates the responses, and replaces the destination atomically only after collecting the entire snapshot. An error exits nonzero and preserves an existing output file.

## Rendering the SVG cards

Download `profile-stats.json` from a successful collection run, or generate it locally with the collector. From the repository root, render the three cards with Python 3.10 or later.

```sh
python scripts/render_profile_stats.py --input profile-stats.json
```

The renderer writes `assets/github-stats.svg`, `assets/languages.svg`, and `assets/repository-traffic.svg`. Use `--output-dir` to preview the cards elsewhere. Use `--previous-traffic-card PATH` to retain a traffic SVG from another directory when the latest data is unavailable. By default, the renderer uses the existing traffic file in the output directory. It validates and stages all three SVGs before replacing them and restores earlier replacements if a later replacement fails. A missing or invalid base snapshot leaves existing cards intact.

The repository includes cards generated from a verified snapshot. To create missing unavailable cards in a fresh output directory, run `python scripts/render_profile_stats.py --initialize`. This mode preserves existing cards. A verified snapshot with zero qualifying language bytes displays a separate empty state.

Language shares use the programming byte totals from the snapshot. The card shows up to five rows. When there are more than five languages, it lists the four largest and groups the rest under **Other**. The labels use largest-remainder rounding to tenths of a percent, and the segmented bar uses the underlying byte ratios. A positive share that rounds to zero is labeled `<0.1%`. Familiar GitHub language colors are adapted for the dark background. The statistics card uses the official GitHub Invertocat. All three cards use native SVG animation and respond to the system reduced-motion preference. [GitHub Linguist colors](https://github.com/github-linguist/linguist/blob/ebda35ed17a8c60935e25f0a9845507b1417e479/lib/linguist/languages.yml) · [GitHub Invertocat](https://primer.style/octicons/icon/mark-github-24/)

Run `python -B -m unittest discover -s tests -v` to test rendering with clearly labeled synthetic inputs. The tests write their cards only to temporary directories. The publishing job only receives snapshots collected by a scheduled or manually dispatched workflow run.
