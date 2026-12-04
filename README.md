# SDCO Camera Link

Use your Android phone as a Wi-Fi camera for your computer. You see the phone's
live camera view on the desktop, click Capture (or press Space), and each photo
is saved straight into a folder you choose.

Copyrights: Arif SDCO SDC Bannu

---

## What's inside

| Folder | What it is |
|---|---|
| `desktop/` | Windows desktop app (Python). `build_exe.bat` turns it into **SDCO Camera Link.exe** |
| `android/` | Android companion app (Kotlin, CameraX, Jetpack Compose). Targets **Android 16 (API 36)** and runs on Android 8 and later |
| `.github/workflows/build.yml` | Builds the .exe and the .apk for you on GitHub, free |

## Getting the two apps built

**Option A: GitHub builds both (no tools needed on your PC)**
1. Create a free GitHub account and a new **private** repository.
2. Upload the contents of this folder, including the hidden `.github` folder.
3. Open the **Actions** tab and wait about 5–10 minutes for the green tick.
4. Open the run and download **SDCO-Camera-Link-Windows** (the .exe) and
   **SDCO-Camera-Link-Android** (the .apk).

**Option B: build on your own PC**
- *Desktop .exe:* install Python 3.12 from python.org (tick "Add python.exe to PATH"),
  then double-click `desktop\build_exe.bat`. The exe appears in `desktop\dist\`.
- *Android .apk:* open the `android` folder in Android Studio, let it sync, then
  choose **Build ▸ Generate App Bundles or APKs ▸ Build APK(s)**. You can also run `gradlew assembleRelease`.
  The APK appears in `android/app/build/outputs/apk/release/`.

## Installing the phone app
Copy the APK to the phone and open it. When asked, allow **Install unknown apps**
for your file manager or browser. When the app starts, allow camera access.

## Using it
1. Connect the phone and the PC to the **same Wi-Fi**. The PC can also join the phone's hotspot.
2. Open **Camera Link** on the phone. It shows its **IP address** and a **6-digit pairing code**.
3. On the PC, open **SDCO Camera Link**, click **Find Phones** (or type the IP),
   enter the code, then click **Connect**.
4. The phone's live view appears. To take a photo, click the round shutter or press **Space**.
   Photos are saved as `PREFIX_YYYYMMDD_HHMMSS.jpg` in your chosen folder.
5. Pressing the shutter **on the phone** also sends the photo to the PC folder.
   Photos taken while the PC is away wait on the phone (up to 40, while the app stays open).
   They are sent when the PC reconnects.
6. You can control the phone's flash and switch between front and back cameras from either device.

The desktop app remembers the folder, the prefix, the phone IP and the code.
**Generate New Code** on the phone disconnects any computer still using the old code.

## Troubleshooting
- **Find Phones finds nothing:** type the IP shown on the phone instead. Some routers
  block device-to-device traffic ("AP/client isolation"). If so, use the phone's
  hotspot, or turn on a router guest network that allows it.
- **Windows Firewall prompt:** click **Allow** (Private networks).
- **No live view / "Reconnecting…":** keep the phone app open with the screen on.
  Android pauses the camera when the app goes into the background.
- **Wrong pairing code:** make sure the code on the PC matches the one on the phone now.

## Technical notes
- Phone runs an HTTP server on port 8765 (next free port if busy) and answers UDP
  discovery on port 45454. Every request must carry the pairing code.
- Live view: MJPEG about 15 fps, 960 px. Captures: full-resolution JPEG from the phone camera, with EXIF orientation kept.
- The release APK is signed with the debug key so it installs straight away. Use your own
  keystore if you ever publish it on the Play Store.
