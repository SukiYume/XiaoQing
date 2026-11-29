# 📱 Pendo Scriptable widget

[中文](../pendo-scriptable-widget.md) | English

Pendo supplies a read-only iPhone Scriptable summary.
It shows upcoming events, tasks, finances, or notes on the home screen.

## 🔐 Interfaces and permissions

| Item | Value |
|---|---|
| Summary interface | `GET /api/widget/summary` |
| Calendar reconciliation interface | `GET /api/widget/calendar?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` |
| Section parameter | `section=tasks\|ledger\|notes\|all\|auto` |
| Authentication | `Authorization: Bearer <widget_token>` |
| Permission scope | `GET /api/widget/*` |
| Lifetime | 365 days (fixed, not configurable) |

`tasks`, `ledger`, and `notes` return events and one specified panel.
`all` returns events and all three panels.
`auto` rotates hourly through `tasks → ledger → notes`.
Widget tokens are read-only Bearer credentials. Browser cookie sessions use a separate permission scope.

## 📌 Issue and revoke tokens

Run this command in QQ private chat:

```text
/pendo web widget-token
```

The token lifetime is fixed at 365 days and is not configurable.
Each issuance creates an independent `jti`.
The server stores its digest, user, issuance time, and absolute expiry time in `pendo.db`.

Revoke the current user's widget tokens:

```text
/pendo web widget-revoke
```

Browser cookie sessions have separate records and revocation boundaries.

## 📌 Scriptable script

Script location:

```text
plugins/pendo/web/scriptable/pendo_widget.js
```

Set the Pendo Web URL and widget token at the script top:

```javascript
const BASE_URL = normalizeBaseUrl('https://example.com/pendo');
const TOKEN = 'PASTE_WIDGET_TOKEN_HERE';
```

Set `BASE_URL` to the Pendo Web root address that the phone can reach, such as the reverse-proxy subpath `https://example.com/pendo`.
Pendo Web listens only on the server's `127.0.0.1:12001` by default. On the phone, `127.0.0.1` means the phone itself, so do not use it.
LAN or public access needs a TLS reverse proxy. See the [Pendo plugin README (Chinese)](../../plugins/pendo/README.md) for the requirements.

Set `TOKEN` to the complete value returned by `/pendo web widget-token`.
For HTTP 401, generate a new token in QQ private chat and replace `TOKEN` at the script top.

## 📌 Summary layout

Events cover the next 30 days, with at most 5 entries.
Task, finance, and note panels each return at most 5 entries.
The three widget sizes use these fixed data and layout contracts:

| Size | Request parameters | Display |
|---|---|---|
| `small` | Fixed `section=auto` | Event summary and list |
| `medium` | Widget parameter `tasks`, `ledger`, `notes`, or `auto` | Events on the left, one panel on the right |
| `large` | Fixed `section=all` | Events, tasks, finances, and notes |

`small` and `large` use fixed sections. Widget parameters control `medium`.
Invalid or empty medium parameters fall back to `auto`.
All sizes share title, time, body, and status type-size hierarchy.
Both extra-large iPad sizes use the large four-panel layout. Circular Lock Screen widgets show today's event count. Inline and rectangular widgets show the count with a short label.
The `SHOW_DECORATIONS` setting defaults to `true` and displays three soft circles and three arcs in the lower right. Set it to `false` to turn off the decoration layer and keep the gradient and content.

Finance summaries return and display income, expense, and balance separately by currency.
Amounts keep their currency labels.
The interface supplies original-currency totals. Additional sources and rules are necessary for exchange conversion.

## 📌 iPhone setup

1. Install Scriptable.
2. Run `/pendo web widget-token` in QQ private chat.
3. Create a script and paste the complete `pendo_widget.js` content.
4. Set `BASE_URL` and `TOKEN` at the script top.
5. Run the script in Scriptable and check the large widget preview.
6. Add a Scriptable widget to the iPhone home screen.
7. Select the Pendo script.
8. For a medium widget, set its parameter to `tasks`, `ledger`, `notes`, or `auto`.

For a custom server port, update both `config.plugins.pendo.web_port` and script `BASE_URL`.

## 📅 Subscribe to Pendo Calendar

1. Sign in to Pendo Web using an HTTPS address reachable from the iPhone. Open Settings → Private calendar subscription, generate a link, and copy the complete URL.
2. In iPhone Calendar, select Calendars → Add Calendar → Add Subscription Calendar and paste the URL. iOS schedules refreshes independently of Scriptable.
3. Update the script on your phone, keep `SYNC_CALENDAR_ENABLED = false`, and disable the old calendar automation. Edit subscribed events in Pendo.

The subscription covers all retained past and future events with a valid start time, including stored occurrences and individual collection nodes. It includes the title, times (timed events without an end time default to a 1-hour duration), reminders (`VALARM`), location, category, content and notes. Tasks, ledger entries, standalone notes, diary entries and attachments are separate data. Anyone with the URL can read the feed. Generating a replacement or revoking the link invalidates the old one. Configure reverse proxy access logs to omit this endpoint’s query string.

**Remove old copies.** Check historical events in the subscription first. Either set `RUN_CLEAN_CALENDAR = true` at the top of the script and run it inside Scriptable (then set it back to `false`), or open `scriptable:///run/pendo_widget?action=clean-calendar` on the unlocked phone using the actual script name. Enter the old writable calendar name and the range of event start years (up to 100 years per run). Review the counts, then confirm or cancel. The script can remove events with both the sync marker and ID, or also include older marker-only copies with explicit confirmation. It preserves unmarked events and clears the sync cursor for that calendar after cleanup. Cleanup requires full calendar access.

## 📌 Optional Scriptable calendar writes

To enable writes to a local calendar, set these values at the top of the script.

```javascript
const SYNC_CALENDAR_ENABLED = true;
const SYNC_CALENDAR_NAME = 'Pendo';
```

Create a uniquely named, writable calendar for this Pendo account in the Calendar app. Grant Scriptable full calendar access so it can read existing events and update or remove events marked by Pendo.
Set `SYNC_CALENDAR_NAME` to an empty string to disable synchronization.

With calendar sync enabled, a manual run or a plain run URL synchronizes the calendar and reports the result in a notification. With sync disabled, a manual run shows the large preview. A URL with `action=preview` only shows the preview.
Home-screen refresh reads only the summary, with at most 5 events.

For scheduled calendar synchronization, use the built-in URL and Open URLs actions in Shortcuts.

1. Enter `scriptable:///run/pendo_widget?action=sync-calendar` in the URL action. Use the actual script name from Scriptable and encode spaces as `%20`. Keep the token in the script.
2. Add Open URLs with the URL from the previous action. Run it once with the phone unlocked and check the notification and the events in Calendar. This entry point finishes after synchronization.
3. Run this shortcut from your existing time-of-day automation. Keep the desired time and repeat interval and select Run Immediately where available. The URL opens Scriptable and iOS may require unlocking the device.

Both entry points fetch the complete window through the calendar interface.
`Pendo-ID` markers identify events by item ID.
Older events with a synchronization marker and no ID can be claimed once by title and start time.
User events without synchronization markers keep their original content and existence.

A successful-day cursor in Keychain controls the window:

- The first successful run queries 30 days before through 30 days after the current day.
  This establishes a complete recent calendar window.
- Later runs always look back at least 30 days and forward 30 days from the execution day.
  An earlier successful cursor extends the start to fill the interval.
- One API window permits at most 3660 days.
  Older saved cursors start at the earliest date within that limit.
- Each reconciliation reads the calendar API once. The device normally queries the target calendar once and splits ranges longer than 1460 days into successive queries.
  The cursor advances after the API read and all reconciliation operations succeed.
- A missing calendar, API failure, or event-save failure keeps the original cursor.
  The next run processes the same window again.

Calendar writes reconcile by `Pendo-ID`.
Timed events represent actual instants with offset-aware ISO timestamps. Devices write those instants to the calendar.
The server derives offsets from the event timeline.
This covers different user/device timezones and repeated wall-clock times during daylight-saving rollback.
All-day events keep date-only semantics.
The script checks the complete response before writing. Invalid items, timed entries without a UTC offset, and mismatched date ranges stop reconciliation.

The write rules follow:

- Timed events default to 1 hour. Valid API end times take priority.
- Date-only events become 1-day all-day events.
- Calendar events receive the location. Notes contain `[由 Pendo Widget 同步]` and `Pendo-ID` markers.
- Existing `Pendo-ID` events update title, start, end, all-day state, and location in place.
  Identical fields skip repeat saves.
- Within the complete current window, managed events deleted on the server or moved outside the window are removed.
  Duplicate copies with the same `Pendo-ID` are also removed.
- Devices syncing to the same calendar simultaneously can each create a copy of an event. Once the device calendars have synchronized, one subsequent script run removes duplicates in the window.
- Automatic deletion applies to events with both the synchronization marker and `Pendo-ID`.
  Unmarked events, older events without IDs, and events outside the window remain unchanged.

After direct execution, notifications and console output show added, updated, deleted, unchanged, and skipped counts.
A missing-calendar notification identifies the necessary calendar name.

## 📌 Interaction

- Tap the small widget or the event area in a medium or large widget to open Pendo events.
- Tap tasks, finances, or notes to open that module.
- Edit data in Pendo Web.
- iOS controls actual refresh frequency. The script supplies a suggested refresh time.

## 🔐 Security guidance

- Use an HTTPS reverse proxy for public Pendo Web access.
- Treat widget tokens as personal read-only data credentials.
- Scriptable source contains the token. Manage script copies and exports as personal credentials.
- After phone transfer, loss, or credential exposure, run `/pendo web widget-revoke`.
- Check user, `jti`, expiry, and revocation results in Pendo logs.

See the [plugin README (Chinese)](../../plugins/pendo/README.md) and [architecture (Chinese)](../../plugins/pendo/ARCHITECTURE.md) for complete Web authentication and data models.
