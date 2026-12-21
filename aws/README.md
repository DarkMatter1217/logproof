# Putting LogProof on AWS

Nothing here has been run yet. These are the files and the order to use them in once there is an AWS account. Set `REGION`, `ACCOUNT` and `BUCKET` in your shell first. Bucket names are shared by everyone on AWS, so add something of your own.

```bash
export REGION=us-east-1
export ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
export BUCKET=logproof-$ACCOUNT
```

1. **Budget first.** `aws/setup_budget.sh you@example.com` creates the $5 a month budget with email alerts at 80% and 100%. An alert only warns you. It does not switch anything off.

2. **Raw log and trained files in a private bucket.** New buckets block public access by default. Leave it that way, because the raw log must not be shared again.

   ```bash
   aws s3 mb s3://$BUCKET --region $REGION
   aws s3 cp data/raw/HDFS_v1/HDFS.log s3://$BUCKET/HDFS_v1/HDFS.log
   aws s3 sync artifacts s3://$BUCKET/artifacts --exclude mlflow.db
   ```

3. **Postgres.** Either RDS or a Postgres container. Copy the local database over instead of loading it again, then create the read-only user:

   ```bash
   docker compose exec -T db pg_dump -U logproof -d logproof -Fc --no-owner --no-privileges > logproof.dump
   pg_restore --no-owner -h <db-host> -U logproof -d logproof logproof.dump
   PGHOST=<db-host> PGPASSWORD=<app-password> POSTGRES_USER=logproof POSTGRES_DB=logproof READER_PASSWORD=<reader-password> bash docker/02_reader_role.sh
   ```

4. **Image.** Create an ECR repository called `logproof`, build for the CPU type the service uses, and push.

5. **Service.** Use ECS. AWS App Runner stopped taking new customers on April 30, 2026. Give the task role `app_role_policy.json` and nothing else (replace `__BUCKET__` and `__BEDROCK_MODEL_ARN__`). Set these variables, with the two database URLs coming from Secrets Manager or Parameter Store rather than plain text:

   | Variable | Value |
   |---|---|
   | `LOGPROOF_DATABASE_URL` | app user |
   | `LOGPROOF_READER_DATABASE_URL` | read-only user |
   | `LOGPROOF_ARTIFACTS_URI` | `s3://$BUCKET/artifacts` |
   | `LOGPROOF_LOG_URI` | `s3://$BUCKET/HDFS_v1/HDFS.log` |
   | `LOGPROOF_LLM_PROVIDER` | `bedrock` |
   | `LOGPROOF_LLM_MODEL` | the Bedrock model ID |
   | `LOGPROOF_AWS_REGION` | `$REGION` |

   The API has no login. Anyone with the public address can make it call Bedrock, so keep it stopped between demos.

6. **Bedrock runs.** Put the model's current prices in `LOGPROOF_LLM_PRICE_INPUT_PER_MTOK` and `LOGPROOF_LLM_PRICE_OUTPUT_PER_MTOK`, run `LOGPROOF_RESULTS_DIR=results/bedrock uv run logproof evaluate --n 20`, and read the cost column in `results/bedrock/grounding.md`. The separate folder keeps the local results as they are. Then decide how many sessions the final run can afford.

7. **Dashboard.** `aws/put_dashboard.sh $REGION`. The app prints its metrics as JSON log lines and the ECS `awslogs` driver turns them into CloudWatch metrics, so the app needs no permission for this.

8. **Deploy from GitHub.** The `deploy` job in `.github/workflows/ci.yml` is off until the repository variable `AWS_DEPLOY_ENABLED` is `true`. It also needs the variables `AWS_REGION`, `ECS_CLUSTER` and `ECS_SERVICE`, and the secret `AWS_DEPLOY_ROLE_ARN`. No AWS access keys are stored in GitHub.

9. **Stop it when idle.** `aws/idle.sh stop` and `aws/idle.sh start`. A database or a load balancer that runs all month costs more than $5 by itself, so this step matters.
