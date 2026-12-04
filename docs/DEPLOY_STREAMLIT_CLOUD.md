# Host the demo console on Streamlit Community Cloud (free)

The console runs on Streamlit's servers and talks to your AWS account with a
dedicated, low-privilege IAM user. Interviewers only need the link and the
demo password: no AWS account, no install.

## 1. Create a low-privilege IAM user (AWS console, one time)

1. IAM -> Users -> **Create user**, name it `rag-demo-console`. No console access.
2. **Attach policies directly** -> **Create policy** -> JSON tab -> paste
   [`demo-console-iam-policy.json`](demo-console-iam-policy.json) -> name it
   `RagDemoConsole` -> attach it to the user.
3. Open the user -> **Security credentials** -> **Create access key** ->
   "Application running outside AWS". Copy both values; you need them in step 3.

What this user can do: list and read `raw-docs/`, `workflow-audits/` and the
vector index, upload new files into `raw-docs/` only, and read the three
Lambda log groups. It cannot delete anything, call Bedrock, or touch other
buckets. Queries go through your public API Gateway URL, which is the same
path the PowerShell demo uses.

## 2. Push the code to GitHub

The app lives in `webapp/app.py`. Streamlit Cloud installs
`webapp/requirements.txt` (the file next to the entrypoint wins over the root
one) and reads `.streamlit/config.toml` from the repository root.

## 3. Deploy

1. Go to <https://share.streamlit.io>, sign in with GitHub.
2. **Create app** -> "Deploy a public app from GitHub".
3. Repository `kamaleshpramanik/autonomous-agentic-rag`, branch `main`,
   main file path `webapp/app.py`. Pick a custom subdomain, e.g.
   `kamalesh-agentic-rag`.
4. **Advanced settings**: Python **3.13**; paste your secrets, using
   [`.streamlit/secrets.toml.example`](../.streamlit/secrets.toml.example)
   as the template.
5. **Deploy**. The first build takes a few minutes.

Change secrets later in the app's **Settings -> Secrets**; the app restarts
with the new values.

## 4. Before an interview

* Open the link yourself 10 minutes earlier. Apps with no visitors for 12
  hours go to sleep; the page then shows "Yes, get this app back up!" and
  wakes in under a minute. You don't need to keep anything running.
* What to send the interviewer: the link and the `DEMO_PASSWORD`. Nothing else.
* After the interview season, change `DEMO_PASSWORD` in Secrets, or delete the
  IAM access key.

## Cost and safety notes

* Streamlit Community Cloud is free. AWS costs are the same as today: Bedrock
  tokens per query plus tiny S3/Lambda charges.
* `MAX_QUERIES_PER_SESSION` caps queries per browser session (a refresh starts
  a new session, so it is a speed bump, not a hard limit). Set an AWS Budget
  alert if you share the link widely.
* Set `ALLOW_UPLOADS = false` for a read-only knowledge base.
* The API Gateway URL itself is unauthenticated, as it is today; anyone with
  it can call the agent directly.
