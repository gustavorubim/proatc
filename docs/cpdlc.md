# Datalink (CPDLC) with the ToLiss Airbus and the Zibo 737

Pro ATC's controllers can answer you by text on the aircraft's own datalink screens: the departure clearance, climbs, descents, directs and weather deviations, and, once you are logged on, the levels and hand-offs the centre gives you. It all runs on your computer. There is no account, and nothing is sent to a network.

**What has been tried.** The ToLiss has been flown with Pro ATC from Connect to the departure clearance: the steps for it below are the aircraft's own pages. Requests in the air and messages from the centre have not been tried with it yet. The Zibo has not been flown with Pro ATC yet: its menu names follow the usual Boeing layout, and may differ in your version. If something does not work, use "Report a problem" in Pro ATC and send the report: a message Pro ATC does not understand is kept in it.

## What goes by text, and what stays on the radio

| By text | Still by voice |
| --- | --- |
| Departure clearance (on the ground) | Push and start, taxi, take-off and landing clearances |
| Climb, descent, direct to a fix, weather deviation, back on route | Headings, speeds, approach and vectors |
| WILCO and UNABLE to what the centre writes | Traffic and alerts |
| Level changes and hand-offs from the centre, while you are logged on | Ground, tower and approach controllers |
| METAR and ATIS for an airport | |
| MAYDAY, PAN PAN and CANCEL EMERGENCY: answered as on the radio | |

## Switch it on in Pro ATC

1. Open **Settings** in Pro ATC and find **Datalink (CPDLC)**.
2. Switch on **Controllers by text**.
3. Press **Connect** for your aircraft (below).

You connect an aircraft once: it stays connected until you press **Disconnect**, even after Pro ATC or X-Plane restarts. Once X-Plane has a flight loaded, the same section shows the **code to log on to**, and later whom you are **logged on to**.

### The code to log on to

| Where you are | Code | Example |
| --- | --- | --- |
| On the ground, outside the United States | The airport, or the centre above it | `EGLL`, `EGTT` |
| On the ground in the United States | `KUSA` for the departure clearance | `KUSA` |
| In the air | The centre you are in | `EGTT`, `KZMA` |

Pro ATC's settings always show the right one for where you are. An airport with no controller (only a common frequency) has no code: there is nobody to give a clearance, and you take off as you would without one.

---

## ToLiss Airbus (A319, A320, A321, A340): Windows only

### Connect it (once)

The ToLiss only knows the address of Hoppie's server, and asks it securely (https). When you press Connect, Pro ATC:

- adds a marked line to Windows' hosts file that leads that address to your computer, and
- makes a certificate for Hoppie's name on your computer and tells Windows to trust it, so that the ToLiss accepts Pro ATC's answers. It is made for Hoppie's name only and cannot vouch for any other website. Windows lists it as "Pro ATC datalink, this computer only".

1. In Pro ATC's settings, press **Connect** next to **ToLiss Airbus**. Windows asks for an administrator's permission: say yes. The setting then reads "Connected to Pro ATC".
2. In X-Plane, open the ToLiss's settings (the **ISCS**): the **Plugins** menu at the top of the screen, then the ToLiss entry, then the ISCS. Go to **Account IDs**:
   - leave **CPDLC network** on **HOPPIE**,
   - under **Hoppie CPDLC logon**, enter **any code** (for example `PROATC`): Pro ATC does not check it,
   - press **RECHECK ID**. After a few seconds, more settings appear below it (auto execute ATC handover, ATIS source): the ToLiss has reached Pro ATC. If it stays on "CHECKING ID - PLEASE WAIT", see [When something does not work](#when-something-does-not-work).

### Before each flight

On the MCDU's **INIT** page, the flight needs a **FLT NBR** (your callsign) and **FROM/TO**. Loading your SimBrief plan fills both in. Without them, the ATC pages show **NOTIFICATION UNAVAILABLE**.

Load the same flight plan in Pro ATC too (SimBrief, or by hand).

### Log on (notify)

1. Press **ATC COMM** on the MCDU. The **ATC MENU** shows LAT REQ, VERT REQ, WHEN CAN WE, OTHER REQ, MSG RECORD, REPORTS and CONNECTION.
2. **CONNECTION**, then **NOTIFICATION**. ATC FLT NBR and FROM/TO show your flight.
3. Type the code (for example `KUSA`) and press the key beside the orange **ATC CENTER** boxes to put it in.
4. Press **NOTIFY**. The page shows, for example, "KUSA NOTIFIED 1916Z".
5. **CONNECTION STATUS** then shows **ACTIVE ATC: KUSA**, and Pro ATC's settings show **Logged on to KUSA**.

### Your departure clearance

1. **ATC MENU**, then **OTHER REQ**.
2. Press the key beside **CLEARANCE**.
3. **ATC REQ DISPL** (bottom right) puts the request on the **DCDU**, the small screen below the main displays.
4. On the DCDU, **SEND**. The ToLiss sends it as "REQUEST" with your origin and destination, for example `REQUEST EGLL-LFPG`.

Within a few seconds the clearance arrives on the DCDU with a chime, for example:

```
CLEARED TO LFPG AS FILED
RUNWAY 27R CLIMB TO 6000
DEPARTURE FREQUENCY 120.400 SQUAWK 4721
```

Press **WILCO** (bottom right of the DCDU): that is your readback. Set the squawk. Then push, start, taxi and take off by voice, as usual.

### In the air

Once you are handed to a centre on the radio, log on to it: **CONNECTION**, **NOTIFICATION**, the centre's code (Pro ATC's settings show it), **NOTIFY**. Then, from the **ATC MENU**:

- **Climb or descent:** **VERT REQ**, enter the level (for example `FL350`), **ATC REQ DISPL**, **SEND** on the DCDU.
- **Direct to a fix:** **LAT REQ**, **DIR TO** the fix, **ATC REQ DISPL**, **SEND**.
- **Weather deviation:** **LAT REQ**, **WX DEV** left or right; **BACK ON ROUTE** when you are clear.

The centre answers as it would on the radio: a clearance, "expect", or "unable". When the centre writes to you (a new level or a hand-off), the DCDU chimes: press **WILCO** if you will do it, or **UNABLE** if you can't. A hand-off by text still means you tune the new frequency and check in by voice.

### The DCDU and the message record

- The chime goes on until you deal with the message: **WILCO**, **UNABLE**, or **CLOSE** for one that needs no answer.
- **MSG-** and **MSG+** step through the messages, **PGE-** and **PGE+** through a long one.
- **ATC MENU**, **MSG RECORD** keeps every message sent and received, with its time.

### Log off

**CONNECTION**, **CONNECTION STATUS**, **ALL ATC DISCONNECT**; or simply end the flight. An aircraft that has been silent for four minutes is treated as gone: it is logged off, and the controllers speak to it on the radio again. Log on again if you want them to write.

---

## Zibo 737

Not flown with Pro ATC yet: the names below follow the usual Boeing layout.

### Connect it (once)

The Zibo sends its datalink messages through a small X-Plane script. Pro ATC installs its own script for this.

1. Install the free **XPPython3** plugin in X-Plane, if you don't have it.
2. In Pro ATC's settings, press **Connect** next to **Zibo 737**. If you use the **HoppieBridge** script for the real Hoppie network, it is set aside, and put back when you press Disconnect.
3. **Restart X-Plane**, so that the script is loaded.

The setting shows "Connected to Pro ATC by its script in X-Plane" when the script is in place. If it says the script is from another version of Pro ATC, or that HoppieBridge was installed again, press Connect again.

### Fly with it

- **Before the flight:** enter your flight number in the FMC (the **RTE** page's FLT NO), and load the same plan in Pro ATC.
- **Log on:** **ATC** on the CDU, **LOGON/STATUS**, enter the code at **LOGON TO**, check the flight number, **SEND**. The CDU shows the connection, and Pro ATC's settings show **Logged on to** the code.
- **Departure clearance:** the clearance request in the ACARS or ATC pages (**PDC** or **DEPARTURE CLEARANCE**). It comes back as text; a printed (telex) clearance needs no answer, a CPDLC one needs **WILCO**.
- **In the air:** **ATC**, then the **ALTITUDE** request for a climb or descent, the **ROUTE** request for a direct. Answer the centre's messages with **ACCEPT** (WILCO) or **REJECT** (UNABLE).
- **Log off:** **LOGON/STATUS**, **ATC COMM OFF**.

---

## Weather

An ACARS weather request for an airport's **METAR** or **ATIS** is answered from X-Plane's own weather, the same as the ATIS you hear.

## When something does not work

| What you see | What it means, and what to do |
| --- | --- |
| ToLiss ISCS: "CHECKING ID - PLEASE WAIT" that never ends | The ToLiss does not reach Pro ATC. Check Pro ATC is running, Controllers by text is on, and the ToLiss setting says Connected. If it says "connect again", press Connect. |
| NOTIFICATION UNAVAILABLE (ToLiss) | Enter a code under Hoppie CPDLC logon in the ISCS (Account IDs), and a flight number and FROM/TO on the INIT page. |
| The ATC CENTER boxes take no code (ToLiss) | The same as NOTIFICATION UNAVAILABLE. |
| LOGON REJECTED | That controller does not cover where you are. Log on to the code shown in Pro ATC's settings. |
| SERVICE UNAVAILABLE | You wrote to a controller you are not logged on to (for example after Pro ATC was restarted, or after the aircraft had not reached Pro ATC for four minutes: log on again), or X-Plane is not connected to Pro ATC. |
| SAY DESTINATION | Pro ATC has no flight plan and the request gave no destination: load your plan in Pro ATC and ask again. |
| MESSAGE NOT SUPPORTED BY THIS ATC UNIT | Pro ATC does not handle that request by text. Ask on the radio. The message is kept in Pro ATC's journal, so "Report a problem" shows what was asked. |
| "No aircraft has connected yet" (Pro ATC's settings) | The aircraft has not reached Pro ATC. Zibo: check XPPython3 is installed and X-Plane was restarted after Connect. ToLiss: check the setting says Connected, and that a Hoppie logon code is entered in the ISCS. |
| "Connected by an older Pro ATC… connect again" (ToLiss) | Connected with Pro ATC 0.35, which could not answer the ToLiss. Press Connect. |
| "asked securely and could not be answered" (Pro ATC's settings) | The ToLiss did not accept Pro ATC's certificate. Press Connect again; if it keeps happening, use "Report a problem". |

Pro ATC forgets who is logged on when it restarts, though the aircraft may still show the connection as active. Log on again after a restart.

## Switch it off, and before you uninstall

Switch off **Controllers by text** to stop the controllers writing.

To leave the aircraft as they were, press **Disconnect** for each one:

- **Zibo:** Pro ATC's script is removed and HoppieBridge put back. Restart X-Plane.
- **ToLiss:** the line in the hosts file and the certificate are removed (Windows asks for permission again). The real Hoppie network works again, and Windows trusts no certificate of Pro ATC's.

Press Disconnect **before you uninstall Pro ATC**, and whenever you want to fly on the real Hoppie network.
