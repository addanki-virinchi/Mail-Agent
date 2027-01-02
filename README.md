# Mail-Agent

The home screen suggests a conversation and offers a draft. Type “OK” after reviewing the message or use the send button. Editing creates a new preview. An approval expires after 20 minutes. Recent activity shows the worker result. In test mode, **Send test** goes only to the configured test address.

Use **Profile** to save verified facts and an approved PDF up to 3 MB in the private tracker. Anyone with access to the spreadsheet can read them. When a summary indicates a résumé request, review the attachment label before approving. Changing the PDF invalidates the previous attachment approval.

## Phone workflow and test mode

GitHub Actions checks Gmail at minutes 07 and 37. Scheduled runs can start late. The worker reads Sent and All Mail from 1 December 2026 by default and includes future mail. It processes up to ten incoming messages per pass. Scheduled monitoring emails the notification inbox when new drafts are ready. Gemini uses the original email when available. Paid fallback is disabled by default and requires both `ALLOW_PAID_FALLBACK=true` and an OpenAI API key.

1. Start with `MAIL_SEND_MODE=test` in GitHub and Render. Set `MAIL_AGENT_MONITOR_REPLIES=true` for monitoring and drafting without automatic email. Set `MAIL_AGENT_SCHEDULE_ENABLED=true` when ready to test the complete worker with previews delivered to `NOTIFICATION_EMAIL`.
2. Open **Follow up** for due conversations. **Replies** includes incoming messages. **Drafts** shows replies awaiting approval. **Sent** lists conversations with recorded sends, and **Paused** shows stopped contacts. **Chat with Agent** accepts requests such as “Show positive responses” and “Follow up with everyone I emailed last week”. Select a conversation first for individual instructions or rewrites.
3. Review an individual draft, approve it, then check the test inbox and approval activity. The dashboard needs `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` for on-demand access to the original sent text. Configure the same tracker and sender for both services.
4. Only after personal verification, enable `MAIL_SEND_MODE=live` on both services and `MAIL_AUTO_FOLLOWUPS=true` on GitHub for automatic delivery. The full scheduled worker must also be enabled. This includes eligible historical mail. Automatic delivery requires a single original To address, a readable message with an outstanding request and no blocking reply or pause. A live reply always requires a separate approval for that draft. Test approvals retain their test destination.

## Model connection checks

Run these commands in PowerShell from the Mail-Agent folder. The local tests use mocked API calls and do not need keys.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe -m unittest -v
```

Paste the API keys into the local `.env` file beside this README. If you are working from a fresh clone, copy `.env.example` to `.env` first. Git ignores `.env`. The model check also accepts values from your shell environment, which take precedence.

```powershell
& .\.venv\Scripts\python.exe model_check.py
```

You should see the Gemini model name in the log and a short reply to a sample prompt. The model setting is optional and defaults to [Gemini 3.1 Flash-Lite](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite), which Google lists on its free tier.

For the live fallback check, first set a monthly spend limit for the OpenAI API project and enable hard enforcement if you want the limit to stop requests. Use a key from that project. [OpenAI project spend limits](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)

```powershell
& .\.venv\Scripts\python.exe model_check.py --force-fallback
```

This simulates a Gemini rate limit, makes one paid OpenAI request and prints the reply. The log should show `gpt-6.2-sol`. The regular model function uses OpenAI at medium reasoning effort only after a Gemini rate limit, timeout or server error.

## Test the mail worker locally

From the project folder, install the updated requirements and run the offline tests.

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe -m unittest -v
```

For a live read-only check, fill in `GMAIL_APP_PASSWORD` in `.env`. Override the start date with `MAIL_START_DATE` in `YYYY-MM-DD` format. Set `MAIL_TIMEZONE` for a timezone other than UTC.

```powershell
& .\.venv\Scripts\python.exe mail_worker.py --dry-run
```

The dry run prints message counts from Gmail Sent and All Mail. It uses read-only access and skips Google Sheets, model calls, and SMTP.

## GitHub Actions

Put the Mail-Agent files at the root of a private GitHub repository. The mail workflow is `.github/workflows/mail-agent.yml`. Push it to the default branch to enable manual and scheduled runs. `.github/workflows/render-ci-cd.yml` runs the offline tests on pushes and pull requests. [Run a workflow manually](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)

Open **Settings → Secrets and variables → Actions** in that repository. Add the entries needed for the checks you want to run. GitHub reads them directly from the repository settings. Keep the filled-in `.env` on your computer. [Configure GitHub Actions secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)

| Where | Name | Value |
| --- | --- | --- |
| Secrets | `GEMINI_API_KEY` | Gemini API key |
| Secrets | `OPENAI_API_KEY` | OpenAI API key |
| Secrets | `GMAIL_APP_PASSWORD` | App password for the sending Gmail account |
| Variables | `GEMINI_MODEL` | Optional model override |
| Secrets | `GMAIL_ADDRESS` | Sending Gmail address, as shown in `.env.example` |
| Secrets | `NOTIFICATION_EMAIL` | Test recipient, as shown in `.env.example` |
| Secrets | `GOOGLE_SERVICE_ACCOUNT_JSON` | Full JSON key for the service account |
| Secrets | `TRACKER_SHEET_ID` | Spreadsheet ID from its URL |
| Variables | `MAIL_START_DATE` | Optional earlier date for importing historical mail |
| Variables | `MAIL_TIMEZONE` | Optional IANA timezone for the monthly report, follow-up times, and daily email limit. Default is UTC |
| Variables | `MAIL_TRACKER_TAB` | Optional tab name. Default is `Mail Agent`. Keep the same value on Render and GitHub. Set it explicitly if your tracker uses `Mail Agent Test` or another name. |
| Variables | `MAIL_AGENT_WEB_URL` | HTTPS URL of the Render dashboard, included in notifications |
| Variables | `MAIL_AGENT_SCHEDULE_ENABLED` | Set to `true` to enable the full scheduled worker. Otherwise scheduled runs refresh the backlog. |
| Variables | `MAIL_AGENT_RECOVER_TEST_APPROVALS` | Set to `true` to process queued status changes and test-mode sends on scheduled backlog runs. Live approvals stay queued for an explicit approvals run. |
| Variables | `MAIL_AGENT_MONITOR_REPLIES` | With full worker disabled, set to `true` for scheduled mailbox scans and AI reply drafts. The manual `monitor` option also runs this mode. It sends no email. |
| Secrets | `RENDER_DEPLOY_HOOK_URL` | Render dashboard deploy hook, used after CI passes |

Enable 2-Step Verification on the sending account and create an app password for the SMTP test. [Google app password setup](https://support.google.com/mail/answer/185833)

Open **Actions → Mail-Agent → Run workflow** and choose `smtp-test` to send one test message to `NOTIFICATION_EMAIL`. This also requires the tracker because it shares the worker's email limit. The `gemini` and `openai-fallback` options run the model checks. The latter makes a paid request.

For the worker, enable the Google Sheets API for the service account project and share the spreadsheet with the service account email as an Editor. The app and worker use the same test tracker, Events, Drafts, Approvals, and Backlog tabs. Give edit access only to trusted owners and the service account. Keep the same tracker tab across runs so Mail-Agent retains send and quota history. [Google Sheets service account setup](https://docs.gspread.org/en/latest/oauth2.html#for-bots-using-service-account)

Choose `sample` from the manual workflow menu to check up to three recent sent messages. This sends one preview report to the notification address without importing applications or sending to the original recipients. Choose `worker` for a full test-mode scan when the tracker is private and the sample looks right. With `MAIL_AGENT_SCHEDULE_ENABLED=true`, GitHub schedules worker runs at minutes 07 and 37 of each hour. Scheduled runs can be delayed. [Scheduled workflow behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

The first follow-up is due after two working days and the second five working days after the first. Working days are Monday through Friday. On weekdays with due items the full worker sends a digest after 08:00 local time. Automatic follow-ups start after 10:00 and at least one hour after the digest. Set **Status** to `hold`, `called`, or `not a job` to stop them.

If a job fails during a send, the Events tab may show `reserved`. Check delivery before clearing it because subsequent runs skip that send.

### Backlog and daily limit

The first full worker run each month reports unique contacts awaiting a first follow-up across the configured date range. The dashboard lists each conversation separately.

Mail-Agent looks for manually sent follow-ups by Gmail thread, reply headers, or a recognizable follow-up subject at the same address. A new standalone message with an unrelated subject may go unmatched. The report leaves out closed applications and already-followed addresses, and lists replies awaiting review separately. Test previews leave the original recipient's first-follow-up status unchanged. [Gmail thread IDs](https://developers.google.com/workspace/gmail/imap/imap-extensions#access_to_the_gmail_thread_id_x-gm-thrid)

The hard limit is **400 Mail-Agent emails per calendar day**, including reports, notices, replies, follow-up previews, and the SMTP test. An uncertain SMTP attempt reserves a slot. The worker stops sending when the limit is reached and leaves eligible work for a later day. The limit uses `MAIL_TIMEZONE` and applies to Mail-Agent's own sends. Gmail also has its own account-wide limits. [Gmail sending limits](https://support.google.com/mail/answer/22839)

## Dashboard

Set `MAIL_START_DATE=2026-12-01` to keep December mail visible across month boundaries. **Follow up** lists individual threads due for a first follow-up. **Replies** includes pending messages and draft responses. Choose an email to review a draft or pause follow-ups. **All mail** searches all tracked subjects and addresses. Contact totals count distinct addresses across threads.

Sign in with your dashboard password. Select an application, type an instruction, and click **Preview action**. For example, “called Acme” selects a matching application and proposes marking it called. On a selected application, “don’t follow up” proposes a hold. Open a reply draft to edit it yourself or ask “make it shorter.” Use **Approve** on the review screen to queue the exact action. **Approval activity** shows what the worker did.

The Flask app writes approvals to Sheets and requests an approvals-only run through the GitHub Actions API. That run processes queued dashboard commands and checks for newer replies before sending. It skips application import, backlog reports, and scheduled follow-ups. Test sends use the single `NOTIFICATION_EMAIL` from GitHub Actions.

For a test that uses no real application, run `prepare-approval-test` from the **Mail-Agent** workflow. It creates a synthetic draft in the tracker without sending anything. In the dashboard, open **Mail-Agent reply approval test**, review the draft, then approve it. GitHub Actions sends the approved text to your notification inbox.

### Follow-ups from an instruction

Select a waiting conversation and describe the follow-up. With no conversation selected, "follow up with everyone due" prepares up to ten separate drafts based on individual original messages, including messages with identical subjects. Edit the drafts, tick the conversations to include, and approve. Live delivery uses the original threads.

Test previews have their own event keys. Real follow-up counts use observed Sent mail and confirmed live sends. If an older tracker row was closed by test previews, check Gmail Sent before returning it to `waiting`. Resolve any older `reserved` event against Gmail Sent before retrying.

Approvals are sent by the GitHub Actions worker. Set `GITHUB_ACTIONS_TOKEN` so the dashboard can start it, or run the workflow with `approvals`.

### Run Flask locally

After updating the virtual environment from `requirements.txt`, start the app and open `http://localhost:5000`.

```powershell
& .\.venv\Scripts\python.exe -m flask --app 'web_app:create_app' run
```

To sign in, set `DASHBOARD_PASSWORD` to a private passphrase of at least 12 characters in `.env`. Set `TRACKER_SHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON` to load your tracker. Enter the service account JSON on one line wrapped in single quotes when storing it in `.env`.

The local dashboard uses the sheet configured in `.env`. For experiments, choose a separate `MAIL_TRACKER_TAB` until you're ready to connect it to your hosted worker.

### Deploy the dashboard to Render

1. In Render, create a **Blueprint** for your GitHub repository using the root `render.yaml`. The free web service uses Gunicorn and checks `/healthz`. [Render Blueprint reference](https://render.com/docs/blueprint-spec)
2. Set `DASHBOARD_PASSWORD` in Render to your private passphrase. Use the same `TRACKER_SHEET_ID`, `MAIL_TRACKER_TAB`, and `NOTIFICATION_EMAIL` as the mail workflow. Enter the service account JSON as raw JSON in Render. For model rewrites, set the Gemini key and optionally the paid OpenAI fallback key. If you use a custom domain, set `WEB_BASE_URL` in Render to that HTTPS origin.
3. Set `MAIL_AGENT_GITHUB_REPO` to `owner/repo`, `MAIL_AGENT_GITHUB_REF` to the default branch, and `GITHUB_ACTIONS_TOKEN` to a fine-grained token scoped to that repository with **Actions: Read and write**. Render uses the token to request worker runs after approval. [GitHub workflow dispatch permissions](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)
4. Copy the Render service's deploy hook into the `RENDER_DEPLOY_HOOK_URL` GitHub repository secret. After the Python 3.10 and 3.12 tests pass, a default-branch push or manual **Render CI/CD** run requests deployment of that tested commit. If the hook is missing, the Actions summary reports that deployment was skipped. When Render finishes, check the deployed commit on the signed-in application dashboard. [Render deploy hooks](https://render.com/docs/deploy-hooks)
5. Set GitHub's `MAIL_AGENT_WEB_URL` variable to the Render URL. Future notifications will include the dashboard link.
