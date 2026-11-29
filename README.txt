V18 INDICATOR TEST ONLY
1. Disconnect the heater and fan loads and keep existing relay inputs disconnected.
2. Upload server.py, index.html, vision.js to GitHub. Keep analytics.js and model weights unchanged. /health should show version 18.
3. Save main.py to the Pico via Thonny. Private Wi-Fi/device settings are retained; NEVER upload main.py to GitHub.
4. Connect separate LEDs: GP16 -> 330 ohm resistor -> LED anode; LED cathode -> GND. Repeat on GP17. Onboard LED also mirrors heating indicator. GP10 and GP2 are held OFF.
5. Open dashboard, hard refresh, start camera and enable model. The indicator test starts on valid camera readings, without ON/OFF commands. Reference data is uploaded for error only, never used to change indicator decision.
6. Control Timing Analytics remains unchanged; demo graph and CSV record virtual model decisions, not physical relay timing. Actual indicator transitions are printed in Thonny.
7. Restore V17 firmware and the previous web files for supervised real heating. Never use indicator firmware with load control.
