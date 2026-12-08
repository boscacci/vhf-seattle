#!/usr/bin/env bash
set -Eeuo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
environment="${1:-}"
tag=""
case "${environment}:$#" in
  dev:1) site=dev.seattleboatradio.com ;;
  prod:3) site=seattleboatradio.com; tag="$2"; approval="$(realpath "$3")" ;;
  *) echo 'Usage: release_visitor_analytics.sh dev | prod TAG APPROVAL.json' >&2; exit 2 ;;
esac
cd "${root}"
[[ -z "$(git status --porcelain)" ]] || { echo 'Clean checkout required.' >&2; exit 2; }
[[ "$(aws sts get-caller-identity --query Account --output text)" == 062008221187 ]] || {
  echo 'AWS account does not own Seattle Boat Radio.' >&2; exit 2;
}

commit="$(git rev-parse HEAD)"
if [[ "${environment}" == prod ]]; then
  [[ "$(git branch --show-current)" == main ]]
  git merge-base --is-ancestor "${commit}" origin/main
  [[ "${tag}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
  [[ "$(git cat-file -t "refs/tags/${tag}")" == tag ]]
  commit="$(git rev-parse "refs/tags/${tag}^{commit}")"
fi
git merge-base --is-ancestor "${commit}" origin/main

candidate="${HOME}/.local/share/talkingboats/release-candidates/visitor-analytics/${commit}"
install -d -m 0700 "${candidate}"
exec 9>"${candidate}/release.lock"
flock -w 30 9
work="$(mktemp -d)"
trap 'rm -rf -- "${work}"' EXIT
artifact="${candidate}/release.tar.gz"
if [[ "${environment}" == dev && ! -e "${artifact}" ]]; then
  git archive --format=tar "${commit}" | gzip -n > "${work}/release.tar.gz"
  sha256sum "${work}/release.tar.gz" | cut -d ' ' -f 1 > "${work}/artifact.sha256"
  install -m 0600 "${work}/release.tar.gz" "${artifact}.pending"
  install -m 0600 "${work}/artifact.sha256" "${candidate}/artifact.sha256"
  mv "${artifact}.pending" "${artifact}"
fi
digest="$(cat "${candidate}/artifact.sha256")"
[[ "$(sha256sum "${artifact}" | cut -d ' ' -f 1)" == "${digest}" ]]
tar -xzf "${artifact}" -C "${work}"
if [[ "${environment}" == prod ]]; then
  "${HOME}/miniforge3/envs/dell/bin/python" "${root}/scripts/verify_asr_approval.py" \
    "${approval}" "${tag}" "${commit}" "${digest}" "${candidate}/dev-smoke.json"
fi

aws_region=us-west-2
stack="talkingboats-visitor-analytics-${environment}"
aws cloudformation deploy --region "${aws_region}" --stack-name "${stack}" \
  --template-file "${work}/infra/cloudformation/visitor-analytics.yaml" \
  --parameter-overrides "Environment=${environment}" --no-fail-on-empty-changeset
monitor_id="$(aws cloudformation describe-stacks --region "${aws_region}" --stack-name "${stack}" \
  --query 'Stacks[0].Outputs[?OutputKey==`MonitorId`].OutputValue | [0]' --output text)"
[[ "${monitor_id}" =~ ^[[:xdigit:]]{8}(-[[:xdigit:]]{4}){3}-[[:xdigit:]]{12}$ ]]
jq -n --arg monitorId "${monitor_id}" '{monitorId: $monitorId, sessionSampleRate: 1}' \
  > "${work}/public-site/assets/rum-config.json"

if [[ "${environment}" == dev ]]; then
  state="${HOME}/.local/state/talkingboats"
  install -d -m 0755 "${state}"
  install -m 0644 "${work}/public-site/assets/rum-config.json" "${state}/visitor-analytics-dev.json.pending"
  mv -fT "${state}/visitor-analytics-dev.json.pending" "${state}/visitor-analytics-dev.json"
  TALKINGBOATS_RELEASE_COMMIT="${commit}" TALKINGBOATS_RELEASE_SHA256="${digest}" \
    "${work}/scripts/apply_optiplex_performance_release.sh" dev "${work}"
  if ! curl -fsS --max-time 10 "https://${site}/assets/rum-config.json" >/dev/null; then
    # The ASR dev drop-in can select a different application release.
    "${root}/scripts/release_asr_feedback.sh" build
    "${root}/scripts/release_asr_feedback.sh" dev
  fi
else
  "${work}/scripts/deploy_static_shell.sh" prod "${work}/public-site"
fi

TALKINGBOATS_RUM_SMOKE_BASE_URL="https://${site}" TALKINGBOATS_BROWSER_DEPENDENCY_ROOT="${root}" \
  node "${work}/scripts/visitor_analytics_browser_smoke.mjs"
if [[ "${environment}" == dev ]]; then
  printf '{"commit":"%s","artifact_sha256":"%s","dev_playwright_passed":true}\n' \
    "${commit}" "${digest}" > "${candidate}/dev-smoke.json"
else
  install -m 0600 "${approval}" "${candidate}/production-approval.json"
fi
printf 'event=visitor_analytics_deployed environment=%s commit=%s artifact_sha256=%s\n' \
  "${environment}" "${commit}" "${digest}"
