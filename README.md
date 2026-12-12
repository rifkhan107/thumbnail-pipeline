# Thumbnail pipeline: Lambda + SQS + EKS

An event-driven job pipeline. You upload an image to S3. A Lambda function validates it and queues a job in SQS. Worker pods on Amazon EKS (Auto Mode) take the job and generate thumbnails. Failed jobs are retried and then sent to a dead-letter queue.

![Architecture](docs/architecture.png)

📖 **Step-by-step walkthrough:** [Build a Serverless-to-Kubernetes Job Pipeline with Lambda, SQS and EKS (Part 1)](https://dev.to/aws-builders/build-a-serverless-to-kubernetes-job-pipeline-with-lambda-sqs-and-eks-part-1-5ehk) on dev.to

📈 **Autoscaling to zero with KEDA:** [Scale EKS Workers to Zero on SQS Queue Depth with KEDA (Part 2)](https://dev.to/aws-builders/scale-eks-workers-to-zero-on-sqs-queue-depth-with-keda-part-2-1hn2) on dev.to

## What's inside

```text
├── serverless/
│   ├── template.yaml          # S3 bucket, SQS queue + DLQ, Lambda producer (AWS SAM)
│   └── src/producer/app.py    # validates uploads and sends jobs to SQS
├── worker/
│   ├── worker.py              # SQS consumer that generates 128px and 512px thumbnails
│   ├── requirements.txt
│   └── Dockerfile
├── iam/
│   ├── worker-policy.json     # least-privilege policy for the worker pods
│   └── keda-policy.json       # KEDA may only read the queue depth (Part 2)
├── k8s/
│   ├── worker.yaml            # Namespace, ServiceAccount, Deployment
│   └── keda-scaledobject.yaml # scale workers 0-20 on SQS depth (Part 2)
├── scripts/
│   ├── load_test.py           # create N jobs with server-side S3 copies (Part 2)
│   └── watch.sh               # record queue depth, pods and nodes to CSV (Part 2)
└── docs/                      # architecture diagram (.png and editable .drawio)
```

## Prerequisites

AWS CLI v2, AWS SAM CLI, eksctl (with EKS Auto Mode support), kubectl, Docker and `envsubst`.

## Quick start

```bash
export AWS_REGION=ap-south-1 CLUSTER=thumbs STACK=thumbnail-pipeline
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)

# 1. EKS cluster (about 15 minutes)
eksctl create cluster --name $CLUSTER --region $AWS_REGION --enable-auto-mode

# 2. S3 + Lambda + SQS
(cd serverless && sam build && sam deploy --stack-name $STACK --region $AWS_REGION \
  --resolve-s3 --capabilities CAPABILITY_IAM)

get_output() { aws cloudformation describe-stacks --stack-name $STACK --region $AWS_REGION \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
export BUCKET_NAME=$(get_output BucketName) QUEUE_URL=$(get_output QueueUrl) QUEUE_ARN=$(get_output QueueArn)

# 3. Worker image
aws ecr create-repository --repository-name thumbnail-worker --region $AWS_REGION
export IMAGE_URI=$ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/thumbnail-worker:v1
aws ecr get-login-password --region $AWS_REGION | \
  docker login --username AWS --password-stdin $ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com
docker build --platform linux/amd64 -t $IMAGE_URI worker/ && docker push $IMAGE_URI

# 4. Pod permissions (EKS Pod Identity)
envsubst < iam/worker-policy.json > /tmp/worker-policy.json
export POLICY_ARN=$(aws iam create-policy --policy-name thumbnail-worker \
  --policy-document file:///tmp/worker-policy.json --query Policy.Arn --output text)
eksctl create podidentityassociation --cluster $CLUSTER --region $AWS_REGION \
  --namespace thumbs --service-account-name thumbnail-worker \
  --role-name thumbnail-worker-role --permission-policy-arns $POLICY_ARN

# 5. Deploy the workers
envsubst < k8s/worker.yaml | kubectl apply -f -
kubectl get pods -n thumbs -w
```

### Try it

```bash
aws s3 cp photo.jpg s3://$BUCKET_NAME/incoming/photo.jpg
aws s3 ls s3://$BUCKET_NAME/thumbnails/ --recursive
# thumbnails/128/photo.jpg
# thumbnails/512/photo.jpg
```

## Part 2: Autoscale on queue depth with KEDA

Replace the fixed `replicas: 2` with KEDA, so the workers scale from 0 to 20 pods on SQS backlog and back to 0 when the queue is empty.

```bash
# 6. KEDA's own identity: read-only access to the queue depth
envsubst < iam/keda-policy.json > /tmp/keda-policy.json
export KEDA_POLICY_ARN=$(aws iam create-policy --policy-name thumbnail-keda \
  --policy-document file:///tmp/keda-policy.json --query Policy.Arn --output text)
eksctl create podidentityassociation --cluster $CLUSTER --region $AWS_REGION \
  --namespace keda --service-account-name keda-operator \
  --role-name thumbnail-keda-role --permission-policy-arns $KEDA_POLICY_ARN

# 7. Install KEDA
helm repo add kedacore https://kedacore.github.io/charts && helm repo update
helm install keda kedacore/keda --version 2.21.1 --namespace keda --create-namespace --wait

# 8. Hand the replica count to KEDA
envsubst < k8s/keda-scaledobject.yaml | kubectl apply -f -
kubectl get scaledobject -n thumbs
```

### Load test

```bash
# Optional: make each job take ~2s longer, to mimic heavier work
kubectl set env deploy/thumbnail-worker -n thumbs SIMULATED_WORK_SECONDS=2

./scripts/watch.sh > scaling.csv &            # record queue, pods and nodes
python3 scripts/load_test.py $BUCKET_NAME seed.jpg 1000
```

In my run, 1,000 jobs scaled the workers 0 → 20 pods in about 90 seconds, drained the queue in under 4 minutes, and scaled back to 0 a minute later.

## Cleanup

The EKS cluster costs money every hour it runs (control plane, nodes and the Auto Mode management fee), so delete everything when you're done:

```bash
kubectl delete namespace thumbs
helm uninstall keda -n keda          # if you did Part 2
eksctl delete cluster --name $CLUSTER --region $AWS_REGION
aws s3 rm s3://$BUCKET_NAME --recursive
sam delete --stack-name $STACK --region $AWS_REGION --no-prompts
aws ecr delete-repository --repository-name thumbnail-worker --region $AWS_REGION --force
aws iam delete-policy --policy-arn $POLICY_ARN
aws iam delete-policy --policy-arn $KEDA_POLICY_ARN   # if you did Part 2
```

## Design notes

- **Delete after success:** the worker deletes a message only after the thumbnails are written. Failed jobs reappear after the 60-second visibility timeout, and after 3 attempts they move to the DLQ.
- **Idempotent output:** output keys depend only on the input file name, so processing the same message twice is harmless. SQS standard queues deliver at least once.
- **Separate prefixes:** the trigger fires only on `incoming/` and the workers write to `thumbnails/`, so writing a thumbnail never triggers another job.
- **Graceful shutdown:** on `SIGTERM` the worker finishes its current batch before exiting.
- **No ingress:** the workers pull from SQS, so they need no Service, load balancer or open ports.
- **Scale on backlog, not CPU:** KEDA targets 10 messages (visible + in flight) per pod, up to 20 pods, and scales to 0 after 60 seconds of an empty queue.
