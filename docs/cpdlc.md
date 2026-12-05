# Datalink (CPDLC) with the Zibo 737 and the ToLiss Airbus

Pro ATC's controllers can answer you by text on the aircraft's own datalink screens: the departure clearance, climbs, descents, directs and weather deviations, and, once you are logged on, the levels and hand-offs the centre gives you. It all runs on your computer. There is no account, and nothing is sent to a network.

**On trial.** Neither aircraft has been flown with Pro ATC yet. The menu names below follow the usual Boeing and Airbus layouts; if a page is named differently in your version of the aircraft, look for the closest one. If something does not work, use "Report a problem" in Pro ATC and send the report.

## What goes by text, and what stays on the radio

| By text | Still by voice |
| --- | --- |
| Departure clearance (on the ground) | Push and start, taxi, take-off and landing clearances |
| Climb, descent, direct to a fix, weather deviation, back on route | Headings, speeds, approach and vectors |
| WILCO and UNABLE to what the centre writes | Traffic and alerts |
| Level changes and hand-offs from the centre, while you are logged on | Ground, tower and approach controllers |
| METAR and ATIS for an airport | |

## 1. Switch it on

1. Open **Settings** in Pro ATC and find **Datalink (CPDLC)**.
2. Switch on **Controllers by text**.
3. Press **Connect** for your aircraft (below). Once X-Plane has a flight loaded, the same section shows the **code to log on to**.

You only connect an aircraft once: it stays connected until you press **Disconnect**.

## 2. Connect your aircraft

### Zibo 737

The Zibo sends its datalink messages through a small X-Plane script. Pro ATC installs its own script for this.

1. Install the free **XPPython3** plugin in X-Plane, if you don't have it.
2. In Pro ATC's settings, press **Connect** next to **Zibo 737**. If you use the **HoppieBridge** script for the real Hoppie network, it is set aside, and put back when you press Disconnect.
3. **Restart X-Plane**, so that the script is loaded.

The setting shows "Connected to Pro ATC by its script in X-Plane" when the script is in place. If it says the script is from another version of Pro ATC, or that HoppieBridge was installed again, press Connect again.

### ToLiss Airbus (A319, A320, A321, A340): Windows only

The ToLiss only knows the address of Hoppie's server, and asks it securely (https). When you press Connect, Pro ATC:

- adds a marked line to Windows' hosts file that leads that address to your computer, and
- makes a certificate for Hoppie's name on your computer and tells Windows to trust it, so that the ToLiss accepts Pro ATC's answers. The certificate is made for Hoppie's name only and cannot be used for any other website. Windows lists it as "Pro ATC datalink, this computer only".

Steps:

1. In Pro ATC's settings, press **Connect** next to **ToLiss Airbus**. Windows asks for an administrator's permission: say yes.
2. In the aircraft's settings (the **ISCS**, from X-Plane's **Plugins** menu, then the ToLiss entry), open **Account IDs**. Leave **CPDLC network** on **HOPPIE** and enter **any code** under **Hoppie CPDLC logon**. Pro ATC does not check it.
3. On the MCDU's **INIT** page, the flight must have a **flight number** and **FROM/TO** (loading your SimBrief plan fills them in). Without them, the ATC pages show **NOTIFICATION UNAVAILABLE**.

Keep in mind:

- Until you press **Disconnect**, no program on your computer reaches the real Hoppie network, even with Pro ATC closed. Press Disconnect if you want to fly on the real network, and **before you uninstall Pro ATC**. Disconnect also removes the certificate.
- If you connected the ToLiss with Pro ATC 0.35, the setting asks you to **connect again**: that version had no certificate, so the ToLiss was never answered.

## 3. Fly with it

### Log on

1. Load your flight in X-Plane. Pro ATC's settings show the code to log on to: on the ground, the **airport** (for example `EGLL`) and the **centre** above it; in the air, the **centre** (for example `EGTT`). In the United States, departure clearances go to **`KUSA`**.
2. In the aircraft:
   - **Zibo 737:** press **ATC** on the CDU, open **LOGON/STATUS**, enter the code at **LOGON TO**, check the flight number, and **SEND**.
   - **ToLiss:** press **ATC COMM** on the MCDU (or open the **ATC MENU**), go to **CONNECTION**, then **NOTIFICATION**. Type the code, press the key beside the **ATC CENTER** boxes to enter it, then **NOTIFY**.
3. The aircraft shows **LOGON ACCEPTED** (or the connection becomes active), and Pro ATC's settings show **Logged on to** the code.

**LOGON REJECTED** means that controller does not cover where you are. Pro ATC's window says which code to use.

### Ask for your departure clearance

On the ground, logged on to the airport (or `KUSA` in the United States):

- **Zibo 737:** the departure clearance request in the ACARS or ATC pages (**PDC** or **DEPARTURE CLEARANCE**).
- **ToLiss:** **ATC MENU**, **DEPART REQ**: fill in the page and **SEND**.

The clearance comes back as text: the destination, runway, initial level, squawk and ATIS letter, the same as by voice. If it arrives as a CPDLC message, answer **WILCO**; a printed (telex) clearance needs no answer. For push, taxi and take-off, use the radio as usual.

### In the air: requests

Logged on to the centre:

- **Climb or descent:** a vertical request (Zibo: **ATC**, **ALTITUDE** request; ToLiss: **VERT REQ**), for example `CLIMB TO FL350`.
- **Direct to a fix:** a route request (Zibo: **ROUTE** request; ToLiss: **LAT REQ**, **DIR TO**).
- **Weather deviation:** left or right (ToLiss: **LAT REQ**, **WX DEV**), and **BACK ON ROUTE** when you are clear.

The centre answers as it would on the radio: a clearance, "expect", or "unable".

### Answer the controller

When the centre writes to you (a new level or a hand-off), the message appears on the aircraft's screen: the CDU on the Zibo, the DCDU on the ToLiss. Answer **WILCO** if you will do it, or **UNABLE** if you can't. A hand-off by text still means you tune the new frequency and check in by voice: only the centre uses datalink.

### Weather

An ACARS weather request for an airport's **METAR** or **ATIS** is answered from X-Plane's own weather, the same as the ATIS you hear.

### Log off

Log off in the aircraft (Zibo: **LOGON/STATUS**; ToLiss: **CONNECTION**, **DISCONNECT**) or simply end the flight. An aircraft that has been silent for four minutes is treated as gone.

## Messages you may see

| Message | What it means |
| --- | --- |
| LOGON REJECTED | That controller does not cover where you are. Log on to the code shown in Pro ATC's settings. |
| SERVICE UNAVAILABLE | You wrote to a controller you are not logged on to, or X-Plane is not connected to Pro ATC. |
| MESSAGE NOT SUPPORTED BY THIS ATC UNIT | Pro ATC does not handle that request by text. Ask on the radio. |
| NOTIFICATION UNAVAILABLE (ToLiss) | The ToLiss's datalink is not working: enter a code under Hoppie CPDLC logon in the ISCS (Account IDs), and a flight number and FROM/TO on the INIT page. |
| "No aircraft has connected yet" (Pro ATC's settings) | The aircraft has not reached Pro ATC. Zibo: check XPPython3 is installed and X-Plane was restarted after Connect. ToLiss: check the setting says Connected, and that a Hoppie logon code is entered in the ISCS. |
| "asked securely and could not be answered" (Pro ATC's settings) | The ToLiss did not accept Pro ATC's certificate. Press Connect again; if it keeps happening, use "Report a problem". |

## Switch it off

Switch off **Controllers by text** to stop the controllers writing. To leave the aircraft as they were, press **Disconnect** for each one: the Zibo's script is removed and HoppieBridge put back; the line in the hosts file and the certificate are removed (Windows asks for permission again).
