# Desktop-Keeper Usage

[Back to the Desktop-Keeper README](../README.md "Back to the Desktop-Keeper README")

## Setup Behaviour

`setup` detects the current display setup, saves its current layout, configures the LaunchAgent to use this script, and starts the per-user LaunchAgent. If a layout or deletion marker already exists for this setup, `setup` stops without replacing it.

Interactive `Setup` shows the current notification level and asks whether Desktop-Keeper should use `off`, `errors`, `important`, or `all` before the final confirmation. Cancelling leaves the notification setting and setup state unchanged. The direct `setup` command preserves the existing notification level; use the `notifications` command when you want to change it non-interactively.

Run `setup`, `start`, or `restart` only from a location where `Desktop-Keeper.py` and every parent folder are owned by your macOS account or root and are not writable by other users. Desktop-Keeper checks ownership and POSIX write modes before configuring the LaunchAgent to run it. It does not inspect macOS ACLs automatically; review any ACL entries yourself before setup.

If macOS asks whether Terminal or Python may control Finder, allow it. Desktop-Keeper needs Finder automation to read and set desktop icon positions.

## Daily Use

When the helper starts or recognises a display setup, it restores the saved positions. Autosave resumes after the positions of all items present in both layouts have matched for the configured delay. A nonempty saved layout needs at least one matching item. An empty saved layout requires an empty desktop for the same delay.

Desktop-Keeper identifies a setup by its display details and Finder’s desktop icon size and grid spacing. Matching ignores refresh rate but distinguishes resolution and the main display. The Finder settings are read as one desktop-wide pair; Desktop-Keeper does not identify separate values for individual screens. When the combination changes, the helper waits until it has remained unchanged for at least the larger of the check interval and autosave delay. It then restores a matching profile or saves the current positions as a new baseline unless the setup was explicitly deleted. If the settings cannot be read, monitoring skips the sample instead of assuming values.

Finder can report intermediate values while a slider is being moved. A stable interval reduces accidental profiles but cannot distinguish a long pause while adjusting a slider from a finished change, and macOS does not guarantee when Finder publishes a setting to other processes. Avoid leaving a slider at an unintended value for the full interval; check your layouts and keep a private backup.

## Daily Commands

If the desktop unexpectedly appears right-aligned, leave the icons in place. Moving one icon can make the entire arrangement eligible for autosave. Use the [troubleshooting guide](TROUBLESHOOTING.md#unexpected-right-aligned-layout-after-sign-in-or-update "Recover the intended layout") to identify and preview the intended profile.

Default timings:

| Setting | Default |
| --- | --- |
| Display check | every 5 seconds |
| Minimum restore delay, overlapping display stabilisation | 2 seconds |
| Autosave delay after icon changes | 8 stable seconds |

You can run `./Desktop-Keeper.py` without arguments in an interactive terminal to open a text menu. The explicit commands remain available for automation, troubleshooting, repeatable instructions, and custom timings.

Choose `Layouts` and then `Rename saved layout` in the text menu, select a profile, and enter its new name. Leave the name blank to cancel. The name must differ from the automatic display summary. Renaming changes the selected profile’s name without reading, saving, or restoring Finder icon positions. The list shows each profile’s custom name when present, display names, resolutions, main-display marker, icon size and grid spacing when recorded, item count, and save time, with its fingerprint on the next line.

## Commands

Run commands from the folder containing `Desktop-Keeper.py`. If you followed the README’s Quick Start, open Terminal and run:

```sh
cd ~/Desktop-Keeper
```

If you moved the folder elsewhere, use that folder’s path instead.

| Command | Purpose |
| --- | --- |
| `./Desktop-Keeper.py` | Open the optional interactive text menu |
| `./Desktop-Keeper.py setup` | Save the current layout, configure the current setup, and start the background helper |
| `./Desktop-Keeper.py status` | Show the version, current display setup, saved profile, agent health and timing, installed-helper state, and notification level |
| `./Desktop-Keeper.py doctor` | Check permissions, paths, LaunchAgent, saved layouts, and logs |
| `./Desktop-Keeper.py log` | Show recent errors if the error log has entries, otherwise show recent activity |
| `./Desktop-Keeper.py notifications` | Show the preset, effective events and overrides |
| `./Desktop-Keeper.py list` | List saved display profiles |
| `./Desktop-Keeper.py save --label "Main setup"` | Save the current layout manually |
| `./Desktop-Keeper.py delete --current` | Delete the saved layout for the current display setup |
| `./Desktop-Keeper.py restore` | Restore the saved layout for the current display setup |
| `./Desktop-Keeper.py start` | Start or update the background helper |
| `./Desktop-Keeper.py stop` | Stop the background helper |
| `./Desktop-Keeper.py restart` | Update and restart the background helper |
| `./Desktop-Keeper.py watch` | Run the helper in the foreground; saves a missing baseline but does not install the LaunchAgent |
| `./Desktop-Keeper.py uninstall` | Remove the LaunchAgent, owned notification app, saved layouts, settings and logs |

Preview a restore for the current display setup:

```sh
./Desktop-Keeper.py restore --dry-run
```

The preview reports the saved layout’s label, fingerprint, and item count; it does not show icon positions or check whether individual items can be moved. In the interactive menu, choose `Layouts` and `Restore layout`. The current display option shows the detected displays, Finder settings, fingerprint, and matching saved layout or indicates when no layout matches. Choose it or a numbered saved layout, then choose Preview or Restore. To preview a different saved layout from the command line, first run `./Desktop-Keeper.py list`, then replace `SAVED_FINGERPRINT` below with the fingerprint shown for that layout:

```sh
./Desktop-Keeper.py restore --dry-run --fingerprint SAVED_FINGERPRINT
```

Run `restore` without `--dry-run` only when you want Desktop-Keeper to move Finder desktop icons. Items that are missing or unavailable are skipped; `restore` does not recreate files or folders.

When applying another setup’s profile, [back up the current layouts](#back-up-and-restore-saved-layouts) and keep all watchers stopped. After restoring, inspect the desktop. Use `save` only if you want these positions to become the current setup’s saved layout. Restart monitoring when you are ready for it to manage the current setup again.

Before each restore attempt, Desktop-Keeper checks that the saved layout and current display setup have not changed. This also applies when `--fingerprint` selects a different saved layout, so an actual restore requires current display detection even with an explicit fingerprint. An explicit-fingerprint preview does not. If a restore stops after it has started, some items may already have moved; inspect the desktop before retrying.

`save` replaces the saved positions for the current display setup with the visible positions; it does not create a separate version. Check the desktop first, and [back up saved layouts](#back-up-and-restore-saved-layouts) if you need to keep the previous version.

Delete the saved layout for the current display setup:

```sh
./Desktop-Keeper.py delete --current
```

To delete a different saved layout, replace `SAVED_FINGERPRINT` with its fingerprint from `./Desktop-Keeper.py list`:

```sh
./Desktop-Keeper.py delete --fingerprint SAVED_FINGERPRINT
```

Choose exactly one of `--current` and `--fingerprint`. In an interactive terminal, Desktop-Keeper shows the saved label and fingerprint and asks for confirmation. Non-interactive use requires `--yes`. Cancelling, omitting non-interactive confirmation, or naming an unknown fingerprint leaves the Store unchanged. The text menu also lists saved layouts and lets you select one for deletion.

If the selected layout changes before deletion, the command stops without deleting it. Review the updated layout before trying again.

After deletion, Desktop-Keeper confirms that automatic saving is off for that display setup. Other profiles keep their existing settings. To enable autosave again, switch to the deleted setup, arrange the icons and choose `Layouts` → `Save current layout` or run `./Desktop-Keeper.py save`. If the helper was loaded, Desktop-Keeper checks its state after deletion. Run `doctor` if it reports a problem.

For a foreground session, run `./Desktop-Keeper.py watch` and stop it with Control-C. It can restore a known profile or save a new baseline for a previously unseen setup. An explicitly deleted setup stays excluded. Use `setup` for a first background installation.

`status` reports the version of the script you ran, whether the LaunchAgent is running or unhealthy, the current notification level and installed watcher timing, and whether the configured helper path matches the script you ran. It does not compare script contents. If it reports `Installed helper: update required`, run `restart` from the trusted script location you want the background helper to use.

Operations that change saved state wait up to ten seconds for another Desktop-Keeper operation to release the state lock. If the state is still busy, the command stops with an error; wait for the current operation to finish before retrying. A single Finder restore attempt can take longer than this.

Without a log selection, `log` shows the error log if it contains entries; otherwise it shows the activity log. It shows the most recent 50 lines by default. Use `--errors` and `--activity` together to show both.

## Notifications

Notifications default to `off` and use private settings separate from saved layouts. Change them in the `Notifications` menu or through the command line. The existing watcher reads current event choices for each eligible event, so no restart is needed.

```sh
./Desktop-Keeper.py notifications
./Desktop-Keeper.py notifications off
./Desktop-Keeper.py notifications errors
./Desktop-Keeper.py notifications important
./Desktop-Keeper.py notifications all
```

| Preset | Events |
| --- | --- |
| `off` | None, unless individually enabled |
| `errors` | Watcher problems requiring attention |
| `important` | Errors and verified restores |
| `all` | All six events below |

| Event | Meaning |
| --- | --- |
| `errors` | A watcher problem requires attention |
| `restored` | Restored positions remained verified for the full stability delay |
| `initial-save` | A new display setup’s first layout was saved |
| `autosave` | A stable icon change was saved |
| `startup` | Checking began for the first observed display setup |
| `display-change` | Checking began after an observed display or Finder grid change |

Checking messages do not claim that icons have moved or verification succeeded. Repeated samples of the same setup, including transient retries, do not repeat them. Only `restored` announces a verified restore. Repeated errors retain the existing recovery tracking and 30-minute cooldown; this in-memory limiter resets when the watcher restarts.

```sh
./Desktop-Keeper.py notifications --event startup --mode on
./Desktop-Keeper.py notifications --event autosave --mode off
./Desktop-Keeper.py notifications --event restored --mode default
```

An override takes precedence over its preset. Selecting a preset clears all overrides. To remove just one override, choose **Use preset** or specify `--mode default`. If the inherited setting enables that event, Desktop-Keeper prepares the native helper and may request permission. Existing startup and display-change panel settings are recognised as event overrides unless a newer override exists.

### Native App And Permission

The [native notification guide](NOTIFICATIONS.md "Build, installation and operation of native notifications") explains why the app is built outside the checkout, how `~/Applications` differs from `/Applications`, and when installation or rebuilding happens.

Enabling an event or non-off preset prepares the native helper and requests macOS permission only if undecided. The single Python script embeds its Swift source, so the downloaded script and the Home copy need no sibling resources. The first build requires installed Apple Command Line Tools; Desktop-Keeper checks for them before compiling and never downloads or installs tooling. Compilation uses built-in Cocoa and UserNotifications, followed by ad-hoc signing. No paid developer account is needed.

The app is installed at `~/Applications/Desktop-Keeper.app`, with the dedicated identity `io.github.macsteini.desktopkeeper.notifications` and display name **Desktop-Keeper**. A private receipt records the current user, app path, bundle identity, source digest and installed executable/plist hashes. Reuse verifies the bundle and its signature; matching source skips compilation. A source or architecture change rebuilds on the next explicit enable or authorization. Ordinary watcher sends never build, update or ask permission.

An update stages the new app beside the installed one and checks its status before discarding the previous copy. If installation fails, Desktop-Keeper attempts to restore the previous app and receipt. If recovery is incomplete, keep the files at the path in the error. A cleanup error after a successful status check leaves the healthy new app installed. See the [native notification guide](NOTIFICATIONS.md#private-state-and-removal "Notification ownership and recovery").

Event preferences and macOS permission are separate. If CLI authorization fails, event choices stay saved and the command exits nonzero with the reason. Showing event settings, disabling an event or choosing `off` does not launch or install the helper. Plain `setup`, `start` and `restart` preserve configuration without requesting permission. Interactive Setup with an explicit non-off choice prepares permission before any layout snapshot or LaunchAgent change; preparation failure leaves previous layout and event settings unchanged.

The Notifications menu includes permission status, authorization and a harmless test. CLI equivalents are:

```sh
./Desktop-Keeper.py notifications --os status
./Desktop-Keeper.py notifications --os authorize
./Desktop-Keeper.py notifications --os test
```

`notifications --os status` queries the installed helper and prints JSON. The `authorization` field is numeric (2 means authorised). Pending and delivered counts cover all messages for this sender, but the returned lists are size-limited. Check `truncated` and redact message bodies before sharing the output. If the helper is missing, use `--os authorize` to prepare it. Use `--os test` to prepare it and schedule a test notification.

Under System Settings → Notifications → **Desktop-Keeper**, choose appearance and sound. The helper adds the default sound only when macOS reports sound enabled. Focus or notification settings can hide a scheduled message. A successful launch proves only launch; a matching native scheduling reply proves acceptance for scheduling, not visibility. Delivery failures remain nonfatal and do not interrupt layout protection.

Request/reply files live under `~/Library/Application Support/Desktop-Keeper/notifications/requests/`, with private directories and files. A unique UUID identifies each request; the caller removes only its own request and reply. Native operations have bounded deadlines and the app exits after replying. Abrupt termination can leave private request files. The helper never accepts arbitrary reply paths.

## Options

Common timing options for `setup`, `start`, `restart`, and `watch`:

```sh
./Desktop-Keeper.py setup --interval 5 --restore-delay 2 --save-delay 8
```

| Option | Default | Purpose |
| --- | --- | --- |
| `--interval SECONDS` | `5` | How often Desktop-Keeper checks the display setup; must be finite and greater than 0 |
| `--restore-delay SECONDS` | `2` | Minimum wait after a display change before restoring icons, overlapping the display stabilisation period; must be finite and 0 or greater |
| `--save-delay SECONDS` | `8` | How long a restored known layout must remain verified, or a later change must remain stable, before autosave; a new setup must remain stable for at least this delay or one check interval, whichever is longer; must be finite and 0 or greater |

`setup`, `start`, and `restart` preserve each omitted timing from the installed LaunchAgent, including when invoked through the text menu. On first installation, omitted options use the defaults above. For example, `restart --interval 10` changes the interval while preserving both installed delays. Foreground `watch` uses the defaults for omitted options independently of the LaunchAgent.

If the installed plist is readable but its timing arguments are missing or invalid, inspect it with `doctor` or supply all three timings. For example, `./Desktop-Keeper.py restart --interval 5 --restore-delay 2 --save-delay 8` restores the defaults. A permission, ownership or unsafe-path error must be resolved before the helper can use the configuration.

Other options:

| Command | Option | Purpose |
| --- | --- | --- |
| `setup`, `save` | `--label "Name"` | Give the current display setup a human-readable name |
| `delete` | `--current` | Delete the saved layout for the current display setup |
| `delete` | `--fingerprint ID` | Delete one saved layout by fingerprint |
| `delete` | `--yes` | Confirm deletion without an interactive prompt; required for non-interactive use |
| `restore` | `--fingerprint ID` | Restore a saved layout by fingerprint instead of the current display setup |
| `restore` | `--dry-run` | Show what would be restored without moving icons |
| `log` | `--errors`, `--activity` | Choose error log output, activity log output, or both |
| `log` | `--lines N` | Number of recent log lines to show; must be greater than 0 |
| `log` | `--paths` | Print the labelled paths of both active logs |
| `log` | `--clear` | Clear selected logs; with no log selection, clears both logs |
| `log` | `--rotate` | Archive the selected logs after stopping the helper; defaults to both logs |
| `notifications` | `LEVEL` | Set `off`, `errors`, `important`, or `all`; omit `LEVEL` to show the current setting |
| `notifications` | `--event EVENT [--mode on\|off\|default]` | Inspect or change one of the six notification events |
| `notifications` | `--os authorize\|status\|test` | Prepare and authorize, inspect macOS state, or send a harmless test |
| any command | `-h`, `--help` | Show command help |

## Files

| Purpose | Path |
| --- | --- |
| Saved layouts | `~/Library/Application Support/Desktop-Keeper/layouts.json` |
| Notification settings | `~/Library/Application Support/Desktop-Keeper/settings.json` |
| Native notification app | `~/Applications/Desktop-Keeper.app` |
| Native ownership receipt | `~/Library/Application Support/Desktop-Keeper/notifications/helper-receipt.json` |
| Native build/cache/request data | `~/Library/Application Support/Desktop-Keeper/notifications/` |
| Runtime used by the LaunchAgent | The absolute script path supplied to `setup`, `start`, or `restart` |
| LaunchAgent | `~/Library/LaunchAgents/Desktop-Keeper.plist` |
| Activity log | `~/Library/Application Support/Desktop-Keeper/watch.log` |
| Error log | `~/Library/Application Support/Desktop-Keeper/watch.err.log` |

The LaunchAgent needs the script at its configured path whenever it starts. To move it, copy it to a trusted new location, run `restart` from that copy, and check `status` before removing the old file.

## Update The Helper

1. Run `./Desktop-Keeper.py status` from the existing folder and note any custom timings.
2. Download and unpack the new release into a separate trusted folder, for example `~/Desktop-Keeper-new`, keeping the existing folder until you have checked the update. In Terminal, run `cd ~/Desktop-Keeper-new` followed by `chmod +x Desktop-Keeper.py`.
3. Run `python3 Desktop-Keeper.py restart` to configure and start the updated script.
4. Run `python3 Desktop-Keeper.py status` from the new folder. Check that the agent is running and `Installed helper` is `current`.

### Earlier prerelease installations

Fingerprints no longer have the `v1-` prefix. Existing prefixed profiles and deletion markers are recognised and are saved without the prefix on the next Store update. Run `restart` after updating the script before using layout-changing commands so the background helper uses the same fingerprint format. If both forms conflict, Desktop-Keeper stops rather than choosing one.

An older installation may still contain a private runtime copy; retain it until the new helper has started successfully and the old LaunchAgent configuration can be recovered.

## Back Up And Restore Saved Layouts

The layout file contains all saved profiles and deleted-setup markers. It may reveal desktop item names and display details, so keep its backup private. If you started a separate `watch` in a terminal, stop it with Control-C and leave it stopped throughout the backup or restore. The `stop` command below stops only the background helper. Then create a new backup folder and copy and compare the file:

```sh
./Desktop-Keeper.py stop &&
backup_dir=$(mktemp -d "$HOME/Desktop-Keeper-backup.XXXXXX") &&
(umask 077 && cat "$HOME/Library/Application Support/Desktop-Keeper/layouts.json" > "$backup_dir/layouts.json") &&
cmp "$HOME/Library/Application Support/Desktop-Keeper/layouts.json" "$backup_dir/layouts.json" &&
printf 'Backup: %s\n' "$backup_dir/layouts.json"
```

Keep the printed path. The comparison verifies that the backup contains the same bytes as the source. If a command fails, keep monitoring stopped and resolve the error. After a backup, resume whichever watcher you were using: `restart` for the installed LaunchAgent or `watch` for a foreground session.

Before restoring a backup, follow the steps above to make and verify a separate backup of the current `layouts.json`; keep the background helper and any separate `watch` processes stopped. If the file is confirmed absent, for example after uninstalling, there is no current layout file to back up and you can proceed. If it exists but cannot be read or copied, resolve that problem first. Replace `/path/to/backup/layouts.json` below with the backup you want to restore. This replaces the current saved profiles and deleted-setup markers; it does not move icons by itself. The copy is prepared and compared in the same folder before it replaces the current file.

```sh
./Desktop-Keeper.py stop &&
restore_tmp=$(mktemp "$HOME/Library/Application Support/Desktop-Keeper/.layouts-restore.XXXXXX") &&
cat "/path/to/backup/layouts.json" > "$restore_tmp" &&
cmp "/path/to/backup/layouts.json" "$restore_tmp" &&
mv -f "$restore_tmp" "$HOME/Library/Application Support/Desktop-Keeper/layouts.json" &&
./Desktop-Keeper.py list
```

If a command fails, keep monitoring stopped. A temporary `.layouts-restore.*` file may remain. If replacement succeeded but `list` rejects the restored file, use the separate backup of the previous Store if one existed. Otherwise obtain a valid backup before resuming. Check the profiles and visible desktop before starting the watcher again, since it restores a matching layout on startup.

## Uninstall

**Stop any foreground `watch` with Control-C and [back up any layouts you want to keep](#back-up-and-restore-saved-layouts) before uninstalling.** The CLI command below proceeds immediately. The text menu asks you to type `uninstall`. Both stop the LaunchAgent and remove the verified notification app, its receipt, the LaunchAgent plist and the entire private state folder, including saved layouts, settings and logs. The downloaded script stays in place.

```sh
./Desktop-Keeper.py uninstall
```

If native ownership or cleanup cannot be verified, uninstall reports the problem after stopping the watcher and retains saved layouts, settings and the LaunchAgent file. An unrelated same-name app is never removed. Resolve the reported problem before retrying. Missing native helpers are allowed. macOS may retain an inactive Desktop-Keeper row in Notification settings; uninstall does not reset shared Notification Centre data.

Delete the downloaded project folder separately if you no longer need it.
