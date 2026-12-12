# Thumbnail pipeline: Lambda + SQS + EKS

An event-driven job pipeline. You upload an image to S3. A Lambda function validates it and queues a job in SQS. Worker pods on Amazon EKS (Auto Mode) take the job and generate thumbnails. Failed jobs are retried and then sent to a dead-letter queue.

![Architecture](docs/architecture.png)

📖 **Step-by-step walkthrough:** [Build a Serverless-to-Kubernetes Job Pipeline with Lambda, SQS and EKS (Part 1)](https://dev.to/aws-builders/build-a-serverless-to-kubernetes-job-pipeline-with-lambda-sqs-and-eks-part-1-5ehk) on dev.to

## What's inside

```text
├── serverless/
│   ├── template.yaml          # S3 bucket, SQS queue + DLQ, Lambda producer (AWS SAM)
│   └── src/producer/app.py    # validates uploads and sends jobs to SQS
├── worker/
│   ├── worker.py              # SQS consumer that generates 128px and 512px thumbnails
│   ├── requirements.txt
│   └── Dockerfile
├── iam/worker-policy.json     # least-privilege policy for the worker pods
├── k8s/worker.yaml            # Namespace, ServiceAccount, Deployment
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

## Cleanup

The EKS cluster costs money every hour it runs (control plane, nodes and the Auto Mode management fee), so delete everything when you're done:

```bash
kubectl delete namespace thumbs
eksctl delete cluster --name $CLUSTER --region $AWS_REGION
aws s3 rm s3://$BUCKET_NAME --recursive
sam delete --stack-name $STACK --region $AWS_REGION --no-prompts
aws ecr delete-repository --repository-name thumbnail-worker --region $AWS_REGION --force
aws iam delete-policy --policy-arn $POLICY_ARN
```

## Design notes

- **Delete after success:** the worker deletes a message only after the thumbnails are written. Failed jobs reappear after the 60-second visibility timeout, and after 3 attempts they move to the DLQ.
- **Idempotent output:** output keys depend only on the input file name, so processing the same message twice is harmless. SQS standard queues deliver at least once.
- **Separate prefixes:** the trigger fires only on `incoming/` and the workers write to `thumbnails/`, so writing a thumbnail never triggers another job.
- **Graceful shutdown:** on `SIGTERM` the worker finishes its current batch before exiting.
- **No ingress:** the workers pull from SQS, so they need no Service, load balancer or open ports.

## Coming in Part 2

Autoscaling the workers on queue depth with KEDA, all the way down to zero pods.
