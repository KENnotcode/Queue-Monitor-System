# Queue Monitoring System

A two-window desktop queue manager for Windows, macOS, and Linux. The admin panel and display board run in one process by default and share a local SQLite database. The client board features a service-center header, a large current-customer panel, live queue summaries, recent calls, waiting customer IDs with a total-in-line count, and a clock. When the queue is too long to fit, it shows the visible IDs followed by a `+N more` indicator. It can also run separately and polls the same database every 500 ms. Customer names are not collected, so the display uses generated customer IDs.

## Project structure

```text
python/
├── main.py
├── display.py
├── config.py
├── theme.py
├── database.py
├── requirements.txt
├── services/
│   ├── __init__.py
│   └── queue_service.py
├── ui/
│   ├── __init__.py
│   ├── admin_window.py
│   ├── components.py
│   └── login_dialog.py
└── tests/
    └── test_queue_service.py
```

## Install and run

Use Python 3.11 or newer. From this folder, install the dependencies and start both windows:

```powershell
python -m pip install -r requirements.txt
python main.py
```

The display opens before the admin login so it is ready to move to a TV. The database is created automatically at `data/queue_system.sqlite3`; the first run creates six idle stalls. When upgrading an existing database, customers in stalls 7–12 are moved to the waiting list before those stalls are removed.

Default admin login:

- Username: `admin`
- Password: `admin123`

The password is stored as a salted PBKDF2 hash in the local database. The default credentials are intended for a trusted local workstation; this minimal login is not designed for network exposure.

## Use the two windows

1. Sign in to the Queue Control Panel.
2. Click **Add Customer (Auto ID)** to generate the next available ID (`C001`–`C999`) and place it in the Waiting List. Numbering restarts at `C001` after the final customer is removed from all queue locations. Use **Reset Queue** in the top bar to clear all stalls, Waiting, and Missed Numbers and restart numbering immediately.
3. Select one of the six stall tiles, check one or more customers in the Waiting list, then click **Call selected**. The selected customers join any customers already being served at that stall. A row's **Call** button adds just that customer; **Call next customer** calls the next person when no rows are selected. Press **Space** to call the next customer or selected group, or **R** to recall the selected stall.
4. The selected stall is highlighted on the display. **Recall** repeats the call; **Mark Missed** moves its customer to Missed Numbers and clears the stall.
5. To return a missed customer to service, select the destination stall and choose **Recall** beside the customer. If that stall is occupied, confirm that its current customer should return to the waiting list.
6. **Clear Stall** and **Remove** ask for confirmation. Replaced customers are placed at the end of the waiting list instead of being discarded.
7. Change the display heading or enable call sound in the Live Display Preview settings. Sound is off by default. Windows plays a short chime; installing `pyttsx3` enables speech announcements where a compatible system voice is available:

   ```powershell
   python -m pip install pyttsx3
   ```

### Put the display on a second monitor

Drag the Queue Display Board window to the TV or second monitor, then maximize it. Press **F11** to toggle fullscreen and **Esc** to leave fullscreen. The layout and type scale with the window size.

To run only the board in another process, use:

```powershell
python display.py
```

Both processes use the same SQLite file. The separately launched board refreshes from it every 500 ms. For separate computers, use a networked service rather than sharing a SQLite file over a network drive.

## Tests

Run the queue service tests from this folder:

```powershell
python -m pytest
```

The service tests use temporary SQLite databases and do not touch the live queue data.

## Build a Windows executable

Install PyInstaller, then build each entry point from this folder:

```powershell
python -m pip install pyinstaller
pyinstaller --noconfirm --windowed --collect-all customtkinter --name QueueControlPanel main.py
pyinstaller --noconfirm --windowed --collect-all customtkinter --name QueueDisplay display.py
```

Executables are written under `dist/`. Keep the generated `data/queue_system.sqlite3` beside the executable (or in the app's writable project directory) so the state persists. Run the admin and display executables on the same computer to share the local database.

## Possible future improvements

- LAN or multi-PC operation through a small authenticated socket service.
- A ticket kiosk for issuing customer IDs.
- Reports for service volume and waiting times.
