#!/usr/bin/env bash
# Releases the checked-out commit on Heroku and waits until the release is through.
#
# Heroku builds the commit while it is pushed. The release phase (Procfile) then migrates the
# database: a release whose migration fails is thrown away and the old version keeps running, but the
# push itself has succeeded by then. So the outcome is asked for afterwards.
set -euo pipefail

: "${HEROKU_APP:?}" "${HEROKU_API_KEY:?}"

# the token goes through a credential helper: it is in no address and in no list of processes
# shellcheck disable=SC2016
git -c credential.helper= \
    -c credential.helper='!f() { echo username=heroku; echo "password=${HEROKU_API_KEY}"; }; f' \
    push "https://git.heroku.com/${HEROKU_APP}.git" HEAD:refs/heads/main

latest_release() {
  curl -fsS --retry 3 "https://api.heroku.com/apps/${HEROKU_APP}/releases" \
    -H "Accept: application/vnd.heroku+json; version=3" \
    -H "Authorization: Bearer ${HEROKU_API_KEY}" \
    -H "Range: version ..; order=desc, max=1" \
    | jq -r '.[0] | "\(.status) v\(.version) (\(.description))"'
}

for _ in $(seq 1 60); do
  release="$(latest_release)"
  case "$release" in
    succeeded*) echo "Released: $release"; exit 0 ;;
    failed*) echo "::error::The release failed, the old version keeps running: $release"; exit 1 ;;
  esac
  sleep 5
done
echo "::error::The release is still not through after five minutes: ${release}"
exit 1
