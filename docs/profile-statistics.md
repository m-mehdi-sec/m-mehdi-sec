# Profile statistics

The collector uses GitHub's official APIs for `m-mehdi-sec` and writes a versioned JSON snapshot. GitHub Actions renders the snapshot into two SVG cards and publishes changed cards to the default branch. The profile README displays those files directly.

## What the snapshot measures

| Field | Method |
| --- | --- |
| `schema_version`, `github_login`, `collected_at` | Schema version, target GitHub login, and the UTC time collection began. |
| `contributions` | GitHub GraphQL's `contributionCalendar.totalContributions` for 365 UTC calendar days, including the current day up to the collection time. The object contains the inclusive `from` and `to` timestamps and the calendar `total`. GitHub decides what counts as a contribution. The total can include anonymized activity if GitHub exposes it under the profile's contribution settings. The query requests only the aggregate. The automated workflow uses public read access to reflect publicly visible contribution activity. [GitHub GraphQL user schema](https://docs.github.com/en/graphql/reference/users) · [Contribution visibility](https://docs.github.com/en/account-and-profile/concepts/contributions-on-your-profile) |
| `public_repository_count` | The REST `public_repos` field. The collector checks it against the complete, paginated list of public repositories owned by the account. This count includes public forks, archives, and the profile repository. [REST user endpoint](https://docs.github.com/en/rest/users/users#get-a-user) · [REST repository listing](https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user) |
| `public_code_project_count` | A project is a public, non-forked repository owned by the account that reports at least one byte in a language classified as `programming` by GitHub Linguist. Archived and disabled repositories and `m-mehdi-sec/m-mehdi-sec` are excluded. The same set of projects supplies the language totals. [Linguist classifications at v9.8.2](https://github.com/github-linguist/linguist/blob/ebda35ed17a8c60935e25f0a9845507b1417e479/lib/linguist/languages.yml) |
| `language_bytes`, `language_total_bytes` | Sum the byte counts from each qualifying repository's REST language endpoint by language name. The total is the sum of those sums. Markup, prose, and data are excluded. GitHub's endpoint determines what files count, including repository-specific Linguist overrides. The snapshot contains raw counts and does not calculate percentages. [REST language endpoint](https://docs.github.com/en/rest/repos/repos#list-repository-languages) · [Linguist overrides](https://github.com/github-linguist/linguist/blob/main/docs/overrides.md) |

REST requests for the account, repositories, and language totals are unauthenticated and read data that GitHub exposes publicly at the time of each request. The only fetched file is the public language catalog at the pinned Linguist revision. Bump that revision after reviewing upstream classifications when the collector encounters a new language.

## Scheduled updates and GitHub settings

The **Update profile statistics** workflow runs every six hours at 00:23, 06:23, 12:23 and 18:23 UTC and supports **Run workflow** on the default branch of the public profile repository. Enable GitHub Actions and allow the pinned GitHub checkout and artifact actions if repository policy restricts them. The default branch's protection rules must permit the workflow token's direct push for automatic publishing to succeed. The publishing job requests `contents: write` itself, so the repository-wide default token permissions can stay read-only. [Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [Branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)

The GitHub GraphQL API requires a bearer token. The collection step attempts the query with the job's built-in `GITHUB_TOKEN` unless the optional `PROFILE_STATS_TOKEN` repository secret is set. If GraphQL rejects the built-in token, create an expiring fine-grained token with **Public repositories** access and add it under **Settings → Secrets and variables → Actions** as `PROFILE_STATS_TOKEN`. Use public read access for this token. It is supplied only to the collection step. GitHub REST repository and language requests remain unauthenticated. [GraphQL authentication](https://docs.github.com/en/graphql/guides/forming-calls-with-graphql) · [Fine-grained token setup](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

The collection job runs with `contents: read`, saves its JSON and SVGs in runner temporary storage, and uploads them as an immutable artifact. It compares both SVGs against the checkout. The publishing job starts only when collection and rendering succeed and at least one SVG differs. It downloads that specific artifact, checks that the default branch still points to the SHA used for collection, and stages just `assets/github-stats.svg` and `assets/languages.svg`. It checks the staged diff again before committing and pushing with the built-in token. A concurrent branch update can reject the normal push. A new run can collect from the new branch tip.

The workflow has schedule and manual triggers. Its commits do not trigger another run. Collection or rendering failures skip publication. A rejected push leaves the last published cards in place. Successful collection jobs upload `profile-stats.json` and both validated SVGs in an artifact named `profile-stats-<run-id>-<attempt>`. [GitHub token events and permissions](https://docs.github.com/en/actions/concepts/security/github_token) · [GitHub Actions artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts)

## Local collection

For a local run, set `GITHUB_TOKEN` in the environment from a secure source, then run with Python 3.10 or later.

```sh
python scripts/collect_profile_stats.py --output profile-stats.json
```

The script uses the Python standard library. It retries transient network and API failures within a bounded wait, validates the responses, and replaces the destination atomically only after collecting the entire snapshot. An error exits nonzero and preserves an existing output file.

## Rendering the SVG cards

Download `profile-stats.json` from a successful collection run, or generate it locally with the collector. From the repository root, render both cards with Python 3.10 or later.

```sh
python scripts/render_profile_stats.py --input profile-stats.json
```

The renderer writes `assets/github-stats.svg` and `assets/languages.svg`. Use `--output-dir` to preview the cards elsewhere. It checks the snapshot version, account, contribution window, and totals before rendering. It validates and stages both SVGs before replacing either card. A missing or invalid snapshot leaves existing cards intact. If the second file replacement fails, the renderer restores the first card.

The repository includes cards generated from a verified snapshot. To create missing unavailable cards in a fresh output directory, run `python scripts/render_profile_stats.py --initialize`. This mode preserves existing cards. A verified snapshot with zero qualifying language bytes displays a separate empty state.

Language shares use the programming byte totals from the snapshot. The card shows up to five rows. When there are more than five languages, it lists the four largest and groups the rest under **Other**. The labels use largest-remainder rounding to tenths of a percent, and the segmented bar uses the underlying byte ratios. A positive share that rounds to zero is labeled `<0.1%`. Familiar GitHub language colors are adapted for the dark background. The statistics card uses the official GitHub Invertocat. Both cards use native SVG animation and respond to the system reduced-motion preference. [GitHub Linguist colors](https://github.com/github-linguist/linguist/blob/ebda35ed17a8c60935e25f0a9845507b1417e479/lib/linguist/languages.yml) · [GitHub Invertocat](https://primer.style/octicons/icon/mark-github-24/)

Run `python -B -m unittest discover -s tests -v` to test rendering with clearly labeled synthetic inputs. The tests write their cards only to temporary directories. The publishing job only receives snapshots collected by a scheduled or manually dispatched workflow run.
