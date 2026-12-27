#!/usr/bin/env bash
# Verify the existing dev artifact, then preview or promote only audio retention.
set -Eeuo pipefail
umask 077
cd "$(dirname "$0")/.."
mode=${1:?use dev or prod}
[[ "$mode" == dev || "$mode" == prod ]]
[[ $(git branch --show-current) == main && -z $(git status --porcelain) ]]
commit=$(git rev-parse HEAD)
git merge-base --is-ancestor "$commit" origin/main
root="$HOME/.local/share/talkingboats"
candidate="$root/release-candidates/asr/$commit"
artifact="$candidate/release.tar.gz"
digest=$(sha256sum "$artifact" | cut -d' ' -f1)
[[ $(cat "$candidate/artifact.sha256") == "$digest" ]]
python="$HOME/miniforge3/envs/dell/bin/python"
jq -e --arg commit "$commit" --arg digest "$digest" \
  '.commit == $commit and .artifact_sha256 == $digest and .dev_playwright_passed == true' \
  "$candidate/dev-smoke.json" >/dev/null
releases="$root/releases/audio-budget"
stage="$releases/$commit"
mkdir -p "$stage"
exec 9>"$releases/.lock"
flock -w 10 9
unit=talkingboats-audio-budget
if [[ "$mode" == dev ]]; then
  [[ $# == 1 ]]
  # Do not rewrite a deployed service's files on a later preview.
  if [[ -f "$stage/preview.sha256" ]]; then
    (cd "$stage" && sha256sum -c --quiet preview.sha256)
    (cd "$stage" && "$python" -I -B audio_budget.py target.json)
    exit 0
  fi
  for path in src/talkingboats/audio_budget.py "deploy/systemd/$unit."{service,timer}.example; do
    tar -xOzf "$artifact" -- "$path" >"$stage/${path##*/}"
    git show "$commit:$path" | cmp - "$stage/${path##*/}"
  done
  sed "s/@COMMIT@/$commit/" "$stage/$unit.service.example" >"$stage/$unit.service"
  cp "$stage/$unit.timer.example" "$stage/$unit.timer"
  systemd-analyze --user verify "$stage/$unit.service" "$stage/$unit.timer"
  tofu -chdir=infra/opentofu init -input=false -lockfile=readonly >/dev/null
  tofu -chdir=infra/opentofu output -json | jq -e '{
      dev_raw_audio_bucket: .dev_raw_audio_bucket.value,
      prod_clip_freshness_alert_topic_arn: .prod_clip_freshness_alert_topic_arn.value
    }' >"$stage/target.json"
  (cd "$stage" && "$python" -I -B audio_budget.py target.json) | tee "$stage/preview.log"
  (cd "$stage" && sha256sum audio_budget.py target.json "$unit.service" "$unit.timer") \
    >"$stage/preview.sha256"
  printf 'event=audio_budget_preview commit=%s sha256=%s\n' "$commit" "$digest"
  exit 0
fi
tag=${2:?annotated release tag required}
approval=${3:?release approval required}
[[ $# == 3 && "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ $(git cat-file -t "refs/tags/$tag") == tag ]]
[[ $(git rev-parse "refs/tags/$tag^{commit}") == "$commit" ]]
"$python" scripts/verify_asr_approval.py "$approval" "$tag" "$commit" "$digest" \
  "$candidate/dev-smoke.json"
(cd "$stage" && sha256sum -c --quiet preview.sha256)
tar -xOzf "$artifact" -- src/talkingboats/audio_budget.py | cmp - "$stage/audio_budget.py"
units="$HOME/.config/systemd/user"
backup=$(mktemp -d "$stage/previous-XXXXXXXX")
cp "$approval" "$backup/approval.json"
for suffix in service timer; do
  if [[ -e "$units/$unit.$suffix" ]]; then
    cp -a "$units/$unit.$suffix" "$backup/"
  fi
done
# A failed first run leaves the timer stopped for inspection. Never reset the
# old window automatically, as that could immediately expire retained audio.
systemctl --user is-active --quiet "$unit.service" && exit 1
if systemctl --user is-active --quiet "$unit.timer"; then
  systemctl --user stop "$unit.timer"
fi
install -m 0600 "$stage/$unit.service" "$stage/$unit.timer" "$units/"
systemctl --user daemon-reload
systemctl --user start "$unit.service"
systemctl --user enable --now "$unit.timer"
systemctl --user is-active --quiet "$unit.timer"
printf 'event=audio_budget_deployed tag=%s commit=%s sha256=%s at=%s\n' \
  "$tag" "$commit" "$digest" "$(date -u +%FT%TZ)" | tee "$backup/deployment.log"
