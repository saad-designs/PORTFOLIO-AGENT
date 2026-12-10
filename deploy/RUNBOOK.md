# Portfolio Manager (pm) - server runbook

This is written for the owner, step by step. Run every command on the Oracle server (connect with SSH, as the `ubuntu` user) unless a step says otherwise. Copy one code block at a time.

How it works, in one paragraph: a small program on the server (the "updater") looks at GitHub every 2 minutes. When the newest commit on the `main` branch has passed its automatic tests (the GitHub check named `pm-tests`), it builds the app, starts it, and checks that it answers. If the check fails, it puts the previous version back by itself. A commit whose tests failed is never deployed.

The app is served at `https://portfolio.<your-tailnet>.ts.net` through **Tailscale Funnel** (free). Tailscale runs on the server, gives the app a permanent public HTTPS address with a valid certificate it renews by itself, and forwards visitors to the app. No domain, no DuckDNS and no open firewall ports are needed: Tailscale only makes outgoing connections.

## Part 1 - One-time setup

### 1.1 Let your user run Docker

Check that this prints a list (even an empty one) and no "permission denied":

```
docker ps
```

If you see "permission denied", run this, then log out of SSH and log in again:

```
sudo usermod -aG docker ubuntu
```

### 1.2 Get the code

```
git clone https://github.com/saad-designs/PORTFOLIO-AGENT.git ~/pm-deploy
```

The updater only deploys what is on the `main` branch. Make sure the pm work has been merged into `main` on GitHub before you continue.

### 1.3 Set up Tailscale Funnel (your public HTTPS address)

1. On your computer or phone, open https://login.tailscale.com and sign up with Google, GitHub or Microsoft (the free "Personal" plan; no card needed).
2. On the server, install Tailscale with its official installer:

```
curl -fsSL https://tailscale.com/install.sh | sh
```

3. Connect the server to your Tailscale account. It prints a link: open it on your computer or phone, sign in and approve the device.

```
sudo tailscale up --hostname=portfolio
```

4. Publish the app on the internet. The first time, it prints a link asking you to turn on HTTPS and Funnel for your account: open it, click to enable, then run the same command again.

```
sudo tailscale funnel --bg 8080
```

5. It prints your address, `https://portfolio.<your-tailnet>.ts.net`. Write it down; that is your app's address from now on. You can always see it again with:

```
tailscale funnel status
```

Until the app is deployed (step 1.10) the address answers with an error; that is expected. The `--bg` setting is remembered, so Funnel comes back by itself after a server reboot.

### 1.4 Build the app once by hand

You need the app image to create some of the secrets below.

```
cd ~/pm-deploy
```

```
docker build --build-arg PM_GIT_SHA=manual -t pm-api:manual -f pm/Dockerfile pm
```

### 1.5 Make the secrets

Your login password hash. It asks for the password twice and prints one long line starting with `$2b$`. Copy that whole line.

```
docker run --rm -it pm-api:manual python -m pm.auth hash
```

A random key that signs login cookies. Copy the output.

```
openssl rand -hex 32
```

The keys for phone notifications. It prints two lines, `VAPID_PUBLIC_KEY=...` and `VAPID_PRIVATE_KEY=...`. Copy both lines.

```
docker run --rm pm-api:manual python -c 'from py_vapid import Vapid; from cryptography.hazmat.primitives import serialization as s; import base64; v=Vapid(); v.generate_keys(); b=lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode(); print("VAPID_PUBLIC_KEY="+b(v.public_key.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint))); print("VAPID_PRIVATE_KEY="+b(v.private_key.private_numbers().private_value.to_bytes(32,"big")))'
```

A secret shared between the new app and the old WhatsApp app (the "ingest token"). Copy the output; you will use the same value in two places.

```
openssl rand -hex 24
```

### 1.6 Write `pm.env`

Open the file in an editor:

```
nano ~/pm-deploy/pm.env
```

Paste the following, then replace every part in `<angle brackets>` (including the brackets) with your own value. Leave the single quotes around the password hash exactly as shown; they are required because the hash contains `$` characters.

```
PM_PASSWORD_HASH='<the line starting with $2b$ from step 1.5>'
PM_SESSION_SECRET=<the openssl rand -hex 32 output>
VAPID_PUBLIC_KEY=<the public key>
VAPID_PRIVATE_KEY=<the private key>
VAPID_SUBJECT=mailto:<your email address>
INGEST_TOKEN=<the openssl rand -hex 24 output>
ALERT_WHATSAPP_TO=<92XXXXXXXXXX@c.us>
```

Notes: `ALERT_WHATSAPP_TO` is your own WhatsApp number in international format without `+` or spaces, followed by `@c.us` (example: `923001234567@c.us`). Save with Ctrl+O, Enter, then leave with Ctrl+X.

Then make the file readable only by you:

```
chmod 600 ~/pm-deploy/pm.env
```

### 1.7 Tell the old WhatsApp app the same values

The old app does not send any price or ledger data to the new one. The two apps share only two things: the database (the new app keeps its own tables in a separate `pm` section and only reads the old tables once, for the opening-balance draft) and the old app's WhatsApp bridge, which the new app uses to send your WhatsApp alerts. The bridge checks the `INGEST_TOKEN` on every alert and needs your WhatsApp id, so it needs the same two values. Open its settings file:

```
nano ~/PORTFOLIO-AGENT/.env
```

Add these two lines at the bottom (use the SAME ingest token as in `pm.env`; if a line for either name already exists, change it instead of adding another). Then save and exit as before.

```
INGEST_TOKEN=<the same value you put in pm.env>
ALERT_WHATSAPP_TO=<92XXXXXXXXXX@c.us>
```

Restart the old app so it reads them:

```
cd ~/PORTFOLIO-AGENT && docker compose up -d --force-recreate
```

### 1.8 Firewall: nothing to open

With Tailscale Funnel there are no ports to open in Oracle Cloud or on the server: Tailscale makes only outgoing connections, and the app listens on `127.0.0.1:8080`, which the internet cannot reach directly.

### 1.9 Install the automatic updater

```
sudo cp ~/pm-deploy/deploy/pm-updater.service ~/pm-deploy/deploy/pm-updater.timer /etc/systemd/system/
```

```
sudo systemctl daemon-reload
```

```
sudo systemctl enable --now pm-updater.timer
```

### 1.10 First deploy

You do not need to do anything: within about 2 minutes the updater will pick up the latest `main` commit once its tests have passed. To start it right now:

```
sudo systemctl start pm-updater.service
```

Read what happened (one line per event, newest at the bottom):

```
tail -n 20 ~/pm-deploy/deploy.log
```

You want to see a line ending in `deployed <long commit id>`. Lines you may see before that:

- `waiting for CI on ...` - the tests are still running on GitHub (or have not started). Nothing to do; it checks again by itself.
- `CI failed for ..., not deploying` - the tests failed, so that commit is skipped. Fix it on GitHub; the next commit that passes will deploy.
- `docker build failed ...` - open `~/pm-deploy/build.log` to see why. The running app is untouched. After you push a fix it tries again by itself.
- `deploy failed for ..., rolled back to ...` - the new version did not become healthy, so the old one was restored.

Check that everything is running (this works at any time, even before the first deploy):

```
docker compose -p pm ps
```

## Part 2 - First use

1. On your phone, open your address from step 1.3 (`https://portfolio.<your-tailnet>.ts.net`) and log in with the password from step 1.5. You do not need the Tailscale app on your phone: Funnel makes the address work from any browser, anywhere.
2. Add it to your Home Screen. iPhone: open it in Safari, tap Share, then "Add to Home Screen", then open the app from the new icon (phone notifications on iPhone only work from the Home Screen icon). Android: Chrome menu, "Install app" or "Add to Home screen".
3. In the app go to the settings/notifications section and turn on notifications; allow them when the phone asks.
4. Press "Send test alert". The test alert is critical, so you should get a notification on the phone AND a WhatsApp message to yourself (WhatsApp is always tried for critical alerts, at any hour). If either does not arrive, see "Checking status" below and read the pm-api log.
5. Enter your opening balance and run a reconcile in the app (Ledger section) to match it with your broker statement.

### Acceptance checklist (plan Task 16)

Tick each line when it is done:

- [ ] The updater's `deploy.log` shows `deployed <commit id>` for the newest `main` commit.
- [ ] The app opens on your phone over HTTPS, you are logged in, and it is on your Home Screen.
- [ ] Send test alert: the phone notification and the WhatsApp message both arrive.
- [ ] Opening balance entered from the draft and corrected against KTrade; Reconcile says everything matches.
- [ ] Systems → backup → Run now; it must succeed.
- [ ] During a trading session every holding shows `live` and matches the PSX website; Systems shows `prices`, `eod_close` and `backup` runs with results.
- [ ] One full trading day passes with no manual fix.

## Part 3 - Everyday operations

### Checking status

These work at any time, also before the first deploy and without knowing the current version:

```
docker compose -p pm ps
```

App log (last 100 lines):

```
docker compose -p pm logs --tail 100 pm-api
```

Caddy (the internal web server in front of the app) log:

```
docker compose -p pm logs --tail 100 caddy
```

Public address and Funnel status (should list your `https://portfolio.<your-tailnet>.ts.net` address proxying to `http://127.0.0.1:8080`):

```
tailscale funnel status
```

Deploy history:

```
tail -n 30 ~/pm-deploy/deploy.log
```

### Manual rollback

First find the older version you want. This lists the stored versions, newest first (the long TAG is a commit id). Pick the one that used to work and copy its TAG:

```
docker images pm-api
```

Stop the updater so it does not interfere while you work:

```
sudo systemctl stop pm-updater.timer
```

Tell the updater never to deploy the bad version again. Replace `BADTAG` with the TAG of the newest (bad) version from the list:

```
echo BADTAG >> ~/pm-deploy/.failed_shas
```

Go back to the old version of the files and start the old version. Replace `OLDTAG` with the TAG you picked, in both commands:

```
cd ~/pm-deploy && git checkout --force --detach OLDTAG
```

```
cd ~/pm-deploy && PM_TAG=OLDTAG docker compose --env-file ~/pm-deploy/pm.env -p pm -f deploy/compose.pm.yml up -d
```

Record it as the current version:

```
echo OLDTAG > ~/pm-deploy/.deployed_sha
```

Start the updater again:

```
sudo systemctl start pm-updater.timer
```

Because the bad version is on the "never again" list, the updater leaves things as they are and only moves forward when a newer commit on `main` passes its tests.
### Retrying a commit that was skipped

A commit that failed CI or failed to build or start is remembered and not tried again. If you are sure it should be retried (for example a temporary network error during build), clear the list:

```
: > ~/pm-deploy/.failed_shas
```

### Moving the old app off the public port later

After you are happy with the new app, you can stop exposing the old app's port 8000 by removing its `ports:` mapping in `~/PORTFOLIO-AGENT/docker-compose.yml` and recreating it. The new app still reaches the old WhatsApp bridge over the internal Docker network, so nothing else changes.

## Known behaviours

- Logins last 30 days. The only way to sign every device out at once is to change `PM_SESSION_SECRET` in `pm.env` and redeploy (or restart the app).
- Quiet hours are 22:00 to 08:00 Pakistan time: normal alerts are held back during that time; only critical alerts come through.
- If the database is down, prices and your price alerts keep working from memory (the last holdings, watchlist and alert rules the app loaded), and alerts are still sent even though they cannot be recorded in the alerts list. The Portfolio screen shows "Database unreachable — showing last known holdings from HH:MM", and ledger changes are not possible until it is back. After 10 minutes without the database you get one critical "Database unreachable" alert, and a "Database reachable again" alert when it recovers.
- Illiquid holdings (shares that trade rarely) may show `stale` during the session: PSX only updates a share's time when it trades, so a share nobody is trading looks old even though its price is the latest one. That is expected; check the time on its status chip.
- App logs are kept by Docker and rotated automatically (at most 5 files of 10 MB per service), so they never fill the disk.
- Changing `pm.env` takes effect when the app is next restarted or redeployed: `cd ~/pm-deploy && PM_TAG=$(cat .deployed_sha) docker compose --env-file pm.env -p pm -f deploy/compose.pm.yml up -d --force-recreate`.
- If the database is briefly down while a new version is being checked, the check can fail and that commit is put on the "never again" list (`.failed_shas`), and the old version is restored. Once the database is back, clear the list so the updater tries the commit again:

  ```
  : > ~/pm-deploy/.failed_shas
  ```

- If a change to the Caddy settings (`deploy/caddy/Caddyfile`) is invalid, the updater logs `Caddyfile invalid, keeping current Caddy` and the running Caddy keeps its old settings; the app update itself still goes ahead. Fix the file in a new commit.
- If the app's address stops working but `docker compose -p pm ps` shows everything up, check Tailscale: `tailscale status` should say the server is connected and `tailscale funnel status` should list the address. If Funnel was turned off, run `sudo tailscale funnel --bg 8080` again.
- If a new version of `pm-updater.service` or `pm-updater.timer` arrives with an update, the server does not pick it up by itself. Copy them again and reload systemd:

  ```
  sudo cp ~/pm-deploy/deploy/pm-updater.service ~/pm-deploy/deploy/pm-updater.timer /etc/systemd/system/
  ```

  ```
  sudo systemctl daemon-reload
  ```

## Recommended: a free outside uptime monitor

If the whole server is down, the app cannot tell you. A free external monitor can: create a free account at https://uptimerobot.com (or a similar free service), add an "HTTP(s)" monitor for `https://portfolio.<your-tailnet>.ts.net/api/health` checking every 5 minutes, and turn on email (or its phone app) alerts. That page answers without logging in and only says whether the app is up.