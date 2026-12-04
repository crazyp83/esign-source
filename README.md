# esign-source

One source for every unsigned IPA. Add it once in eSign. When a repo publishes a new IPA on GitHub Releases, this list updates on its own.

## Add this source in eSign

The source URL is:

```
https://raw.githubusercontent.com/crazyp83/esign-source/main/esign.json
```

That address starts working after this repository's pull request is merged to `main`.

1. Copy the URL.
2. Open eSign and go to the **Sources** tab.
3. Tap **+**, paste the URL, and save.
4. Open an app, download the IPA, then sign it with your own certificate and install it.

eSign reads the same JSON format as an AltStore Classic source. Each app has `name`, `bundleIdentifier`, `version`, `versionDate`, `downloadURL`, `size`, `iconURL`, and `localizedDescription`. The IPAs are unsigned. iOS will not open one until eSign has signed it.

## What is listed

`esign.json` is the file eSign downloads. It lists an app only when the newest normal GitHub Release (not a draft, not a prerelease) has an `.ipa` file. The name, bundle id, description, and icon come from that repo's `docs/esign.json`, or from the `app` object in `repos.json` when that file is not on the default branch yet.

A release with no IPA, including the old `vunknown` releases that only linked to Dropbox, is ignored. An app that is not ready yet is left out, and it shows up on a later run once a release IPA exists. No certificate, token, or password is stored in this repository.

## Add another app

1. On that app's default branch, add `docs/esign.json` in the same shape as [battle_of_the_bulges](https://github.com/crazyp83/battle_of_the_bulges/blob/main/docs/esign.json). Point `iconURL` at a raw GitHub URL for the icon in that repo, usually `docs/icon.png`.
2. Publish the unsigned IPA as a file on a GitHub Release. A workflow artifact is not enough: eSign needs a public download URL, and artifacts expire and require a login.
3. Add one line to [`repos.json`](repos.json):

```json
"owner/repo"
```

4. Wait for the next scheduled run, or run it yourself: **Actions → Update eSign source → Run workflow**.

The workflow commits `esign.json` only when a download URL, size, or version changed. A repo that does not have `docs/esign.json` yet can instead be an object with `repo` and `app` (name, bundle id, description, icon). The file in that repo replaces the object once it exists. Stash keeps an object as a fallback; its `docs/esign.json` is what the source uses.

## How the list is rebuilt

[`.github/workflows/update-source.yml`](.github/workflows/update-source.yml) runs every 6 hours and when you start it by hand. It uses the built-in `GITHUB_TOKEN` with `contents: write`. [`scripts/build_esign_source.py`](scripts/build_esign_source.py) reads `repos.json`, fetches each repo's `docs/esign.json` and releases from the public GitHub API, and writes `esign.json`.

Name, description, tint, and icon come from `docs/esign.json`. The download URL, file size, version, and date come from the release asset. If `docs/esign.json` has no `iconURL`, the script looks for `docs/icon.png` or `Icon-1024.png` in that repo.

## Stash

Stash is `crazyp83/Stash4iOS`. Its bundle id is `com.crazyp83.stash4ios`. `docs/esign.json` on `main` supplies the name, description, and icon. The fallback in `repos.json` uses the same bundle id.

The generator takes the highest version tag that has an `.ipa`. `ios-1.0.0` is chosen over `ios-1.0`. A release whose notes name a different bundle id is skipped, so the `ios-1.0` asset (bundle id `org.doylerules.stash`) is not listed.

## Not listed yet

- **Cockham Superheroes.** [PR #1](https://github.com/crazyp83/Cockham_Superheroes/pull/1) is open. `docs/esign.json` is on that branch, not on `main`. The only release (`vunknown`) has no IPA.
- **Apocalypse.** [PR #1](https://github.com/crazyp83/apocalypse/pull/1) is open. `docs/esign.json` is on that branch, not on `main`. There are no releases.
