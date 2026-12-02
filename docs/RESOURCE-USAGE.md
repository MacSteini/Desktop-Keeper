# Desktop-Keeper Resource Usage

[Back to the Desktop-Keeper README](../README.md "Back to the Desktop-Keeper README")

## Summary

During normal monitoring, Desktop-Keeper periodically uses macOS `system_profiler`, `defaults`, and `osascript` to check displays, Finder settings, and desktop positions. The Python process sleeps between checks. Resource use has not been measured for this release.

Increasing `--interval` reduces how often the helpers run, at the cost of slower display-change and icon-change detection. Run `status` to check the installed timings. For example, this sets a ten-second interval and preserves both installed delays:

```sh
./Desktop-Keeper.py restart --interval 10
```

Notifications default to `off`. A watcher with no enabled events does not launch the native sender. The explicit authorisation and test commands can prepare it independently of those settings. Desktop-Keeper reuses a verified matching build and uses a private module cache when compilation is needed.

Delivery attempts that reach the launch step use `/usr/bin/open` to start a short-lived native app. Repeated errors can be suppressed before launch. The native deadline is eight seconds for ordinary requests and 45 seconds for authorisation. The corresponding Python deadlines are ten and 50 seconds, including launch time. The app exits after replying. CPU, memory and energy use have not been measured for the native helper.
