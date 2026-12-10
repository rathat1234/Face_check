Two_Face D3-G dashboard prototype
1. index.html can be opened directly on a PC for demo mode.
2. Copy this directory to D3-G. Run: HOST=0.0.0.0 python3 server.py
3. Open http://D3-G-IP:8080 on a trusted isolated LAN. Default bind is localhost.
4. Live mode reads /api/status every 2 seconds. The server reads status.json, rejecting data older than 15 seconds. These intervals are proposed, not measured.
5. watch.py should atomically write status.json (write a temporary file, then os.replace). See status.example.json for proposed schema. Put image results in captures/ and use unique filenames. Scores use 0–100, not 0–1. Set state to normal/risk/idle/fail; actual decision logic is not implemented. Null means unavailable. Never interpret detector confidence as stroke probability.
6. CSV exports browser-session events only. Real persistence, blink estimation, SMS delivery, clinical validation, authentication and retention controls are not implemented. Do not expose this server to the internet or use real patient images without appropriate safeguards.
