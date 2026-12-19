# Backup health check

Old backups are deleted only when the system has been working. Each backup gets
a short record saying whether things looked healthy, and the Heartbeat page
shows it.

## The problem

The daily backup (07:17 UTC) keeps the newest 5 copies and deletes the oldest,
whatever state the system is in. If the agents break on Monday and nobody
notices until Saturday, the last good copies from before Monday are already
gone.

## What each backup run does

1. Copies every database and checks each copy is intact (this already happens),
   unless the low-disk rule below stops it first.
2. Checks the system's health since the previous copy (see below).
3. Writes a record for the new copy: when it was made, its size, how many
   databases it holds, healthy or not, and the reasons if not.
4. Deletes old copies only under the rules below.

## Healthy means

The backup compares the saved wake schedule with the heartbeat's record of
wakes, for the time since the previous copy:

- every wake that was due has an entry in the record. A stopped heartbeat or a
  down server writes nothing, so its wakes show up as missing;
- no wake is marked missed; and
- at least one wake finished.

The schedule has wakes every day, weekends included, so silence is never
counted as a quiet day. The heartbeat's note of a day that failed to open is
not used: it is wiped once the day opens, so a bad morning would leave no
trace. Missing and missed wakes are the lasting signal.

The backup only reads the schedule and the record; it never changes them.

## Rules for deleting

- **Healthy copy:** keep the newest 5, as today.
- **Unhealthy copy:** delete nothing, and note "old copies held: unhealthy
  since <date>".
- **The newest healthy copy is never deleted**, however old it gets.
- **A hard limit of 8 copies**, so a long bad spell can't fill the disk again.
  Past 8, the oldest unhealthy copies go first, and never the newest healthy
  one.
- **Low disk:** if less than 8 GB would be free after a copy, the backup stops
  before copying and says so, rather than failing halfway like on 2026-12-19.
  It still adds a record line and updates the summary with the free space and
  the reason it stopped, so the Heartbeat page shows the warning.
- **Any other failure** (a copy that fails its check, say) is recorded the
  same way, so the page never shows an old "healthy" line after a failed run.

## The record

- One line per copy, added to a file next to the backups. Nothing is removed
  from it, so the history survives after the copies are deleted.
- A short summary is also written where the dashboard can read it: the newest
  copy, the newest healthy copy, how many are held and why, and free disk
  space. The backups themselves stay readable by root only.

## On the Heartbeat page

A **Backups** line: "5 copies, newest 07:18 today, healthy. 22 GB free." When
copies are held or the disk is low, the line also appears under "Needs a look".

## Phases (one PR each)

1. The backup checks health, writes the record and summary, and follows the
   deleting rules. Changes `deploy/backup_data.py` and its tests.
2. The Heartbeat page shows the Backups line. Read-only, like the rest of that
   page.

## Not in this plan

- Copies kept off the droplet (offsite).
- A restore button. Restoring stays a manual job.
- Email or phone alerts.

## Still open

- Are the thresholds right: 8 copies at most, 8 GB free at least, and "at
  least one wake finished"?
- Should one failed wake out of many count as unhealthy, or only when most
  fail?
- A deliberate pause or a spent budget also leaves wakes undone. This plan
  counts that as unhealthy, so old copies are held (the safe side). Is that
  wanted, or should a pause the owner set be exempt?
