#!/usr/bin/env bash
# Apply only an in-place delivery change on the account billing subscription.
set -euo pipefail
case "${1:-plan}" in plan|apply) ;; *) exit 2 ;; esac
cd "$(git rev-parse --show-toplevel)"
test -z "$(git status --porcelain)"
test "$(aws sts get-caller-identity --query Account --output text)" = 062008221187
umask 077
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
tf=(tofu -chdir=infra/opentofu)
"${tf[@]}" init -input=false -lockfile=readonly >/dev/null
TF_VAR_ais_ingest_token_sha256=$("${tf[@]}" show -json | jq -er '
  .values.root_module.resources[] | select(.address == "aws_lambda_function.ais_ingest")
  | .values.environment[0].variables.TALKINGBOATS_AIS_INGEST_TOKEN_SHA256
  | select(test("^[0-9a-f]{64}$"))')
export TF_VAR_ais_ingest_token_sha256
target=aws_ce_anomaly_subscription.service_alerts
"${tf[@]}" plan -input=false -lock-timeout=30s -target="$target" -out="$work/plan" >/dev/null
"${tf[@]}" show -json "$work/plan" | jq -e --arg target "$target" '
  all(.resource_changes[] | select(.mode == "managed" and .address != $target);
      .change.actions == ["no-op"]) and
  any(.resource_changes[] | select(.address == $target) | .change;
      (.actions == ["update"] or .actions == ["no-op"]) and
      (.before | del(.frequency,.subscriber)) == (.after | del(.frequency,.subscriber)) and
      .after.frequency == "DAILY" and (.after.subscriber | length) == 1 and
      .after.subscriber[0].type == "EMAIL" and (.after.subscriber[0].address | contains("@")))
' >/dev/null
echo 'Verified account billing email plan.'
if [[ ${1:-plan} == apply ]]; then
  "${tf[@]}" apply -input=false "$work/plan" >/dev/null
  aws ce get-anomaly-subscriptions --region us-east-1 --output json |
    jq -e 'any(.AnomalySubscriptions[]; .SubscriptionName == "talkingboats-service-cost-alerts"
      and .Frequency == "DAILY" and (.Subscribers | length) == 1
      and .Subscribers[0].Type == "EMAIL")' >/dev/null
  echo 'Verified daily cost anomaly email subscription in AWS.'
fi
