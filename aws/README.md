# Putting LogProof on AWS

Steps 1 to 7 were done on December 21, 2026 for a short test. The results and screenshots are in the [main README](../README.md#running-on-aws). I deleted everything except the budget afterwards, so the account costs nothing now. I have not set up step 8.

To set it up from the start, set `REGION`, `ACCOUNT` and `BUCKET` in your shell first. Bucket names are shared by everyone on AWS, so add something of your own.

```bash
export REGION=us-west-2
export ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
export BUCKET=logproof-$ACCOUNT
```

1. Set a budget first. I did this in the console: $5 a month with an email alert. `aws/setup_budget.sh you@example.com` makes the same budget from the terminal, with alerts at 80% and 100%. An alert is only an email. It does not switch anything off.

2. Copy the raw log and the trained files to a private bucket (26 files, 1.58 GB in my test). New buckets block public access by default. Leave it that way, because the licence does not allow sharing the raw log again.

   ```bash
   aws s3 mb s3://$BUCKET --region $REGION
   aws s3 cp data/raw/HDFS_v1/HDFS.log s3://$BUCKET/HDFS_v1/HDFS.log
   aws s3 sync artifacts s3://$BUCKET/artifacts --exclude mlflow.db
   ```

3. Create the Postgres database. I used RDS (`db.t4g.micro`, Postgres 17, 20 GB, encrypted, reachable only from the app) and kept the passwords in Parameter Store as `SecureString` values. A Postgres container works too. Copy the local database over, so the log does not have to be loaded again, and then create the read-only user. The copy took about 6 minutes, and all 13 tables had the same row counts as the local ones.

   ```bash
   docker compose exec -T db pg_dump -U logproof -d logproof -Fc --no-owner --no-privileges > logproof.dump
   pg_restore --no-owner -h <db-host> -U logproof -d logproof logproof.dump
   PGHOST=<db-host> PGPASSWORD=<app-password> POSTGRES_USER=logproof POSTGRES_DB=logproof READER_PASSWORD=<reader-password> bash docker/02_reader_role.sh
   ```

4. Create an ECR repository called `logproof`, build the image for the CPU type the service uses, and push it. I built it on a Mac and ran it on ARM Fargate.

5. Create the service on ECS. (AWS App Runner stopped taking new customers on April 30, 2026.) Give the task role `app_role_policy.json` and nothing else (replace `__BUCKET__` and `__ACCOUNT__`). Keep the two database URLs in Secrets Manager or Parameter Store, because they contain passwords. The service needs these variables:

   | Variable | Value |
   |---|---|
   | `LOGPROOF_DATABASE_URL` | app user |
   | `LOGPROOF_READER_DATABASE_URL` | read-only user |
   | `LOGPROOF_ARTIFACTS_URI` | `s3://$BUCKET/artifacts` |
   | `LOGPROOF_LOG_URI` | `s3://$BUCKET/HDFS_v1/HDFS.log` |
   | `LOGPROOF_LLM_PROVIDER` | `bedrock-mantle` |
   | `LOGPROOF_LLM_MODEL` | `qwen.qwen3-32b` |
   | `LOGPROOF_AWS_REGION` | `$REGION` |

   I used a cluster called `logproof` and a service called `logproof-api` (1 vCPU, 2 GB) with a public address and no load balancer. The firewall only let my own address in, on port 8000. The replay worker ran as a one-off task with the command `logproof replay --rate 500`.

   The API has no login. Anyone with the public address can make it call Bedrock, so keep it stopped between demos.

6. Run the grounding test on Bedrock. I did this from the laptop. On my account the normal Bedrock endpoint refused every model I tried, and its request limits are set to 0, so the app uses the newer `bedrock-mantle` endpoint, where Qwen3 32B works. Each request signs its own key from the AWS credentials the app runs with (the login on the laptop, the task role on ECS). The key lasts an hour and is never stored. The role policy only allows that one model, in `us-west-2`, with short-term keys. IAM Access Analyzer found no problems in it, and the running service could call Qwen3 32B with it. The results are in [results/bedrock/grounding.md](../results/bedrock/grounding.md).

7. Create the dashboard with `aws/put_dashboard.sh $REGION`. The app prints its metrics as JSON log lines, and CloudWatch turns those into metrics, so the app needs no permission for this.

8. Deploy from GitHub, if you want that. The `deploy` job in `.github/workflows/ci.yml` is off until the repository variable `AWS_DEPLOY_ENABLED` is `true`. It also needs the variables `AWS_REGION`, `ECS_CLUSTER` and `ECS_SERVICE`, and the secret `AWS_DEPLOY_ROLE_ARN`. No AWS access keys are stored in GitHub.

9. Stop everything when you are not using it. A database or a load balancer that runs all month costs more than $5 by itself. The commands are `aws/idle.sh stop` and `aws/idle.sh start`, with `ECS_CLUSTER=logproof ECS_SERVICE=logproof-api RDS_INSTANCE=logproof-db`. AWS starts a stopped database again by itself after 7 days, so run `aws/idle.sh stop` every week, or delete the database when you are done, as I did.
