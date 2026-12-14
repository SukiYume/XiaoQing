# Pendo Scriptable widget

[中文](../pendo-scriptable-widget.md) | English

See your upcoming Pendo events, tasks, finances, and notes on your iPhone home screen, without opening the website first. You need Scriptable, a Pendo Web address your phone can reach, and a personal read-only token (Widget Token) from a private chat.

> [!TIP]
> If this is your first time, go straight to [iPhone setup](#iphone-setup) and follow the steps from start to finish. If you also want your events in the Calendar app, see [Subscribe to Pendo Calendar](#subscribe-to-pendo-calendar). The next two sections explain the interfaces, token permissions, and how to manage your token.

---

## Interfaces and permissions

The script uses these interfaces for you. You only need these details if you are building a client or checking a request:

| Item | Value |
|---|---|
| Summary interface | `GET /api/widget/summary` |
| Calendar reconciliation interface | `GET /api/widget/calendar?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` |
| Section parameter | `section=tasks\|ledger\|notes\|all\|auto` |
| Optional summary parameter | `now=<datetime>`, used instead of the current time to work out today, tomorrow, and the automatic panel |
| Authentication | `Authorization: Bearer <widget_token>` |
| Permission scope | `GET /api/widget/*` |
| Lifetime | 365 days (fixed, not configurable) |

The summary interface always returns events. `section` controls which panels it also returns:

- `tasks`, `ledger`, or `notes`: one panel for tasks, finances, or notes.
- `all`: all three panels.
- `auto`: one panel, which changes every hour in the order `tasks → ledger → notes`. The hour is read in the timezone of your Pendo account.

A Widget Token is a read-only Bearer token that works only with the widget interfaces in the table. Browser logins use cookie sessions. Their permissions are managed separately.

---

## Issue and revoke tokens

### Create a token

If you do not have a token, or yours has stopped working, send this in a private chat:

```text
/pendo web widget-token
```

XiaoQing sends your token in a private message. It is valid for 365 days, and you cannot change this. The token is stored under the account you sent the command from, and each request is resolved to that account's current primary account. Each token has its own ID, `jti`. In `pendo.db`, the server stores the `jti`, user, time created, absolute expiry time, and time revoked. It does not store the token itself. Creating a new token does not revoke your old ones.

> [!NOTE]
> Follow the next section to add the token to `TOKEN` at the top of the script. The script uses Keychain, where your iPhone stores credentials, only to save calendar sync dates. It does not save the token there.

### Revoke your tokens

To revoke all unexpired Widget Tokens issued from the current account, send this in a private chat:

```text
/pendo web widget-revoke
```

After that, replace the token on every device that uses one of the revoked ones. Tokens issued from another linked account must be revoked from that account. Browser sessions are stored separately and are not revoked.

---

## Scriptable script

Open [pendo_widget.js](../../plugins/pendo/web/scriptable/pendo_widget.js) and copy the whole script into Scriptable. Then find these two lines at the top, and add your Pendo Web address and Widget Token:

```javascript
const BASE_URL = normalizeBaseUrl('https://example.com/pendo');
const TOKEN = 'PASTE_WIDGET_TOKEN_HERE';
```

For `BASE_URL`, use the main Pendo Web address your phone can reach, such as `https://example.com/pendo` if it is under a path on your reverse proxy. Do not include a page address such as `#/dashboard`.

By default, Pendo Web is available only on the server at `127.0.0.1:12001`. On your phone, `127.0.0.1` refers to the phone itself, so you cannot use it. To connect over your local network or the public internet, use a TLS reverse proxy. See [Web service](06-configuration.md#web-service) for its requirements.

For `TOKEN`, use the full token from `/pendo web widget-token`, without any other text from the message. If you see HTTP 401, or a message that your Widget Token has expired or been revoked, create a new one in a private chat. Then replace `TOKEN` at the top of the script.

These constants at the top of the script can be changed:

| Constant | Default | Purpose |
|---|---|---|
| `BASE_URL` | `https://example.com/pendo` | The main address of Pendo Web. This is a placeholder and must be replaced with your own |
| `TOKEN` | `PASTE_WIDGET_TOKEN_HERE` | Your Widget Token. This is a placeholder and must be replaced with your own |
| `DEFAULT_MEDIUM_SECTION` | `auto` | The panel a medium widget uses when its parameter is empty or not valid: `auto`, `tasks`, `ledger`, or `notes` |
| `SHOW_DECORATIONS` | `true` | Whether to show the background decorations. See [Summary layout](#summary-layout) |
| `SYNC_CALENDAR_ENABLED` | `false` | Whether to turn on [calendar writes](#calendar-writes-optional) |
| `SYNC_CALENDAR_NAME` | `Pendo` | The name of the calendar that calendar writes use |
| `RUN_CLEAN_CALENDAR` | `false` | Whether running the script directly in Scriptable opens the [cleanup tool](#remove-copies-left-by-calendar-writes) |

---

## Summary layout

Choose a size based on the space on your home screen and what you want to see. All three home screen sizes show events:

| Size | Request parameters | What it shows |
|---|---|---|
| `small` | Always requests `section=auto` | Event summary and list |
| `medium` | Uses the widget parameter `tasks`, `ledger`, `notes`, or `auto` | Events on the left and one panel on the right |
| `large` | Always requests `section=all` | Four areas for events, tasks, finances, and notes |

The event list looks from today through 30 days from now and returns up to 5 events. The tasks, finances, and notes panels each return up to 5 items too. All three sizes use the same text size hierarchy for headings, times, content, and statuses.

Widget parameters affect only `medium`. If the parameter is empty or not valid, it uses `DEFAULT_MEDIUM_SECTION` (`auto` by default). `small` and `large` always use the parameters shown in the table. The top of the widget shows today's date and how many events you have today and tomorrow.

Both extra-large iPad sizes use the four-area `large` layout. On the Lock Screen, a circular widget shows how many events you have today. Inline and rectangular widgets show one line with `今日日程 N 项` (N events today).

`SHOW_DECORATIONS` is set to `true` at the top of the script by default. It shows three soft circles and three arcs in the lower-right corner. Set it to `false` to turn off only these decorations. The light and dark mode gradient and the content will stay the same.

The finance panel lists this month's most recent entries, with expenses first. Next to the heading, the medium widget shows this month's CNY expenses so far. The large widget does not show a summary. Each entry shows its own currency, and amounts in different currencies are never added together. The interface returns original amounts and does not convert currencies. That would need another data source and rules.

---

## iPhone setup

Follow these steps to set up the script and add it to your home screen:

1. Install Scriptable on your iPhone.
2. Send `/pendo web widget-token` in a private chat. Copy the full token XiaoQing sends you.
3. Open Scriptable, create a script called `pendo_widget`, and paste in all of `pendo_widget.js`.
4. At the top of the script, set `BASE_URL` and `TOKEN`. Leave `SYNC_CALENDAR_ENABLED = false`. See [Scriptable script](#scriptable-script) if you need help.
5. Run the script in Scriptable. Continue when you see a large preview with your Pendo content. If you see `组件加载失败` (widget failed to load), use the reason shown below it to check your address or token.
6. Return to your iPhone home screen. Add a Scriptable widget and choose a size.
7. Edit the widget and select the Pendo script you just saved.
8. For a medium widget, set its parameter to `tasks`, `ledger`, `notes`, or `auto`. Other sizes do not need a parameter.
9. Return to the home screen and make sure the widget shows your content.

If you change `web.port` on the server, update the forwarding port in your reverse proxy too. Update `BASE_URL` in the script only if the address your phone uses changes.

---

## Subscribe to Pendo Calendar

When you subscribe, your iPhone's Calendar app regularly reads your Pendo events. You cannot edit a subscribed calendar. Make changes to events in Pendo instead. To set it up:

1. Sign in to Pendo Web with an HTTPS address your iPhone can reach. Demo accounts cannot create a subscription link.
2. Go to **Settings → Private calendar subscription**, shown as `设置 → 私有日历订阅`. Select `生成或更换订阅链接` to create or replace the link.
3. Confirm when prompted, then select `复制链接` to copy it. This is the only time you can see the full link.
4. On your iPhone, go to **Calendar → Calendars → Add Calendar → Add Subscription Calendar**. Paste the full link and finish adding the calendar.
5. Open the new subscribed calendar. Check your recent and past events.
6. Do not use the subscription together with the script's calendar writes. To use the subscription, leave `SYNC_CALENDAR_ENABLED = false` and turn off the calendar sync automation on all your devices. From then on, edit events in Pendo.

iOS decides when to refresh the calendar. You do not need to open Scriptable while your iPhone is locked.

Here is what the subscription includes:

| Content | How it is included |
|---|---|
| Events | All past and future events still kept in your account, if they have a valid start time |
| Repeating events | Every event that has already been created in the series |
| Events with multiple steps | One event for each step |
| Details for each event | Title, start and end times, reminders (`VALARM`), location, category, content, and notes |
| What is not included | Tasks, finances, standalone notes, diary entries, and attachments |

If a timed event has no end time, it lasts 1 hour by default.

> [!WARNING]
> The subscription address contains a key that gives access to these events. Anyone with the full address can read them, so do not share it. If you replace or revoke the address, the old one stops working right away. Use the new address in Calendar if you replace it. If you use a reverse proxy, also leave the query parameters for `/api/calendar/pendo.ics` out of its access logs.

### Remove copies left by calendar writes

If your system Calendar has both writable copies synced by the script and a read-only subscription, both sets of events appear. Verify that the subscribed calendar is complete before cleaning up the writable copy; skip this section if you have not used calendar writes.

> [!WARNING]
> Cleanup deletes events from the calendar on your iPhone and every other device that uses it. The script cannot undo this. Before you start, check past events in the subscribed calendar and turn off the calendar sync automation on all your devices. Scriptable needs full calendar access for cleanup.

1. In the Calendar app, check past events in the subscription, including the years you plan to clean up. If anything is missing, do not start the cleanup yet.
2. Choose one of these ways to open the cleanup tool:
   - **Run it in the app:** Set `RUN_CLEAN_CALENDAR` to `true` at the top of the script. Save it, then run it directly in Scriptable.
   - **Use a link:** Unlock your iPhone and open `scriptable:///run/pendo_widget?action=clean-calendar`. Replace `pendo_widget` with the script's actual name, and replace spaces with `%20`. You do not need to change the setting if you use the link.
3. Under `旧日历名称` (old calendar name), enter the name of the writable calendar that holds script-synced events. By default, it uses `SYNC_CALENDAR_NAME`, or `Pendo` if that name is empty. The name must match exactly, and there must be only one writable calendar with that name. The script cleans up only this calendar.
4. Enter `起始年份` (start year) and `结束年份` (end year). Use four digits for both years, with the earlier year first. Both years are included, and you can check up to 100 years at a time. By default, the range goes from 10 years ago to 10 years from now. The script uses your phone's timezone to read each event's start date. It checks only events whose start year is in this range.
5. Select `查看匹配事件` (view matching events). This counts the matches but does not delete anything. To leave now, select `取消` (cancel). The script uses markers in the event notes to make two groups:
   - **Sync marker and ID:** The notes include both `[由 Pendo Widget 同步]` and `Pendo-ID`.
   - **Old sync marker only:** The notes include `[由 Pendo Widget 同步]` but not an ID.
6. Check the calendar name, years, and both counts. Then decide whether to delete anything:
   - `删除带 ID 的 N 个` (delete N with an ID): deletes only events with both a sync marker and an ID.
   - `含旧标记在内，共删除 N 个` (delete N in total, including those with an old marker): deletes both groups. If there are only events with an old marker, use this button to delete them.
   - `关闭` (close): closes the cleanup tool without deleting anything.
7. When it is done, you see `已从「日历名」删除 N 个事件` (deleted N events from "calendar name"). Select `完成` (done). The script then clears the sync cursor, the date of the last successful sync saved in Keychain. It finds this record using the current `BASE_URL` and the calendar name you entered.
8. Open the Calendar app. Check that the old copies are gone and your subscribed events are still there. If you changed `RUN_CLEAN_CALENDAR`, set it back to `false`. Otherwise, the cleanup tool will open again the next time you run the script directly in the app.

If there are no events in one group, its delete button does not appear. If there are no matches in either group, your only choice is `关闭`. The cursor is not cleared if you cancel or close the cleanup tool, or if there are no matches. If the cursor is cleared and you turn calendar writes back on later, the first sync starts from 30 days ago.

The script checks only the markers in the notes, so it cannot tell whether you made an event yourself. Events you made yourself without a sync marker are kept. If you added this marker to one of your own events, the script may delete that event too. Check the counts before you confirm.

If there is a problem during deletion, the message tells you how many events were already deleted. They will not be restored, and the cursor will not be cleared. Once you fix the problem, run cleanup again with the same calendar name and years to check for anything left.

---

## Calendar writes (optional)

For most people, the read-only subscription above is enough. Use this method only if you need events in your own writable calendar. When it is on, the script can add, update, or delete calendar events that have Pendo markers.

> [!WARNING]
> The script reads existing events in the target calendar. It also deletes events with complete Pendo markers if they are not in the current sync range. Follow the steps below to create a separate calendar. Do not choose a calendar with your personal events.

1. In the Calendar app, create a writable calendar with a unique name, such as `Pendo`, for this Pendo account.
2. Give Scriptable full access to your calendars in your iPhone settings.
3. At the top of the script, turn on sync and enter the calendar's full name:

   ```javascript
   const SYNC_CALENDAR_ENABLED = true;
   const SYNC_CALENDAR_NAME = 'Pendo';
   ```

4. Run the script directly in Scriptable. Check the notification and events in the target calendar.

To turn off sync, set `SYNC_CALENDAR_ENABLED` back to `false`, or leave `SYNC_CALENDAR_NAME` as an empty string. This does not delete events already in your calendar.

What the script does depends on how you open it:

| How you open it | What it does |
|---|---|
| Run it yourself with sync on, or open a run link without `action` | Only syncs the calendar and shows the result in a notification |
| Run it yourself with sync off | Shows a large preview |
| Open a link with `action=preview` | Only shows a preview. Does not sync the calendar |
| Open a link with `action=sync-calendar` | Only syncs the calendar. If sync is off, the notification asks you to turn on `SYNC_CALENDAR_ENABLED` first |
| Open a link with `action=clean-calendar`, or run the script directly while `RUN_CLEAN_CALENDAR` is `true` | Opens the [cleanup tool](#remove-copies-left-by-calendar-writes) without showing a preview |
| The home screen widget refreshes | Only reads the summary. Does not sync the calendar |

### Set up scheduled sync

Use the URL and Open URLs actions in the iPhone's Shortcuts app to set up scheduled sync:

1. Create a shortcut. Add the URL action and enter `scriptable:///run/pendo_widget?action=sync-calendar`. Replace `pendo_widget` with the actual name of your script in Scriptable, and replace spaces with `%20`. Keep the token in the script. Do not add it to the link.
2. Add Open URLs and choose the URL from step 1.
3. Unlock your phone and run the shortcut once. Check the sync notification and events in Calendar. This link only syncs the calendar, then closes. It does not show a preview.
4. Add this shortcut to your existing scheduled personal automation and run it. You can keep the same time and repeat settings. If Run Immediately is available, choose it.

Opening the URL starts Scriptable. If your phone is locked, iOS may ask you to unlock it first.

### How far each sync checks

Each sync first reads one summary to find out which day it is in your Pendo account's timezone. It then gets all events in that date range from the calendar interface. You get the same range whether you start the sync yourself or use a schedule, even if your phone uses another timezone.

The script saves the day of the last successful sync as a cursor in Keychain:

- **First sync:** checks from 30 days before today to 30 days after today.
- **Later syncs:** check at least the last 30 days and the next 30 days. If the last successful sync was earlier, the script starts from that day so it can catch up on anything it missed.
- **After a long time:** a single check covers up to 3660 days, including the first and last days. If the cursor is too old, the script starts from the earliest date allowed.

Each sync reads the calendar interface once. If the range is longer than 1460 days, the script checks the target calendar on your phone in parts. It saves the new sync date only when every part has been read and all changes and deletions have succeeded.

If the target calendar is missing, the interface does not respond correctly, or an event cannot be saved or deleted, the cursor does not change. Changes that already succeeded stay in place, and the next sync checks the range again.

### How events are matched and updated

`Pendo-ID` identifies each event. If an event has both a sync marker and a `Pendo-ID`, the script always uses the ID to find it. If an event has a sync marker but no ID, the script can match it once by title and start time. After a match, the script adds the ID and uses that from then on.

User events without a sync marker are never changed or deleted. If one has the same title and start time as a Pendo event that needs to be added, the script skips the Pendo event to avoid a second copy. Each event without a marker makes the script skip at most one Pendo event.

Timed events use ISO times with a UTC offset. Your phone adds each one to the calendar at that exact point in time. The server works out the offset from the event's actual time. This works even if your account and phone use different timezones. When daylight-saving time ends, clocks may show the same time twice. The offset tells those two times apart. All-day events use only the date.

Before it changes the calendar, the script checks the full response. If any event is not valid, a timed event has no UTC offset, or the date range does not match the request, the sync stops without making any changes.

If everything is correct, the script follows these rules:

- Timed events use the end time from the interface if it is valid. Otherwise, they last 1 hour.
- Events with only a date become all-day events that last 1 day.
- The location is added to the calendar event. The `[由 Pendo Widget 同步]` and `Pendo-ID` markers are added to its notes.
- If an event with the same `Pendo-ID` already exists, its title, start and end times, all-day status, and location are updated. If nothing changed, it is not saved again.
- If an event in the full sync range was deleted from the server or moved outside the range, the script deletes its calendar copy if it has both markers. It also deletes extra copies with the same `Pendo-ID`.
- Only events with both a sync marker and a `Pendo-ID` can be deleted automatically. Events without markers, events without an ID that were not matched, and events outside the range stay the same.

If several devices sync the same calendar at once, each may add a copy of the same event. Wait until Calendar has finished syncing between your devices. Then run the script on one device to remove duplicate events in the current range.

After a sync, Scriptable shows how many events were added in both the notification and console. It also shows how many were updated, deleted, unchanged, or skipped, but only when a number is greater than 0. If the target calendar does not exist, the notification tells you what name to use. If several writable calendars have the same name, it tells you to use a unique name.

---

## Interaction

- Tap a small widget, or the events area in a medium or large widget, to open the Pendo events page.
- Tap the tasks, finances, or notes area to open that page. Tap the date bar at the top of a large widget, or anywhere else on a medium or large widget, to open the dashboard.
- To make changes, open Pendo Web.
- The script suggests when to refresh, but iOS decides when it actually happens.

---

## Security guidance

- Use an HTTPS reverse proxy to access Pendo Web over the public internet.
- Treat your Widget Token like a password for your personal read-only data. Do not share it.
- Your Widget Token is in the Scriptable script. Keep copies and exports of the script as safe as a password.
- If you give your phone to someone else, lose it, or your token is exposed, send `/pendo web widget-revoke`. Then add a new token to any device you still use. Revoking affects only tokens issued from the current account, so if you have linked accounts, run it from the account that issued the token.
- To check the user, `jti`, expiry time, or whether a token was revoked, ask an administrator to look at the `widget_token_registry` table in `pendo.db`. The revoke command also tells you how many tokens it revoked.

For full details about Web login, permissions, and data, see the [Pendo plugin README (Chinese)](../../plugins/pendo/README.md) and [architecture guide (Chinese)](../../plugins/pendo/ARCHITECTURE.md).
