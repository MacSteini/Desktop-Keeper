# Desktop-Keeper

[![GitHub Release](https://img.shields.io/github/v/release/macsteini/desktop-keeper?label=Release&color=blue)](https://github.com/MacSteini/Desktop-Keeper/releases/latest "GitHub Release")
[![Licence: MIT](https://img.shields.io/github/license/macsteini/desktop-keeper?label=Licence&color=blue)](LICENCE "MIT Licence")

Desktop-Keeper saves and restores Finder desktop icon positions for each display setup.

The background helper watches for display changes and saves stable icon positions locally. You can also save or restore a layout from Terminal.

## Requirements

- macOS with Finder
- Python 3.9 or later available as `python3`. Check with `python3 --version`. The test suite has been run with Python 3.9.6 and 3.15.2.
- Permission for Terminal or Python to automate Finder
- Optional notifications: installed Apple Command Line Tools for the first native-helper build. Notifications default to off and require no compiler while off. No paid developer account is needed.

## Quick Start

1. Put `Desktop-Keeper.py` in a folder called `Desktop-Keeper` in your home folder. If you have a source archive, unpack it first.
2. Keep the script at this location while the background helper uses it. The script and its parent folders must be owned by you or root and protected against writes by other users.
3. Arrange the desktop as you want it, then open Terminal and run:

```sh
cd ~/Desktop-Keeper
chmod +x Desktop-Keeper.py
./Desktop-Keeper.py setup
```

If the executable bit is not preserved, run `python3 Desktop-Keeper.py setup` instead. If Python 3 is missing, install Python 3.9 or later from [python.org](https://www.python.org/downloads/macos/ "python.org").

Allow Finder automation if macOS asks. `setup` saves the current layout, configures the LaunchAgent to use this script, and starts the background helper. It stops without replacing an existing layout or deletion marker for the current display setup.

## Daily Use

The helper identifies each setup by its displays, Finder icon size and grid spacing. When a setup becomes stable, it restores its saved layout or records a first layout. After verifying a restore, it saves subsequent icon changes once they stay stable for the autosave delay. See the [usage guide](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/USAGE.md "Usage guide") for the matching rules.

If the activity log says monitoring is paused after an icon change, check the visible arrangement before saving. The [troubleshooting guide](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/TROUBLESHOOTING.md "Troubleshooting") explains how to resume.

If the desktop unexpectedly appears right-aligned, leave the icons in place. Moving one can make the whole arrangement eligible for autosave. Use `list` and `restore --dry-run` to identify the intended profile before restoring it.

Default timings:

Setting|Default
-|-
Display check|every 5 seconds
Minimum restore delay, overlapping display stabilisation|2 seconds
Autosave delay after icon changes|8 stable seconds

Common commands:

Command|Purpose
-|-
`./Desktop-Keeper.py`|Open the optional text menu
`./Desktop-Keeper.py status`|Show the version, current layout, helper health and timing, and notification level
`./Desktop-Keeper.py doctor`|Check permissions, paths, saved layouts, and logs
`./Desktop-Keeper.py notifications important`|Enable important watcher notifications
`./Desktop-Keeper.py notifications --event startup --mode on`|Enable startup layout-check notifications
`./Desktop-Keeper.py save --label "Main setup"`|Save the current layout manually
`./Desktop-Keeper.py delete --current`|Delete the saved layout for the current display setup
`./Desktop-Keeper.py restore --dry-run`|Preview a restore without moving icons
`./Desktop-Keeper.py restart`|Update and restart the background helper
`./Desktop-Keeper.py uninstall`|Immediately delete saved layouts, settings and logs and remove the helper

Before uninstalling, stop any foreground `watch` with Control-C and [back up layouts you want to keep](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/USAGE.md "Usage and backup guide").

To rename a saved layout without saving or restoring icon positions, open the text menu, choose `Layouts` and then `Rename saved layout`, select a profile, and enter a name. Leave the name blank to cancel. Choose a name different from the automatic display summary.

After you delete a layout, Desktop-Keeper confirms that automatic saving is off for that display setup. Other setups remain managed. To turn automatic saving back on, use that setup and choose `Save current layout` or run `./Desktop-Keeper.py save`.

`start`, `restart`, and `setup` preserve each installed timing unless you explicitly change it. A first installation uses the defaults for omitted options; see [timing options](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/USAGE.md#options "Timing options").

## Notifications

See the [native notification guide](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/NOTIFICATIONS.md "Build, installation and operation of native notifications") for the local build, per-user installation folder, permissions and updates.

Notifications are off by default. Choose `Notifications` in the text menu or use:

```sh
./Desktop-Keeper.py notifications
./Desktop-Keeper.py notifications important
./Desktop-Keeper.py notifications --event startup --mode on
./Desktop-Keeper.py notifications --event autosave --mode off
```

The `important` preset sends watcher errors and verified restores. Choose `errors` for errors alone or `all` to include saves and display checks. An event override takes precedence over its preset. Choosing a preset clears all overrides.

The first time you enable an event, Desktop-Keeper prepares its sender at `~/Applications/Desktop-Keeper.app` and requests macOS permission if needed. The script contains the Swift source. Building or rebuilding the app requires installed Apple Command Line Tools. If permission is denied, your event choices remain saved.

Choose appearance and sound in System Settings → Notifications → **Desktop-Keeper**. Event changes take effect without restarting the watcher. Ordinary watcher delivery uses the installed app and never prompts for permission.

The Notifications menu also offers macOS permission status, authorization and a harmless test:

```sh
./Desktop-Keeper.py notifications --os status
./Desktop-Keeper.py notifications --os authorize
./Desktop-Keeper.py notifications --os test
```

A startup or display-change message means the watcher has begun checking. A restored-layout message means it has verified the positions. Focus and notification settings can hide a banner even after macOS accepts it for delivery.

For the full event list, permission checks and update behaviour, see [notification options](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/USAGE.md#notifications "Notifications").

## Resource Use

Resource use depends on the display setup and monitoring activity. See [resource usage](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/RESOURCE-USAGE.md "Resource usage") for details.

## Privacy And Limits

Desktop-Keeper stores display settings, desktop item names and icon coordinates on your Mac. Restoring a layout changes Finder icon positions only. The utility has no network client and uses the Python standard library.

See [privacy and limitations](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/PRIVACY-AND-LIMITATIONS.md "privacy and limitations") for the stored fields, local paths, Finder behaviour, and display-matching limits.

## Documentation

Choose the guide that matches what you want to do:

- [Usage and commands](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/USAGE.md "Usage and commands") explains setup behaviour, daily use, every command and option, file locations, and uninstall steps.
- [Troubleshooting](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/TROUBLESHOOTING.md "Troubleshooting") walks through diagnostics, logs, macOS permissions, missing Python, and icon-placement problems.
- [Privacy and limitations](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/PRIVACY-AND-LIMITATIONS.md "Privacy and limitations") describes the data stored locally, the files Desktop-Keeper changes, and known display-matching limits.
- [Resource usage](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/RESOURCE-USAGE.md "Resource usage") explains monitoring activity and the effect of the polling interval.
- [Possible future directions](https://github.com/MacSteini/Desktop-Keeper/blob/main/docs/FUTURE-DIRECTIONS.md "Possible future directions") outlines potential packaging ideas that are not current commitments.

The online documentation is maintained in the repository and is not included in release archives.

## Contributing

See the [contributor guide](https://github.com/MacSteini/Desktop-Keeper/blob/main/CONTRIBUTING.md "Contributor guide") for bug reports, local checks and pull requests.

## Licence

Desktop-Keeper is available under the [MIT Licence](LICENCE "MIT Licence").
