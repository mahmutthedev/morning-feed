#!/usr/bin/env bash
# Publishes a built site folder to the gh-pages branch, which GitHub Pages serves.
# Used by the workflow at the end of an update, and by the update itself to show progress
# while Apify holds scraper runs back. Needs GH_TOKEN and GITHUB_REPOSITORY.
set -euo pipefail
cd "$1"
rm -rf .git
git init --quiet --initial-branch gh-pages
git config user.name "morning-feed"
git config user.email "morning-feed@users.noreply.github.com"
git add --all
git commit --quiet --message "Feed built $(date -u +'%Y-%m-%d %H:%M UTC')"
git push --quiet --force "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" gh-pages
rm -rf .git
