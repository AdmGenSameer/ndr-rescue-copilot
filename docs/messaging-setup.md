# Connecting WhatsApp and Telegram

Both channels are built in and stay off until their settings are filled in. The web chat keeps working either way.

Everything below assumes the app is live at `https://<your-domain>`. Set the variables in Dokploy for the whole stack, because both `api` and `worker` need them, then redeploy. `DATA_ENCRYPTION_KEY` must already be set.

## Telegram

1. In Telegram, open **@BotFather**, send `/newbot` and choose a name and a username.
2. Set these and redeploy:
   - `PUBLIC_BASE_URL=https://<your-domain>`
   - `TELEGRAM_BOT_TOKEN=` the token BotFather gave you
   - `TELEGRAM_BOT_USERNAME=` the bot's username
3. The worker registers the webhook by itself. Look for `worker_telegram_webhook_registered` in its log.
4. Open any demo chat at `/chat` and choose **Continue on Telegram**, then press **Start**. The open question arrives in Telegram and the chat goes on there.

A Telegram bot can't write to someone first. Customers always join through that link.

## WhatsApp

1. In [Meta for Developers](https://developers.facebook.com/), create a business app and add **WhatsApp**. Meta gives you a test number that can message a few numbers you verify.
2. Set these and redeploy:

| Variable | Where it comes from |
|---|---|
| `WHATSAPP_PHONE_NUMBER_ID` | WhatsApp > API Setup. This is the id, not the phone number. |
| `WHATSAPP_DISPLAY_NUMBER` | The phone number itself with country code, used for the "Continue on WhatsApp" link. |
| `WHATSAPP_ACCESS_TOKEN` | A permanent token of a system user. The one on the API Setup page expires quickly. |
| `WHATSAPP_APP_SECRET` | App settings > Basic. |
| `WHATSAPP_VERIFY_TOKEN` | Any long random text you make up. |

3. In WhatsApp > Configuration, set the callback URL to `https://<your-domain>/api/webhooks/whatsapp`, enter the same verify token and subscribe to the **messages** field.
4. Open a demo chat, choose **Continue on WhatsApp** and send the prepared `START ...` message. This needs no template, because the customer writes first.

### Writing to customers first

WhatsApp allows free text only within 24 hours of the customer's last message. The first message, and a reminder to someone who never replied, must be templates that Meta has approved.

1. Print the 28 templates (7 messages in 4 languages) and submit them under exactly these names:

   ```bash
   uv run --directory backend --python 3.12 python -m app.messaging.templates
   ```

   WhatsApp has no language code for Hinglish, so those are filed under `en` with names ending in `_hinglish`. The template texts leave out the COD amount.
2. Choose who may be messaged with `WHATSAPP_RECIPIENTS`:
   - empty: nobody
   - `9812345678,9898989898`: only these numbers. Use this for testing.
   - `*`: every customer of a new failed delivery

**Never use `*` with a sandbox TMS key.** Its phone numbers aren't your customers' and may belong to strangers. Demo and eval chats are never messaged first, whatever this is set to.

## How it behaves

- **STOP** works as in the web chat: one confirmation, then nothing more.
- **Failed messages** are shown under the message in the Ops Console and put the chat on "Needs attention". If the first message fails, no reminder or call follows.
- **No repeat after a lost answer.** If WhatsApp or Telegram doesn't answer, the message may have arrived, so it is marked "Delivery not confirmed" and not sent again. Busy or unreachable services are retried up to 5 times.
- **Desk replies** more than 24 hours after the customer's last WhatsApp message are refused, and the console says so.
- **Several orders on one phone:** a message goes to the order it replies to (swipe to reply), otherwise to the order we wrote about last.
- **Photos, voice notes and locations** aren't read. The customer is asked to type.
- **Voice calls** still ring only on the web chat page. Nobody is sent a message about a waiting call.

## If something doesn't arrive

| What you see | Likely cause |
|---|---|
| Meta can't verify the callback URL | The verify token differs, or a WhatsApp variable is still empty (the address then returns `404`). |
| Error `132001` | The template name or language isn't approved yet. |
| Error `190` | The access token expired. |
| `401` on `/api/webhooks/whatsapp` | `WHATSAPP_APP_SECRET` is from another app. |
| `worker_telegram_webhook_failed` | Wrong bot token, or `PUBLIC_BASE_URL` isn't reachable over HTTPS. |
