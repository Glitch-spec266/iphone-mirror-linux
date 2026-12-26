---
name: cleanup
description: Clean up the user's iPhone while they watch - big videos, look-alike photos, unused apps, tracking and background settings. Use when they run /cleanup or ask to free up space on, tidy or speed up their iPhone.
---

# Clean up an iPhone

Find what wastes space, let the user choose, then do it on the phone in the mirror window. Nothing is deleted before they choose, and nothing leaves their computer except what you look at yourself.

## 1. Look (changes nothing)

1. `iphone_status`: the phone must be ready and unlocked.
2. `uv run ${CLAUDE_PLUGIN_ROOT}/skills/cleanup/phone.py scan`. It prints the totals and writes `report.json` and picture sheets. With no `uv`, ask the user to install it.
3. Before you open the sheets, tell the user that you would then see small versions of their photos, and ask if that is fine. If not, go by dates, lengths and sizes only.
4. Look at the sheets. For look-alikes the first one is the suggested keeper: check that it really is the best (sharp, eyes open), and change it if not. Different moments are not duplicates.
5. Read these settings pages with `iphone_open_url`, one by one, and note what is on:
   - `settings-navigation://com.apple.Settings.PrivacyAndSecurity/USER_TRACKING` (apps asking to track)
   - `.../PrivacyAndSecurity/ADVERTISING` (personalized ads)
   - `.../PrivacyAndSecurity/PROBLEM_REPORTING` (analytics)
   - `.../PrivacyAndSecurity/LOCATION` (apps set to Always)
   - `settings-navigation://com.apple.Settings.General/AUTO_CONTENT_DOWNLOAD` (background refresh)

## 2. Let them choose

Show one short numbered list, most space first: what, how many, how much it frees. Name each video by date and length, and each app by name. Say what you are unsure about. If iCloud Photos is on, say that a deleted photo also goes from their other devices.

Then ask which numbers to do. Do only those. "Clean it all" covers the list you showed, nothing else.

## 3. Do it

Use `then: "elements"` to act and read in one call. Check that the right page is open before you tap or swipe.

**Photos and videos: always in the Photos app, never by deleting files.** Files deleted from outside leave a broken library.
1. Photos > Search (`id: "SearchTab"`), type `videos December 6, 2026`. For all screenshots type `Screenshots` and tap the suggestion with that name and a count.
2. Tap the keyboard's `search` key. Select does nothing while the keyboard is open.
3. Select, then tap the ones they chose. Use Select All only if every result is on the list.
4. Read "Show Selected (N)". N must be the number you expect, else stop and look. Search can find a few less than `scan`; never more.
5. Delete. The button that confirms counts the "Top Results" a second time: with 9 of them it says N + 9. Any other number: do not confirm.
6. Confirm, then run `scan`: Recently Deleted must have grown by exactly N.

**Apps:** `uv run ${CLAUDE_PLUGIN_ROOT}/skills/cleanup/phone.py uninstall BUNDLE_ID`. The app's data on the phone goes with it and there is no undo, so say that when they choose. Never remove an authenticator, wallet or bank app unless they name it.

**Settings:** tap a switch at its right edge (x + width/2 - 24), then read it back. Never change passwords, accounts, Face ID or iCloud here.

## 4. Check and finish

1. Run `scan` again and compare the numbers with what you meant to do.
2. Tell them what changed, what did not work, and how to undo it. Photos stay in Recently Deleted for 30 days, and the space is free only after that is emptied.
3. **Ask them to look through Recently Deleted first.** Empty it only after they have looked and said so.
4. `uv run ${CLAUDE_PLUGIN_ROOT}/skills/cleanup/phone.py forget` deletes the copies of their photos on this computer.
