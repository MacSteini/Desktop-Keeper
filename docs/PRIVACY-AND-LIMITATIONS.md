# Desktop-Keeper Privacy And Limitations

[Back to the Desktop-Keeper README](../README.md "Back to the Desktop-Keeper README")

## Privacy

Desktop-Keeper has no network code and no third-party Python packages. It reads live icon positions through Finder, stores its own local layout data, and does not read or modify `.DS_Store` files.

Desktop-Keeper does not move, rename, or delete desktop files or folders. It changes only their visible Finder icon coordinates, does not read desktop file contents, and does not upload data.

It uses:

- `/usr/sbin/system_profiler` for display information
- `/usr/bin/osascript` for Finder desktop icon positions
- `/usr/bin/open` for the dedicated native notification app; Cocoa/UserNotifications for local notifications
- installed Apple Command Line Tools only when explicitly preparing or updating native notifications
- `/bin/launchctl` for the background LaunchAgent

It stores:

- display fingerprints
- basic display details such as display names, resolutions, and vendor/product identifiers when macOS reports them
- Finder’s desktop icon size and grid spacing for the saved display setup
- desktop item names
- desktop item X/Y positions
- labels and save timestamps
- the selected notification preset and individual occasion overrides
- a native-helper ownership receipt containing the user ID, app path, bundle ID and source/executable/plist hashes

Saved layouts, settings, logs and notification working files live under `~/Library/Application Support/Desktop-Keeper/`. The LaunchAgent plist lives under `~/Library/LaunchAgents/`. The native app lives at `~/Applications/Desktop-Keeper.app`. Installation preserves the permissions of existing parent folders and creates a missing `~/Applications` with mode `0700`. Notification requests, replies and the receipt use mode `0600`. Abrupt termination can leave private request files behind.

Desktop-Keeper opens layout, settings and log files without following a symbolic link at the filename. Before reading or truncating, it verifies that the open descriptor refers to a regular file owned by the current user with a single hard link. Opening an eligible file can tighten its mode to `0600`. The native notification bundle and its installation folder must also be protected against writes by other users. These checks use POSIX permissions and do not inspect macOS ACLs.

Deleting a profile records its fingerprint so the watcher leaves that display setup unmanaged until the next manual save. Uninstalling removes the LaunchAgent, private state and verified notification app. If native ownership or cleanup fails, Desktop-Keeper stops the watcher and retains its plist, saved layouts and settings. See [uninstall instructions](USAGE.md#uninstall "Uninstall Desktop-Keeper").

Enabled notifications may include the current display summary and desktop-item count. This information is submitted locally to macOS Notification Centre and may remain visible there according to the user’s macOS settings. Notification text does not include desktop item names, saved-layout fingerprints, raw error details, or file contents.

It does not store desktop file contents, passwords, browser data, cloud data, or network data.

## Limitations

A fingerprint combines the display details reported by macOS with Finder’s desktop icon size and grid spacing. It distinguishes resolution and the main display and ignores refresh rate. Rearranging screens can leave the fingerprint unchanged because it excludes their relative positions. Two arrangements with the same fingerprint share one saved layout.

Finder sorting and alignment settings can override free icon placement. Disable automatic sorting if restored icons move again.

For a recognised display fingerprint, the background helper keeps autosave disabled until the positions of items present in both the saved and current layouts remain verified for the configured autosave delay. A nonempty saved layout requires at least one shared item; an empty saved layout is verified only while the current desktop is also empty. Verification does not check positions for items present in only one layout. This start protection cannot identify an earlier layout if macOS reports an unrecognised fingerprint; Desktop-Keeper then saves the visible layout as the new baseline unless that display setup was explicitly deleted. If the desktop happens to appear unexpectedly right-aligned after sign-in or a macOS update, do not move icons until the intended layout is visible, because one movement can make the entire visible arrangement eligible for a later autosave. Apple documents Finder’s [icon alignment, sorting, and Stacks controls](https://support.apple.com/guide/mac-help/align-and-resize-items-in-icon-view-on-mac-mchlp2209/mac "Apple Finder icon-view settings"), but Desktop-Keeper does not assume that any particular macOS version or update causes this state.

The background helper depends on macOS Finder automation and file-access permissions. Terminal access does not guarantee that the LaunchAgent’s Python interpreter has the same access.

Notifications appear under **Desktop-Keeper**. macOS controls appearance, sound and Focus. A scheduling receipt confirms that macOS accepted the message. Opening the app or clicking a notification leaves the layout alone. Ordinary watcher delivery uses the installed app without building it or requesting permission.

The app’s receipt, executable/plist hashes and strict code-signature verification protect against overwriting or removing an unrelated app by mistake. They do not defend against another process running as the same user modifying both app and receipt. A notification failure does not change layout protection. Uninstall clears only the owned dedicated identity and does not reset shared Notification Centre data; an inactive Settings row may remain.
