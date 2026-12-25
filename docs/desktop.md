# OOTP Dominator desktop

Dominator opens in its own window and stores each league locally. Packaged
downloads include Python. OOTP is only needed on the computer producing the
exports; a second computer can display a synchronized league without OOTP.

## Install

- **Mac:** unzip the matching Apple Silicon or Intel download, then drag
  `OOTP Dominator.app` into Applications.
- **Windows:** unzip the complete download into a folder and launch
  `OOTP Dominator.exe`. Keep its supporting files and `Dominator Worker.exe`
  together. Windows uses Microsoft's WebView2 Runtime; install it from
  [Microsoft](https://developer.microsoft.com/en-us/microsoft-edge/webview2/)
  if it is not already present. The Windows GUI includes its own runtime and
  unpacks it locally on launch; keep the console worker and its supporting
  files beside the GUI executable. If an older ZIP reports
  `Failed to resolve Python.Runtime.Loader.Initialize`, Windows may have
  marked its extracted .NET assemblies as Internet downloads. Use the new
  build instead. If you trust the original ZIP, you can also use its
  Properties → Unblock before extracting it again.

These initial builds are unsigned and are not notarized. macOS may require
approval in System Settings → Privacy & Security after the first launch;
Windows may show its unsigned-app confirmation. Signing and notarization
require the distributor's platform credentials.

Use **Desktop & Sync** to import an existing `data/<league>` folder or a
`.dominator` backup. Import copies the database and configuration, leaving
the original untouched. Import refuses to overwrite an existing league.
Choose an OOTP export folder on the primary computer to enable automatic
local imports. Existing StatsPlus setup and CSV uploads remain available.

## Automatic Mac-to-PC updates

The Mac is the primary computer. The PC receives a read-only local copy.
Both desktop apps must be running for updates to transfer; the PC retains
its last copy when the network share is unavailable.

1. Create a **Dominator Sync** folder on the Mac.
2. Enable System Settings → General → Sharing → File Sharing. Add that
   folder. In Options, enable SMB and your Mac account for Windows sharing.
   Give that account access; avoid sharing your entire home folder.
3. On Windows, open the Mac's network address in File Explorer and sign in
   using the Mac account. Optionally map the shared folder as a drive.
4. On the Mac, open **Desktop & Sync**, select the league, choose
   **Mac / primary — publish updates**, and select that folder.
5. After the first snapshot appears, open the PC app, select
   **PC / secondary — receive updates**, and select the same shared folder.
   Start with a clean PC league copy. Reopen the PC app when prompted.

See [Apple's SMB setup instructions](https://support.apple.com/guide/mac-help/share-mac-files-with-windows-users-mchlp1657/mac)
for the system sharing controls and the Mac's network address.

The Mac checks for changes every minute and publishes a complete snapshot
atomically. The PC checks every minute, validates it, and installs it into its
own local database. Expect roughly one to two minutes plus transfer time.
Pages reload after a new snapshot arrives. Make edits and refresh StatsPlus
on the Mac; the receiver blocks dashboard writes and runs no automatic ingest
or photo jobs. Turning receive mode on or off requires an app restart.

Use one dedicated shared folder per league and one publisher. Snapshots omit
StatsPlus credentials, machine-specific export paths and image caches. Their
contents are still private league data: restrict access to your own account.
An **Export portable backup** / **Import backup** handoff works without a
network share. A backup includes the database and league JSON configuration,
not the original CSV/HTML exports, reports or cached portraits.

## Data and updates

- macOS: `~/Library/Application Support/OOTP Dominator/data`
- Windows: `%LOCALAPPDATA%\OOTP Dominator\data`

Replacing the application does not replace saved leagues. The desktop server
listens only on loopback, chooses an available port, and requires a per-launch
session. It does not expose the dashboard over the network; only the selected
snapshot folder is shared. Close the app to stop its local server and jobs.

## Building downloads

Use Python 3.12+ in a dedicated environment:

```text
python -m pip install -r desktop/requirements.txt
python desktop/build.py
```

Build on each target OS; PyInstaller does not cross-compile Windows on macOS.
The build downloads the pinned public comparison-model source, bundles only
allowlisted source/frontend assets, and smoke-tests the bundled dashboard. Windows also extracts the finished
archive, simulates Internet download marks and opens the actual native window
to verify the Desktop & Sync page and dashboard loading indicator.
Runtime leagues, credentials, working reports and private checklist files are
excluded. Keep the included licenses when distributing the archive.

The **Build desktop downloads** GitHub Actions workflow builds Windows x64,
Mac Apple Silicon, and Mac Intel archives. It can be run manually or on a
version tag. Download its artifacts after the jobs pass. It does not publish
a GitHub release automatically. Output archives and checksums are written to
`output/desktop/downloads/`.
