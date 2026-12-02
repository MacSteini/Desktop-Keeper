# Desktop-Keeper Troubleshooting

[Back to the Desktop-Keeper README](../README.md "Back to the Desktop-Keeper README")

## Diagnostics

Open Terminal and change to the folder containing `Desktop-Keeper.py`. If you followed the Quick Start, run `cd ~/Desktop-Keeper`. Then run:

```sh
./Desktop-Keeper.py doctor
./Desktop-Keeper.py status
```

A fresh installation using the default settings shows these lines among its status output. The matching layout name depends on your display setup.

```text
Agent: running
Notifications: off (preset; run notifications for individual settings)
Installed helper: current
LaunchAgent timing: check 5s; restore delay 2s; autosave delay 8s
Matching layout: yes (...)
Error log: empty
```

`status` also identifies an unhealthy loaded agent, a configured helper path that differs from the script you ran, and unreadable LaunchAgent timing, with the appropriate next step. It compares paths rather than script contents. `doctor` reports the interpreter it would use for installation as `Python interpreter` and checks the installed interpreter as `LaunchAgent Python`. For a configured interpreter outside its known candidates, `doctor` reports that the version is unverified. Check that interpreter with `--version`. If either check reports `FAIL`, install or select a working Python 3.9 or later interpreter, then run `python3 Desktop-Keeper.py restart` to update the helper. `setup` saves the visible layout only when no profile or deletion marker exists for the current display setup.

If setup has not run, `status` shows the missing pieces and suggests the next command.

## Restart And Logs

Run `status` to check the installed timings. `restart` preserves omitted timing options. To restart with the existing timings, use:

```sh
./Desktop-Keeper.py restart
```

If the installed plist is readable but contains missing or invalid timing arguments, inspect it with `doctor` or specify all three values. For example, `./Desktop-Keeper.py restart --interval 5 --restore-delay 2 --save-delay 8` sets the defaults. An ownership or file-access error still needs to be resolved.

If a restart fails, keep the previous script and plist available. When rollback cannot confirm that the watcher stopped, leave the files in place. If it stopped but restoring its configuration failed, the helper stays stopped. Inspect the error and run `./Desktop-Keeper.py doctor` before retrying.

Read logs:

```sh
./Desktop-Keeper.py log
./Desktop-Keeper.py log --errors
./Desktop-Keeper.py log --activity --lines 100
```

Clear historical logs:

```sh
./Desktop-Keeper.py log --clear
./Desktop-Keeper.py log --clear --errors
./Desktop-Keeper.py log --clear --activity
```

Before rotating logs, stop the installed helper with `./Desktop-Keeper.py stop` and any foreground watcher with Control-C. Choose one of these commands:

```sh
./Desktop-Keeper.py log --rotate
./Desktop-Keeper.py log --rotate --errors
./Desktop-Keeper.py log --rotate --activity
```

Resume whichever watcher you were using afterwards. Rotated logs are saved beside the active logs with a timestamp, for example `watch-20260709-101530.err.log`. Use either `--clear` or `--rotate`, not both in the same command.

Print both active log paths with:

```sh
./Desktop-Keeper.py log --paths
```

## macOS Permissions

Desktop-Keeper may need two different macOS permissions:

- Automation: allow Terminal, Python, or your shell app to control Finder.
- File access: the background LaunchAgent runs the absolute Python interpreter recorded by `setup` and must be able to read the configured Desktop-Keeper script. macOS may expose this under Files and Folders or Full Disk Access.

If Finder automation is blocked, open:

```text
System Settings → Privacy & Security → Automation
```

Allow Terminal, Python, or your shell app to control Finder.

If the error log reports `Operation not permitted` while opening the script, use `doctor` to identify the interpreter under `LaunchAgent Python`. Give it access in macOS Privacy settings, or copy the script to a trusted, readable folder outside Desktop, Documents, Downloads, iCloud Drive and external volumes. Run `restart` from the copy you want the watcher to use, then check `status` before retiring the old copy.

An `Unsafe directory`, ownership or linked-file error comes from Desktop-Keeper’s own checks. Inspect the path named in the error, its owner, links and write permissions. Granting broader macOS privacy access does not fix an unsafe path.

## Notifications Do Not Appear

See the [native notification guide](NOTIFICATIONS.md "Build, installation and operation of native notifications") for build requirements and the installed app location at `~/Applications/Desktop-Keeper.app` in your home directory.

Inspect event settings and the separate macOS permission state:

```sh
./Desktop-Keeper.py notifications
./Desktop-Keeper.py notifications --os status
```

The default preset is `off`; an individual override may still enable an event. Enable the events you want with `notifications important` or `notifications --event startup --mode on`. This automatically prepares the native app and requests permission only if undecided. No manual app launch or watcher restart is needed.

If the first build reports missing Apple Command Line Tools, install those tools separately before retrying. Desktop-Keeper does not download them, and notifications remain optional. No paid developer account is required. If a same-name app lacks a valid ownership receipt, Desktop-Keeper leaves it untouched; resolve the conflicting app rather than deleting or inventing an ownership receipt.

If permission is denied, CLI event choices remain saved. Allow **Desktop-Keeper** in System Settings → Notifications, then retry. Appearance and sound belong to macOS. Check Focus when scheduling succeeds but nothing appears.

```sh
./Desktop-Keeper.py notifications --os authorize
./Desktop-Keeper.py notifications --os test
```

The test prepares permission and schedules a harmless message without layout work. Changing event settings alone does not send a test or replay old events. Watcher delivery never builds the helper or prompts for permission. A scheduling receipt does not prove visibility; inspect pending/delivered state separately.

If a native app update fails, read the recovery message. When recovery is incomplete, keep the files at the reported path. If only old-copy cleanup failed after the status check, the new app is already installed. See [update recovery](NOTIFICATIONS.md#private-state-and-removal "Notification ownership and recovery").

`notification skipped` means settings, transport or internal handling failed. Missing apps, denied permission, signature/ownership failures, launch failures, timeouts and malformed replies are reported separately. Matching failures retain the existing 30-minute log cooldown and do not interrupt restore, verification or autosave.

## Python Not Found

If Terminal reports `env: python3: No such file or directory` or `python3: command not found`, install Python 3.9 or later from [python.org](https://www.python.org/downloads/macos/ "python.org") and confirm the version with `python3 --version` before trying again. Desktop-Keeper cannot display its own diagnostic until Python can start the script.

## Monitoring Paused With A Pending Icon Change

If a display check fails while an icon change is waiting to be saved, Desktop-Keeper checks the display setup and positions again. It saves automatically only if the setup and pending positions remain unchanged for the autosave delay and the saved profile has not changed. It also checks that the saved profile has not changed during an ordinary pending autosave. If the checks fail, it pauses automatic changes for that setup and reports the pause in the activity log and, when enabled, an error notification.

Check the visible icon positions. If they are correct and you use the installed background helper, save them and restart it:

```sh
./Desktop-Keeper.py save
./Desktop-Keeper.py restart
```

For a foreground-only session, stop `watch` with Control-C, save the intended arrangement, then run `./Desktop-Keeper.py watch` again with your previous timing options.

If the positions are wrong, arrange the icons or preview and restore the intended profile first. Save only once the desktop looks right.

## Unexpected Right-Aligned Layout After Sign-In Or Update

If the desktop happens to appear unexpectedly right-aligned after sign-in or a macOS update, do not move icons or manually save the layout while that arrangement remains visible. One icon movement can make the entire visible arrangement eligible for a later autosave, particularly if macOS reports an unrecognised display fingerprint.

For a recognised display fingerprint, Desktop-Keeper restores the saved positions and keeps autosave disabled until the positions of items present in both the saved and current layouts remain verified for the configured autosave delay. A nonempty saved layout requires at least one shared item; an empty saved layout is verified only while the current desktop is also empty. Check whether the helper is running and whether the current fingerprint has a matching layout:

```sh
./Desktop-Keeper.py status
./Desktop-Keeper.py doctor
```

Inspect the activity and error logs for restoration, verification, or Finder permission problems:

```sh
./Desktop-Keeper.py log --activity --lines 100
./Desktop-Keeper.py log --errors --lines 100
```

If the intended layout does not return, list the saved profiles before choosing a restore target:

```sh
./Desktop-Keeper.py list
```

An unrecognised fingerprint is saved as a baseline unless that setup was explicitly deleted, so `status` can report a matching profile even when that new profile contains the unwanted visible arrangement. If the matching profile is the expected saved setup, preview the default restore before allowing Desktop-Keeper to move icons:

```sh
./Desktop-Keeper.py restore --dry-run
```

The preview shows the saved label, fingerprint, and item count, not the saved icon positions. If those details identify the intended layout, restore it:

```sh
./Desktop-Keeper.py restore
```

If `status` reports no matching layout, or the matching profile appears new or wrong, choose the intended earlier fingerprint from `list`. Replace `SAVED_FINGERPRINT` with that value and preview the restore:

```sh
./Desktop-Keeper.py restore --dry-run --fingerprint SAVED_FINGERPRINT
```

If the preview identifies the intended layout, [back up your saved layouts](USAGE.md#back-up-and-restore-saved-layouts) and leave the installed and foreground watchers stopped. Restore using the same fingerprint:

```sh
./Desktop-Keeper.py restore --fingerprint SAVED_FINGERPRINT
```

Inspect the result. Run `save` only if you want this arrangement to replace the current setup’s saved layout. Resume monitoring when you are ready to use the saved layout for the current setup. A display fingerprint that Desktop-Keeper has not seen before uses the current visible layout as its baseline unless that setup was explicitly deleted.

## A Deleted Layout Does Not Return

If `status` shows `Matching layout: no (deleted; this display setup is not managed)`, automatic saving is off for that setup. With the intended displays connected and the icons arranged as you want them, choose `Layouts` → `Save current layout` or run `./Desktop-Keeper.py save`. This enables management for that setup again.

## Icons Still Move

Check Finder’s desktop sorting and alignment settings. Automatic sorting can override free icon placement.

If a rearranged display setup has the same fingerprint as before, save the intended arrangement explicitly. Relative display positions are not part of the fingerprint, so the two arrangements cannot have separate saved layouts:

```sh
./Desktop-Keeper.py save --label "Name"
```
