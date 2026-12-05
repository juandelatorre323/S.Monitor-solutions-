# Xcode project

`SMonitor.xcodeproj` here is generated from `../project.yml` with [XcodeGen](https://github.com/yonaskolb/XcodeGen).
It opens the app's code in `../SMonitor/`. The TestFlight workflow doesn't use this copy: it generates its own
in `ios/` on every build.

**Before opening it,** generate `../SMonitor/Info.plist`, which isn't kept in git. Running XcodeGen does that.

**To regenerate after changing `project.yml`** (from the `ios` folder):

```bash
xcodegen generate --spec project.yml --project xcode
sed -i '' 's#INFOPLIST_FILE = SMonitor/Info.plist;#INFOPLIST_FILE = ../SMonitor/Info.plist;#' xcode/SMonitor.xcodeproj/project.pbxproj
```

The second line is needed because XcodeGen writes the Info.plist path relative to `ios/`, not to this folder.
