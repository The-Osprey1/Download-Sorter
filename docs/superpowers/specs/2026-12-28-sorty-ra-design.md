# Sorty Ra, one more secret character

**Asked for by the owner on 2026-12-28:** "add one more secret character. Sorty god of RA the sun god of Egypt." The picks below are Claude's, shown to the owner in the thread; none was decided by the owner.

## Why

Sorty's secrets are the playful side of the app. Each one is a hidden action that plays a short scene and unlocks a look in Settings › Customization. This adds a tenth look.

## Goals

- One new secret that is found the same way people already find the others, plays a scene, and unlocks a look called **Sorty Ra**.
- It touches no files and reads no clock.

## Not goals

- No new setting, no new theme, no change to the other secrets.

## It would be a failure if

- the secret went off by accident while someone types a file name such as `raw.png`, or
- the look could be worn before it is found.

## Approaches

| Way | Trade-off |
| --- | --- |
| **A phrase typed in the Folders search box (picked)** | Same as Snow Day and Sorty the Wise, so nothing new to learn or to test on Windows. A hint can point at it. |
| The two letters "ra" in the search box | Too easy to set off on the way to a file name. |
| Click Sorty at sunrise or at noon | Fits the sun, but depends on the clock like Night Owl, and most people would never see it. |

## The design

- **Secret:** `praise the sun` (also `hail ra`), any case, a closing "!" allowed (`sorty_skins._TESTER_WORDS`, secret id `ra`).
- **Look (`ui/motion.py`):** a red sun disk with a gold rim and a small gold cobra, the striped gold and blue headcloth (top in front, sides behind the folder), dark lines out from the eyes with the falcon's mark below, and a wide gold collar. At the party the crown replaces the sun disk and the collar stays.
- **Scene `ra` (`ui/sorty_scenes.py`, 4.5 s):** night over dunes, Sorty Ra rises, six file cards drop and stack three, two, one, the stack turns into a gold pyramid, and the sun comes up behind it to stand on its tip with turning rays. Line: "Praise the sun! Sorted for eternity."
- **Hint while locked:** "Greet the sun god of Egypt in the tester."
- **Version:** listed under Unreleased in the changelog until the owner says whether it ships in 5.0.0 or the next update.
