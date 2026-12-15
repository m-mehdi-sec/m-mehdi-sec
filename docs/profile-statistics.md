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

The collector authenticates REST requests for the public account, repository list, language totals, and pinned Linguist catalog with the statistics credential. It uses public endpoints and validates repository ownership and visibility before collecting language data. Bump the Linguist revision after reviewing upstream classifications when the collector encounters a new language.

## Repository traffic

The optional `repository_traffic` object uses GitHub's daily views and clones endpoints for all discovered public repositories owned by `m-mehdi-sec`. Its version 2 format records the traffic observation timestamp (`observed_at`), repository coverage, and a report for each repository. Each successful endpoint report preserves GitHub's window-level count and unique count and the UTC dates and counts of all explicit daily buckets. Repository reports include any endpoint exclusions and their reasons. [GitHub REST traffic endpoints](https://docs.github.com/en/rest/metrics/traffic)

Each endpoint may span up to 15 UTC date buckets. The collector validates the response structure and totals, then checks the age of the **latest explicit bucket** against the UTC observation date. A repository qualifies when both endpoints have a latest bucket no more than three calendar days old. Empty responses preserve their source totals in the snapshot but cannot establish a reporting date. Stale, empty, inaccessible, or invalid endpoints exclude the repository pair, and other usable pairs can still contribute. The log shows exclusions, including the latest date of stale endpoints. Authentication failures and exhausted rate limits stop further traffic requests while preserving pairs already validated.

| Card field | Meaning |
| --- | --- |
| Views and clones | Sums of GitHub's full reported-window counts for the covered repositories. |
| Unique visitors and cloners | Sums of GitHub's full reported-window unique counts per repository. The same person can be included for more than one repository. |
| Daily chart | Each metric has a point only when every covered repository returned a bucket for that date. Explicit zeroes are plotted on the zero baseline. A neutral dashed mark just below the baseline identifies a day with incomplete views or clones. The corresponding series leaves a gap for that day. |
| Reported dates and totals | The visible UTC range spans the earliest and latest explicit buckets across the covered endpoints. **Totals share reported dates** means every endpoint supplied the same date set. **Totals sum varying windows** means the tiles combine different reported date sets. Tiles use endpoint totals even when chart points are absent, so chart points alone may not sum to the tiles. |
| Freshness and coverage | The coverage fraction counts usable repository pairs. **Delayed at collection** means at least one covered endpoint ends more than one UTC calendar day before collection. **Provisional at collection** means at least one includes the UTC collection day, which was still in progress. Both labels can appear together. **Recent at collection** means every covered endpoint ends on the UTC day before collection. The footer shows the UTC collection date. The published card displays those labels until a new snapshot is published. |

Valid source corrections can lower counts or move the reported range earlier. Each successful run uses its own validated responses.

Create a fine-grained personal access token with `m-mehdi-sec` as the resource owner. Select **Only select repositories**, include the public repositories to cover, and grant **Administration: Read-only**. Save it as the repository Actions secret `PROFILE_TRAFFIC_TOKEN` under **Settings / Secrets and variables / Actions**. The workflow supplies it only to the collection step. [GitHub traffic endpoint permissions](https://docs.github.com/en/rest/metrics/traffic) and [managing fine-grained personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).

Set an expiration and rotate the token before it expires. Replace the Actions secret with the replacement token, then run the workflow manually to verify coverage. New public repositories are discovered automatically. Edit the token's repository selection to include each new public repository you want counted. Until it has access to both endpoints, the new repository appears as an exclusion.

## Scheduled updates and GitHub settings

The **Update profile statistics** workflow uses cron `37 * * * *` for best-effort runs at minute 37 of every UTC hour. It also supports **Run workflow** on the default branch of the public profile repository. Enable GitHub Actions and allow the pinned GitHub checkout and artifact actions if repository policy restricts them. The default branch's protection rules must permit the workflow token's direct push for automatic publishing to succeed. The publishing job requests `contents: write` itself, so the repository-wide default token permissions can stay read-only. GitHub can delay or drop scheduled runs and can disable schedules in public repositories after 60 days without repository activity. To verify unattended operation, look for a run with event `schedule` on the deployed version. Manual runs verify collection and publication only. [Schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) · [Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [Branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)

The workflow maps the existing public-read `PROFILE_STATS_TOKEN` repository secret to `GITHUB_TOKEN` during collection. The collector uses it for GraphQL and public REST reads. If the secret is unset, the workflow supplies the built-in Actions token. The collector verifies cross-repository access through the required authenticated reads of the pinned Linguist catalog and each eligible repository's languages endpoint. A denied read stops base collection and leaves the published cards in place. `PROFILE_TRAFFIC_TOKEN` is used exclusively for traffic. Requests go to `https://api.github.com` and redirects are rejected. [Actions token scope](https://docs.github.com/en/actions/concepts/security/github_token) · [Fine-grained token setup](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

Scheduled and manual runs share one concurrency group across both jobs. An active run can finish, and a newer request can replace an older pending run. The collection job runs with `contents: read` and checks out the latest default-branch tip when it starts, including cards published by the preceding run. It saves the snapshot and all three validated SVGs in runner temporary storage, compares the SVGs with that checkout, and uploads the files as an immutable artifact. When at least one card changes, the publishing job downloads that run's artifact, checks that the default branch still points to the SHA actually checked out by collection, and validates all three downloaded SVGs before staging them. It checks the staged diff again before committing and pushing with the built-in token. A concurrent branch update can reject the normal push. A new run can collect from the new branch tip.

When no usable traffic is available, the renderer publishes the existing **Traffic data unavailable** state with blank metric tiles. GitHub Activity and Programming Languages can still be published. If GitHub does not start a run, the published static SVG cannot update its own status. Its visible collection and reporting dates show the age of the last published observation.

The workflow has schedule and manual triggers. Its commits do not trigger another run. A base statistics collection failure, SVG validation failure in the publication job, or rejected push leaves the published cards in place. Successful collection jobs upload `profile-stats.json` and all three SVGs in an artifact named `profile-stats-<run-id>-<attempt>`. [GitHub token events and permissions](https://docs.github.com/en/actions/concepts/security/github_token) and [GitHub Actions artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts).

## Profile image freshness

The README uses relative paths to the three SVGs on the default branch. GitHub serves these images through its own cache, so the profile can briefly display an earlier version after a successful publish. The files at the latest statistics commit provide a direct check of what was published. GitHub controls cache expiry for these assets, and its Camo purge guidance concerns externally hosted images. [Relative image paths](https://docs.github.com/en/get-started/writing-on-github/getting-started-with-writing-and-formatting-on-github/basic-writing-and-formatting-syntax#images) ? [Camo cache guidance](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-anonymized-urls#removing-an-image-from-camos-cache)

## Local collection

For a local run, set `GITHUB_TOKEN` in the environment from a secure source. Set `PROFILE_TRAFFIC_TOKEN` in the environment as well to collect traffic. Run with Python 3.10 or later.

```sh
python scripts/collect_profile_stats.py --output profile-stats.json
```

The script uses the Python standard library. It allows up to three attempts per request and a total of 120 seconds of retry waits shared across one collection run. It honors `Retry-After` and a primary rate-limit reset when provided. Secondary limits without timing headers require at least a one-minute wait. If the required wait exceeds the remaining budget, the collector ends that request without retrying early. It keeps credentials and response bodies out of error logs. A base collection failure exits nonzero and preserves an existing output file. A traffic-only failure records unavailable traffic and allows the base snapshot to be written. [GitHub REST rate-limit guidance](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#handle-rate-limit-errors-appropriately)

## Rendering the SVG cards

Download `profile-stats.json` from a successful collection run, or generate it locally with the collector. From the repository root, render the three cards with Python 3.10 or later.

```sh
python scripts/render_profile_stats.py --input profile-stats.json
```

The renderer writes `assets/github-stats.svg`, `assets/languages.svg`, and `assets/repository-traffic.svg`. Use `--output-dir` to preview the cards elsewhere. Older artifacts with only pre-aggregated traffic rows still render the base cards. Their traffic card displays **Traffic data unavailable** because those rows cannot establish which daily buckets GitHub returned. It validates and stages all three SVGs before replacing them and restores earlier replacements if a later replacement fails. A missing or invalid base snapshot leaves existing cards intact.

The repository includes cards generated from a verified snapshot. To create missing unavailable cards in a fresh output directory, run `python scripts/render_profile_stats.py --initialize`. This mode preserves existing cards. A verified snapshot with zero qualifying language bytes displays a separate empty state.

Language shares use the programming byte totals from the snapshot. The card shows up to five rows. When there are more than five languages, it lists the four largest and groups the rest under **Other**. The labels use largest-remainder rounding to tenths of a percent, and the segmented bar uses the underlying byte ratios. A positive share that rounds to zero is labeled `<0.1%`. Familiar GitHub language colors are adapted for the dark background. The statistics card uses the official GitHub Invertocat. All three cards use native SVG animation and respond to the system reduced-motion preference. [GitHub Linguist colors](https://github.com/github-linguist/linguist/blob/ebda35ed17a8c60935e25f0a9845507b1417e479/lib/linguist/languages.yml) · [GitHub Invertocat](https://primer.style/octicons/icon/mark-github-24/)

Run `python -B -m unittest discover -s tests -v` to test rendering with clearly labeled synthetic inputs. The tests write their cards only to temporary directories. The publishing job only receives snapshots collected by a scheduled or manually dispatched workflow run.
