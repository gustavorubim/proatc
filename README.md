# Pro ATC: free AI voice ATC for X-Plane 12

[![CI](https://github.com/gustavorubim/proatc/actions/workflows/ci.yml/badge.svg)](https://github.com/gustavorubim/proatc/actions/workflows/ci.yml)

Talk to air traffic control in X-Plane 12 with your own voice. Pro ATC is a free, open-source app that plays every controller, from clearance to landing, IFR or VFR, at any airport in the sim.

## Download

| Your system | Download | First start |
|---|---|---|
| **Windows** 10 or 11 | [ProATC-windows-x64-setup.exe](https://github.com/gustavorubim/proatc/releases/latest/download/ProATC-windows-x64-setup.exe) | "More info", then "Run anyway" |
| **macOS** 12 or newer, Apple Silicon (M1 or newer) | [ProATC-mac-arm64.dmg](https://github.com/gustavorubim/proatc/releases/latest/download/ProATC-mac-arm64.dmg) | System Settings > Privacy & Security > "Open Anyway" |
| **Linux** x64 | [ProATC-linux-x86_64.AppImage](https://github.com/gustavorubim/proatc/releases/latest/download/ProATC-linux-x86_64.AppImage) | `sudo apt install libportaudio2`, then `chmod +x` and run |

These links always give the newest version. [All releases](https://github.com/gustavorubim/proatc/releases) · [Installing on each system](docs/install.md)

![Pro ATC window, in the Panels layout](docs/screenshot.png)

## See it in use

| Overview: 3 minutes, an 18 MB download | Tutorial: 17 minutes, a 60 MB download |
|---|---|
| [![Pro ATC: talk to air traffic control in X-Plane 12](docs/videos/pro-atc-overview.jpg)](docs/videos/pro-atc-overview.mp4?raw=true) | [![Pro ATC: the complete guide](docs/videos/pro-atc-tutorial.jpg)](docs/videos/pro-atc-tutorial.mp4?raw=true) |

The tutorial goes from installing the app through a complete flight to every feature around it. [Chapters and subtitles](docs/videos/README.md).

## What you get

- **Two layouts.** "Panels", above, or "Flight strip": your flight as a controller's strip across the top and your controllers down the side. Choose in Settings. [See it](#two-layouts).
- **A radio bar.** A small window above the sim with only the radio and a button for each call. Ctrl+Shift+B changes between it and the full window. [See it](#the-radio-bar).
- **Hotkeys you record.** Put any radio call on a key, a key combination or a joystick button by pressing it. They work while you fly, and each button shows its key.
- **Real ATC, not a script.** Controllers use the sim's real frequencies, taxiways, SIDs, STARs, approaches and airspace. Nothing is made up.
- **Arrivals paced like real ones.** Approach slows you down where real airliners slow down, measured on 48,400 real arrivals: nothing below 250 knots while you are still high, 220 or 210 on the way round, 180 near final. No two arrivals are slowed at exactly the same mile. Your final is as long as the traffic makes it: about 9 miles when nobody else is landing, 12 behind three others, measured on 20,370 real arrivals. Approach leaves you on the arrival you filed for as long as it takes you where it would. You can ask for normal speed or for a short approach, and a centre may give you a shortcut. [How it works](docs/how-it-works.md).
- **Airport map.** Your taxi route is highlighted on a map of the airport, with the runway to hold short of.
- **Speak, click or type.** Every call you can make is also a button, so you never get stuck.
- **Help when you need it.** "What do I say?" gives you the next call, "Phraseology" turns what you type in your own words into the proper call, and a copilot can do the radio for you, switched on and off with one button.
- **Real-world traffic.** The real aircraft around you on a live map, with controllers who see them and fit you in. You get the runway they are really using, and you hear them on the frequency. [More below](#real-world-traffic).
- **Datalink (CPDLC), on trial.** Clearances, levels and hand-offs by text on the aircraft's own screens, for the Zibo 737 and the ToLiss Airbuses. All on your computer, with no network account. [How to use it](docs/cpdlc.md).
- **Plan and sim on the same data.** Pro ATC shows which navigation data cycle (AIRAC) your sim has and whether it is the current one, and tells you when a flight plan was made on another one, naming a filed departure or arrival the sim does not have.
- **Your flight plan, from where you made it.** From SimBrief, from a plan file in X-Plane's folder (exported by Navigraph Charts, Little Navmap or the sim itself), or typed in.
- **Your SimBrief plan beside the radio.** Times, fuel, weights, every waypoint and the weather it was planned on, in the window or on a tablet, with the waypoint you are flying to marked.
- **Airport charts, for the United States.** The FAA's own charts, current and free: the departure, arrival, approach and airport diagram of your flight come first, and every other chart of the airport is there too. [See one](docs/charts.png).
- **When the plan changes.** Declare an emergency and the controller offers the nearest airport the aircraft can land at. Divert, hold at a waypoint, go direct to one off your route, or ask for a new route. [How it works](docs/how-it-works.md).
- **Small airfields and circuits.** An IFR clearance and release from a field with no tower, an approach worked by the centre into one, IFR cancelled or picked up in the air, and circuits with the tower: extend downwind, orbit, short approach, taxi back.
- **Review my flight.** After a flight, the app reads its own record of it and tells you in plain words what went wrong: a controller that went quiet, a hand-off far too early, a clearance that never came.
- **Controllers who sound local.** Each controller keeps a voice of their own: British in the UK, American in the US, and with "Local accents" a French, Spanish, Portuguese, Italian, Indian, Japanese or Chinese accent in those countries.
- **Free.** Voices and speech recognition run on your computer. Understanding what you said uses your own [OpenRouter](https://openrouter.ai) key (about a cent per flight), or a small model the app can download and run on your computer, free and with nothing sent out.

## Get started

1. Download the file for your system from the table above and install it. The app is not signed, so the system warns the first time ([what to do](docs/install.md)).
2. Open Pro ATC and wait for the first-time setup (a few minutes, about 3 GB).
3. Click "Add OpenRouter key" and paste a key from [openrouter.ai/keys](https://openrouter.ai/keys), or choose the built-in model under Settings, Language model.
4. Start X-Plane 12, load a flight, click a frequency in the app and hold right Ctrl to talk.

Needs X-Plane 12.4 or newer. Works with SimBrief and Navigraph. No plugin to install.

Windows is the system Pro ATC is developed and flown on. The Mac and Linux versions are built and started by automated tests, and few people have flown them so far. If you try one, [tell us how it went](https://github.com/gustavorubim/proatc/issues/new/choose). Intel Macs are not supported yet.

## Two layouts

![The Flight strip layout: the flight across the top, the conversation in the middle, the controllers on the right](docs/layout-strip.png)

The window comes in two layouts, and both show the same things. "Panels" is the picture at the top of this page: the tuned frequency, your flight, the plan and the airport on the left, the conversation beside them, and the controllers of your flight across the top. "Flight strip", here, shows the flight as a controller's strip, with the runway to hold short of or an emergency at its head, and the controllers you have spoken to, the one you are with and the one you were told to call next down the right. Choose under Settings > Window. The choice is kept on each device, so a tablet beside you can use one and the computer the other.

## The callsign

![The Flight card with "Cirrus 4 Golf Romeo" being typed, and after it is set, when the tower calls the flight Cirrus four Golf Romeo](docs/callsign.png)

The controllers use the callsign of the flight plan and, with none filed, the registration in the aircraft's file. To fly under another one, press "change callsign" on the Flight card and type it: an airline's flight number (BAW123 is spoken "Speedbird one two three"), a registration (N512SR), or a name and a number (Cirrus 4GR is spoken "Cirrus four Golf Romeo"). "Cirrus 4 Golf Romeo" and "Speedbird 123" are read too. It needs no flight plan and no change to the aircraft's files.

It is kept for the aircraft and its livery, and comes back with them: the airliner in one airline's colours keeps its flight number, and the Cessna its own. "Use the plan's or the aircraft's", in the same place, forgets it. A flight plan with a callsign of its own is flown under that one, and the one typed is back when the plan is cleared.

## The radio bar

![The radio bar: the tuned frequency, the last thing the controller said, and a button for each call](docs/radio-bar.png)

A cut-down window for flying: the tuned frequency, the last thing the controller said, the talk button, and a button for each call that can be made now. It has no title bar, stays above other windows, and is only as high as what it shows. Drag it by any part that is not a button, and pull the grip at its left or right side to make it wider or narrower.

**Ctrl+Shift+B** (Cmd+Shift+B on a Mac) changes between the bar and the full window, from inside the sim too. So do "Radio bar" at the top of the full window and the arrows at the right end of the bar. It is the same flight in both: nothing is lost by changing. On Windows, clicking the bar leaves the keyboard with X-Plane. The window shown last, and the place of the bar, are kept for the next start.

Made narrow, it puts the frequency above the text:

![The radio bar made narrow](docs/radio-bar-narrow.png)

The numbers of a call can be written in figures: 133.0, 5,000 and FL240 in place of the words that are said. Choose under Settings > Window > "Numbers in radio calls". It applies to the full window as well and changes only what is written, not what is spoken. The same clearance both ways:

![The same clearance in the radio bar, with its numbers in words and in figures](docs/radio-bar-figures.png)

Over X-Plane in full screen, the bar has been reported to open but to take the sim back to a window. If that happens, run the sim in a window.

## Real-world traffic

![The traffic map: a departure at Los Angeles held for a real aircraft on a two mile final](docs/traffic-map.png)

Switch on "Real-world traffic" in Settings and the aircraft flying right now around where you are in the sim appear on a live map in the window. The controllers see them too: tower holds your departure for a real aircraft on final, tells you that you are number two, and radar calls the traffic that will pass close.

Your route is drawn with its departure (SID) and arrival (STAR), and each waypoint says which altitude and speed are published there ("6,700 or above · 250 kt"). A controller may have cleared you to something else: then that counts.

![The route on the map: the next waypoint of the departure at 6,700 or above and 250 knots, the one after it between 12,000 and 15,000](docs/map-limits.png)

Under the aircraft the map shows your route, the terrain, the water, borders, airspace and the names of cities: each can be switched on and off under "Layers". "Info" hides the text in the corner of the map; the aircraft stay. Terrain, water, borders and airspace come from your own X-Plane, so nothing is downloaded for them. With real-world traffic off the map is still there, without the real aircraft, and sends nothing.

![A real arrival on a two mile final holds the departure, with the time left to wait](docs/traffic-map-panel.png)

- **You are fitted in, never stopped.** Real aircraft cannot give way to you, so every wait has an end (two minutes for a departure), a clearance once given stands, and a real aircraft never sends you around.
- **The runway they are using is yours.** The controllers read the runway in use from the real aircraft landing and departing, at any airport the feed covers, so you are not sent against the traffic.
- **You hear them.** With chatter on, the other flights on your frequency are the real aircraft around you. When one is given a new level or heading, is cleared to land or takes off, you hear the controller say it to its real callsign, and the aircraft is marked on the map.
- **Nothing is added to the sim.** The aircraft are on the map and on the radio, not out of the window or at the gates. The aim is a radio as busy as the real one, also where nobody is controlling online. To see aircraft in X-Plane, use its own AI aircraft or a traffic add-on: the controllers see those as well, and Pro ATC never adds, moves or removes one.
- **Not every aircraft is there.** It shows those that broadcast their position (ADS-B) within reach of a volunteer's receiver. On the ground that is mostly aircraft taxiing: one parked at the gate with its transponder off is not on the map, and an airport with no receiver nearby may show none on the ground.
- **Off unless you switch it on.** The data is open, from [adsb.lol](https://adsb.lol) (ODbL). To ask for it, your sim position rounded to about six miles is sent every 15 to 60 seconds. With a flight plan loaded, the position of your destination airport is sent too, from 200 miles out, to read its runways before you get there. Nothing else is sent. No account or key is needed.

It has been flown gate to gate on flights in Florida, and at few other airports so far: [tell us how it went](https://github.com/gustavorubim/proatc/issues/new/choose). [How the controllers fit you in](docs/how-it-works.md).

## Good to know

- Other aircraft are heard and seen, but not controlled.
- There is no window inside the sim yet, so it is awkward in VR.
- English only.

## Help and details

- Something wrong? Click **Report a problem** in the app and [open an issue](https://github.com/gustavorubim/proatc/issues/new/choose) with the file it writes.
- A flight that went oddly? Click **Review flight**. It lists what there is to look at, and can save an anonymous copy of the flight (your callsign replaced, nothing sent anywhere) to attach to an issue: replayed, it becomes a test that keeps the fault from coming back.
- [Videos](docs/videos/README.md): an overview, and a complete guide with chapters.
- [Installing on each system](docs/install.md): the first-run warnings, and what macOS and Linux need.
- [How it works](docs/how-it-works.md): everything the controllers do.
- [Development](docs/development.md): build from source, releases.
- [Verifying a change](docs/testing.md): tests, golden flights, log replay, benchmarks.
- [Working on it](AGENTS.md): where to start, for people and for coding agents.

Licence: [MIT](LICENSE). City names on the traffic map: [Natural Earth](https://www.naturalearthdata.com/) (public domain). Charts and the radio sites of the United States' centres: the FAA (public domain); charts drawn with [PDF.js](https://mozilla.github.io/pdf.js/) (Apache 2.0). Not affiliated with Laminar Research, Navigraph, SimBrief or OpenRouter. For flight simulation only.
