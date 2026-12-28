# Version 5: anyone can install it and understand it

**Direction approved by the owner on 2026-12-26.** The look of the first five minutes is a mockup awaiting their pick: https://claude.ai/artifact/Lnj46swiU9YeppCCL9Fkxd

## Why

The app has gained a lot since 4.0, but few people have it. Windows' Smart App Control blocked it on a tester's PC, and the first run asks a new person to read about folders before they have seen what the app does.

## Goals

1. **Install:** people get the app from the Microsoft Store, which signs it for free and installs its updates.
2. **First five minutes:** a new person sees where their own files would go, agrees before anything moves, knows how to put it all back, and sees one real download get sorted.
3. **Proof:** two or three people install and use it while the owner watches without helping. Only what trips them up is fixed. Then it is called 5.0.0.

## Not goals

- No feature is removed and none is added outside the first run. The three tabs and the layered rules stay. The one-window redesign was declined on 2026-12-23.
- No paid signing. The normal installer stays available on GitHub.

## It would be a failure if

- any file moves before the person agrees, or
- a Store copy sends people to GitHub for an update it can't install.

## Approaches

| Way | Trade-off |
| --- | --- |
| **Store first, then the first run, then people trying it (picked)** | The Store account and review have waiting time, so starting there wastes none. |
| First run first | Nicer sooner, but testers with Smart App Control still can't open it. |
| Paid certificate for the normal installer | Fastest route past the block, but it costs money every month and the owner declined it. |

## The first run

- **One screen, the person's own files.** The welcome lists the folders their loose files would go to, with counts and two example names. Buttons: *Move my N files*, *Leave them, only sort new downloads*, *See or change every file* (today's Tidy review). *Use a different folder* stays.
- **After moving:** a page in the Folders tab says what happened, with *Open my Downloads* and *Put them all back*, and invites them to download something.
- **First real download:** the same page shows where it went and why, with *Show it*, *Wrong folder? Pick another* and *Undo*. *Got it* closes it for good.
- Files already in Downloads stay put, also after a restart, until the person moves them.
- With no loose files the welcome says Downloads is already tidy and offers *Start sorting*.
- The Chrome helper is no longer offered in the welcome; it stays in Settings.

## Known risk: a permission Microsoft must approve

The package asks for `unvirtualizedResources`, so Chrome, Explorer and the Claude app can see the app's settings and registry entries. Microsoft's documentation says this permission is meant for certain games and similar cases, and approval happens during the Store review. If they refuse, we make a Store edition without the Chrome helper, the right-click menu and the Claude connection, and use the package's own "start at sign-in". That is only built if they refuse.

## Left to the builder

Widget structure, wording details within the plain-words rules, and animation.
