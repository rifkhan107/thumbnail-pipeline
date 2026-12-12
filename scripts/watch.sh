#!/usr/bin/env bash
# Record queue depth, worker pods and nodes every 5 seconds as CSV.
# Usage: QUEUE_URL=... scripts/watch.sh > scaling.csv
set -u
echo "time,visible,in_flight,desired_pods,ready_pods,nodes"
while true; do
  read -r visible in_flight < <(aws sqs get-queue-attributes --queue-url "$QUEUE_URL" \
    --attribute-names ApproximateNumberOfMessages ApproximateNumberOfMessagesNotVisible \
    --query 'Attributes.[ApproximateNumberOfMessages,ApproximateNumberOfMessagesNotVisible]' \
    --output text)
  read -r desired ready < <(kubectl get deploy thumbnail-worker -n thumbs \
    -o jsonpath='{.spec.replicas} {.status.readyReplicas}')
  nodes=$(kubectl get nodes --no-headers 2>/dev/null | wc -l)
  echo "$(date +%H:%M:%S),$visible,$in_flight,${desired:-0},${ready:-0},$nodes"
  sleep 5
done
