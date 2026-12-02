# Native Notifications

Desktop-Keeper uses a small native macOS app to send notifications under the name **Desktop-Keeper**. The Python script and LaunchAgent continue to protect layouts; the native app handles notification permission and delivery only.

## Source And First Build

The Swift source is embedded in `Desktop-Keeper.py`. The repository contains no prebuilt `.app`, and the script needs no sibling source files or build scripts. This keeps a downloaded script or a Home-directory copy independently usable.

Desktop-Keeper builds the app on first use and rebuilds it when the embedded source, app metadata, protocol or architecture changes. Building requires installed Apple Command Line Tools. The script uses Apple frameworks and signs the app locally with an ad-hoc signature.

## Installation Location

The installed app is `~/Applications/Desktop-Keeper.app`. Here, `~` means your home directory. This is the per-user Applications folder, separate from the shared `/Applications` folder. In Finder, choose **Go → Go to Folder…** (`Command-Shift-G`) and enter `~/Applications`.

The app is an installed build artefact, so it lives outside the project checkout. Its bundle identity is `io.github.macsteini.desktopkeeper.notifications`; its visible name in System Settings → Notifications is **Desktop-Keeper**.

## Enable And Check

From the directory containing your script:

```sh
./Desktop-Keeper.py notifications important
./Desktop-Keeper.py notifications --os status
./Desktop-Keeper.py notifications --os test
```

The first command saves the event choice, prepares the app when needed, and asks for macOS permission if undecided. If preparation or permission fails, the command explains why and leaves the CLI event choice saved. `status` inspects the existing app without building or requesting permission. `test` prepares the app when needed and sends a harmless notification without changing a layout. You can also prepare permission explicitly with `notifications --os authorize`.

Choose appearance and sound in System Settings → Notifications → **Desktop-Keeper**. Event selection belongs to the CLI; presentation, sound and Focus belong to macOS. A successful scheduling reply does not prove that macOS displayed a banner. See [notification troubleshooting](TROUBLESHOOTING.md#notifications-do-not-appear "Troubleshoot notifications") if a message does not appear.

## Routine Use And Updates

| Action | Build, install or request permission? |
| --- | --- |
| Open the CLI, show event settings, or run `--os status` | No |
| Choose `off` or disable an event | No |
| Run plain `setup`, `start` or `restart` | No; existing notification settings are preserved |
| Watcher sends a notification | No |
| Enable an event directly or by restoring its preset, choose a non-off preset, authorise notifications or send a test | Prepare the helper if needed and ask permission if undecided |

You do not need to launch the app manually after changing events through the CLI. The watcher reads event choices for subsequent events and launches the short-lived native helper when needed. The helper exits after replying. Opening the app manually or clicking a notification performs no layout action and starts no watcher.

An unchanged native build is reused after ownership and signature checks. A change to embedded source, native metadata, protocol or architecture triggers a rebuild at the next explicit preparation. Replacing the Python script alone does not rebuild the app during ordinary watcher delivery. See [event presets and overrides](USAGE.md#notifications "Configure notification events") for event selection.

## Private State And Removal

Event choices are stored in `~/Library/Application Support/Desktop-Keeper/settings.json`. Native ownership receipts, request/reply files and build/cache data live in its `notifications/` directory. macOS manages notification permission separately.

Before replacing or removing the app, Desktop-Keeper checks its receipt, ownership, bundle contents, POSIX write permissions and signature. If a same-name app fails verification, leave it in place and inspect the reported reason.

An update keeps the previous app until the new one passes its status check. If the update fails, Desktop-Keeper attempts to restore the previous app and receipt. If it reports incomplete recovery, keep the recovery files at the path in the error. If only old-copy cleanup fails after a successful status check, the new app remains installed.

Choosing `off` keeps the installed app and macOS permission. Full `uninstall` removes the verified owned app **and saved layouts, settings and logs**; it is not a notification-only reset. Read [uninstall instructions](USAGE.md#uninstall "Uninstall Desktop-Keeper") before using it. macOS may retain an inactive sender entry after removal.
