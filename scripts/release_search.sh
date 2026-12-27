#!/usr/bin/env bash
# Promote only search files from the existing ASR dev candidate on the OptiPlex.
set -Eeuo pipefail
umask 077
cd "$(dirname "$0")/.."
tag=${1:?annotated release tag required}
approval=${2:?approval record required}
[[ $# == 2 && "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ $(git branch --show-current) == main && -z $(git status --porcelain) ]]
[[ $(git cat-file -t "refs/tags/$tag") == tag ]]
commit=$(git rev-parse "refs/tags/$tag^{commit}")
[[ $(git rev-parse HEAD) == "$commit" ]]
git merge-base --is-ancestor "$commit" origin/main
root="$HOME/.local/share/talkingboats"
candidate="$root/release-candidates/asr/$commit"
artifact="$candidate/release.tar.gz"
digest=$(sha256sum "$artifact" | cut -d' ' -f1)
[[ $(cat "$candidate/artifact.sha256") == "$digest" ]]
"$HOME/miniforge3/envs/dell/bin/python" scripts/verify_asr_approval.py \
  "$approval" "$tag" "$commit" "$digest" "$candidate/dev-smoke.json"

runtime="$HOME/repos/elliott-bay-vhf/.runtime/live-ais-deploy"
files=(src/talkingboats/security.py src/talkingboats/clip_search.py
       scripts/refresh_lexical_analysis.sh scripts/talkingboats_warm_search.sh)
record="$root/releases/search/$commit"
mkdir -p "$record"
exec 9>"$root/releases/search/.lock"
flock -w 10 9
stage=$(mktemp -d "$record/.stage-XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
tar -xzf "$artifact" -C "$stage" -- "${files[@]}"
for file in "${files[@]}"; do
  [[ -f "$runtime/$file" && ! -L "$runtime/$file" ]]
  git show "$commit:$file" | cmp - "$stage/$file"
done
lan=$(bash "$runtime/scripts/talkingboats_lan_address.sh")
backup=$(mktemp -d "$record/prior-XXXXXX")
cp -p "$approval" "$backup/approval.json"
for file in "${files[@]}"; do
  mkdir -p "$backup/$(dirname "$file")"
  cp -p "$runtime/$file" "$backup/$file"
done
apply_files() {
  local file mode
  for file in "${files[@]}"; do
    mode=644
    if [[ "$file" == scripts/* ]]; then mode=755; fi
    install -m "$mode" "$1/$file" "$runtime/$file.pending-$$"
    mv -fT "$runtime/$file.pending-$$" "$runtime/$file"
  done
}
rollback() {
  trap - ERR
  echo 'event=search_promotion status=rolling_back' >&2
  apply_files "$backup"
  systemctl --user restart talkingboats-api.service
  exit 1
}
trap rollback ERR
apply_files "$stage"
systemctl --user restart talkingboats-api.service
systemctl --user is-active --quiet talkingboats-api.service
curl --fail --silent --show-error --max-time 5 "http://$lan:8034/healthz" >/dev/null
trap - ERR
printf 'event=search_promotion status=healthy tag=%s commit=%s sha256=%s at=%s\n' \
  "$tag" "$commit" "$digest" "$(date -u +%FT%TZ)" | tee "$backup/deployment.log"
