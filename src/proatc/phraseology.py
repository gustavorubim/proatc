"""Radio pronunciation: numbers, letters, runways, frequencies, altitudes."""

from __future__ import annotations

import re

DIGITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "niner"]
LETTERS = (
    "Alfa Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliett Kilo Lima Mike November "
    "Oscar Papa Quebec Romeo Sierra Tango Uniform Victor Whiskey X-ray Yankee Zulu"
).split()
PHONETIC = {**dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", LETTERS)), **{str(i): word for i, word in enumerate(DIGITS)}}
RUNWAY_SUFFIX = {"L": "left", "R": "right", "C": "center"}


def digits(value: int | str) -> str:
    """270 -> 'two seven zero'. Non-digits are dropped."""
    return " ".join(DIGITS[int(c)] for c in str(value) if c.isdigit())


def miles(value: float) -> str:
    """5 -> 'five miles'; 1 -> 'one mile'."""
    whole = int(round(value))
    return f"{digits(whole)} mile{'' if whole == 1 else 's'}"


def letter(char: str) -> str:
    return PHONETIC[char.upper()]


def spoken_callsign(tail_number: str) -> str:
    """C-GABC -> 'Charlie Golf Alfa Bravo Charlie'."""
    return " ".join(PHONETIC[c] for c in tail_number.upper() if c in PHONETIC)


def runway(ident: str) -> str:
    """'07L' -> 'zero seven left'."""
    number = "".join(c for c in ident if c.isdigit())
    suffix = RUNWAY_SUFFIX.get(ident[-1].upper(), "")
    return f"{digits(number)} {suffix}".strip()


def taxiway(name: str) -> str:
    """'A' -> 'Alfa'; 'N4W' -> 'November four Whiskey'; 'LINK56' / 'Link 41' -> 'Link five six'."""
    compact = name.replace(" ", "").upper()
    if compact.startswith("LINK") and compact[4:].isdigit():
        return f"Link {digits(compact[4:])}"
    if len(compact) <= 5 and compact.isalnum() and compact[0].isalpha():
        return " ".join(PHONETIC[c] for c in compact)
    return name.title()


def stand(name: str) -> str:
    """'12' -> 'one two'; '209R' -> 'two zero niner Romeo'; 'Cargo 3' stays as words."""
    compact = name.replace(" ", "").upper()
    if len(compact) <= 5 and compact.isalnum() and compact.isascii():
        return " ".join(PHONETIC[c] for c in compact)
    return " ".join(name.split()).title()  # "Ga Ramp  3" in the scenery: one space when said


def join(items: list[str]) -> str:
    """['A', 'B', 'C'] -> 'A, B and C'."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def frequency(khz: int) -> str:
    """118505 -> 'one one eight decimal five zero five'; 118700 -> 'one one eight decimal seven'."""
    decimals = f"{khz % 1000:03d}".rstrip("0") or "0"
    return f"{digits(khz // 1000)} decimal {digits(decimals)}"


def altitude(feet: float) -> str:
    """2500 -> 'two thousand five hundred'; 12000 -> 'one two thousand'."""
    feet = int(round(feet / 100.0)) * 100
    thousands, hundreds = divmod(feet, 1000)
    parts = []
    if thousands:
        parts.append(f"{digits(thousands)} thousand")
    if hundreds:
        parts.append(f"{DIGITS[hundreds // 100]} hundred")
    return " ".join(parts) or "zero"


def qnh(hectopascals: float) -> str:
    """'Q N H one zero one three'; below 1000 the unit is said, so that 998 is not taken for inches: 'Q N H niner niner eight hectopascals'."""
    value = int(hectopascals)
    return f"Q N H {digits(value)}" + (" hectopascals" if value < 1000 else "")


def signed(value: float) -> str:
    """-2 -> 'minus two'; 15 -> 'one five'."""
    value = int(round(value))
    return ("minus " if value < 0 else "") + digits(abs(value))


def zulu_time(seconds: float) -> str:
    minutes = int(seconds // 60) % 1440
    return digits(f"{minutes // 60:02d}{minutes % 60:02d}")


def level(feet: float, transition_ft: int, faa: bool = False) -> str:
    """24000 -> 'flight level two four zero'; 6000 -> 'altitude six thousand feet' (or 'six thousand' in the US)."""
    feet = int(round(feet / 100.0)) * 100
    if feet > transition_ft:
        return f"flight level {digits(f'{feet // 100:03d}')}"
    return altitude(feet) if faa else f"altitude {altitude(feet)} feet"


def heading(degrees: float) -> str:
    """90 -> 'zero niner zero'; 0 -> 'three six zero'."""
    value = int(round(degrees)) % 360 or 360
    return digits(f"{value:03d}")


# ICAO airline designator -> the name said on the radio.
TELEPHONY = {
    "AAL": "American", "ACA": "Air Canada", "AFR": "Air France", "AMX": "Aeromexico", "ANA": "All Nippon",
    "ASA": "Alaska", "AUA": "Austrian", "AVA": "Avianca", "AZU": "Azul", "BAW": "Speedbird", "BEL": "Beeline",
    "CMP": "Copa", "CPA": "Cathay", "DAL": "Delta", "DLH": "Lufthansa", "EIN": "Shamrock", "ETD": "Etihad",
    "EXS": "Channex", "EZY": "Easy", "FDX": "FedEx", "FIN": "Finnair", "GLO": "Gol", "IBE": "Iberia",
    "JAL": "Japan Air", "JBU": "JetBlue", "KLM": "K L M", "LOT": "Lot", "NAX": "Norwegian", "QFA": "Qantas",
    "QTR": "Qatari", "RYR": "Ryanair", "SAS": "Scandinavian", "SIA": "Singapore", "SWA": "Southwest",
    "SWR": "Swiss", "TAM": "Tam", "TAP": "Air Portugal", "THY": "Turkish", "UAE": "Emirates", "UAL": "United",
    "UPS": "U P S", "VIR": "Virgin", "VLG": "Vueling", "WJA": "WestJet", "WZZ": "Wizz Air",
    # Airlines met among real aircraft (partyline.py): regional, low-cost and cargo carriers, and those of Asia.
    "AAR": "Asiana", "AAY": "Allegiant", "ABX": "Abex", "AEE": "Aegean", "AIC": "Air India", "ANZ": "New Zealand",
    "ARG": "Argentina", "ASH": "Air Shuttle", "ATN": "Air Transport", "BTI": "Air Baltic", "CAL": "Dynasty",
    "CCA": "Air China", "CES": "China Eastern", "CFE": "Flyer", "CFG": "Condor", "CHH": "Hainan", "CJT": "Cargojet",
    "CLX": "Cargolux", "CSA": "C S A", "CSN": "China Southern", "CTN": "Croatia", "EDV": "Endeavor", "EJA": "Execjet",
    "EJU": "Alpine", "ELY": "El Al", "ENY": "Envoy", "ETH": "Ethiopian", "EVA": "Eva", "EWG": "Eurowings",
    "EZS": "Topswiss", "FDB": "Sky Dubai", "FFT": "Frontier Flight", "FJI": "Fiji", "GFA": "Gulf Air",
    "GIA": "Indonesia", "GJS": "Lindbergh", "GTI": "Giant", "HAL": "Hawaiian", "IBK": "Nortrans", "ICE": "Iceair",
    "ITY": "Itarrow", "JIA": "Blue Streak", "JST": "Jetstar", "JZA": "Jazz", "KAL": "Korean Air", "KLC": "City",
    "KQA": "Kenya", "LGL": "Luxair", "LOG": "Logan", "MAS": "Malaysian", "MSR": "Egyptair", "MXY": "Moxy",
    "NKS": "Spirit Wings", "NOZ": "Nordic", "OMA": "Oman Air", "PAL": "Philippine", "PDT": "Piedmont",
    "PGT": "Sunturk", "POE": "Porter", "QXE": "Horizon", "RJA": "Jordanian", "ROT": "Tarom", "ROU": "Rouge",
    "RPA": "Brickyard", "SAA": "Springbok", "SCX": "Sun Country", "SHT": "Shuttle", "SKW": "SkyWest", "SVA": "Saudia",
    "SWG": "Sunwing", "SXS": "Sunexpress", "THA": "Thai", "TOM": "Tomjet", "TRA": "Transavia", "TSC": "Air Transat",
    "UCA": "Commutair", "VOI": "Volaris", "VOZ": "Velocity", "WIF": "Wideroe",
    # Airlines heard at home (chatter.AT_HOME).
    "ABL": "Air Busan", "ABQ": "Airblue", "ABY": "Arabia", "ADO": "Air Do", "AFL": "Aeroflot", "AHY": "Azal",
    "AIQ": "Thai Asia", "AKJ": "Akasa Air", "ALK": "Srilankan", "ANG": "Niugini", "APG": "Cool Red", "APJ": "Air Peach",
    "AUI": "Ukraine International", "AWQ": "Wagon Air", "AXB": "Express India", "AXM": "Red Cap", "BAV": "Bamboo",
    "BBC": "Bangladesh", "BHA": "Buddha Air", "BOV": "Boliviana", "BTK": "Batik", "BWA": "Caribbean Airlines",
    "CAI": "Corendon", "CDG": "Shandong", "CEB": "Cebu", "CPN": "Caspian", "CQH": "Air Spring", "CSC": "Si Chuan",
    "CSZ": "Shenzhen Air", "CTV": "Supergreen", "CUB": "Cubana", "CXA": "Xiamen Air", "CYP": "Cyprus", "DAH": "Air Algerie",
    "DKH": "Air Juneyao", "ESR": "Eastar", "FBZ": "Bondi", "FHY": "Freebird Air", "HVN": "Viet Nam", "IAW": "Iraqi",
    "IGO": "Ifly", "IRA": "Iranair", "IRB": "Airtour", "IRC": "Aseman", "IRM": "Mahan Air", "IZG": "Zagros",
    "JAT": "Rocksmart", "JES": "Smartbird", "JJA": "Jeju Air", "JJP": "Orange Liner", "JNA": "Jin Air", "JZR": "Jazeera",
    "KAC": "Kuwaiti", "KHV": "Angkor Air", "KNE": "Nas Express", "KZR": "Astanaline", "LAM": "Mozambique",
    "LAN": "Lan Chile", "LAO": "Lao", "LBT": "Nouvelair", "LNE": "Aerolane", "LNI": "Lion Inter", "LNK": "Link",
    "LPE": "Lanperu", "MAC": "Arabia Maroc", "MEA": "Cedar Jet", "MMA": "Myanmar", "MSC": "Air Cairo",
    "MXD": "Malindo Express", "NIA": "Nile Bird", "NOK": "Nok Air", "OMS": "Mazoon", "PBD": "Pobeda", "PIA": "Pakistan",
    "PRF": "Precision Air", "QLK": "Qlink", "QSM": "Qeshm Air", "RAM": "Royalair Maroc", "RBA": "Brunei",
    "RNA": "Royal Nepal", "RWD": "Rwandair", "RXA": "Rex", "SAW": "Shamwing", "SBI": "Siberian Airlines", "SDM": "Russia",
    "SEJ": "Spicejet", "SFJ": "Starflyer", "SKU": "Aerosky", "SKY": "Skymark", "SLI": "Costera", "SNJ": "Newsky",
    "SUD": "Sudanair", "SVR": "Sverdlovsk Air", "SYR": "Syrianair", "TAR": "Tunair", "TBM": "Taban Air", "TGW": "Scooter",
    "TKJ": "Anatolian", "TLM": "Mentari", "TVF": "France Soleil", "UBG": "Bangla Star", "UGD": "Crested", "UTA": "Utair",
    "UZB": "Uzbek", "VIV": "Viva", "VJC": "Vietjet", "VOE": "Volotea", "VSV": "Vlasta", "XAX": "Xanadu",
}  # fmt: skip


def filed_callsign(filed: str | None) -> str | None:
    """The callsign of a flight plan as it is said: an airline's flight number by its radio name ('BAW123' ->
    'Speedbird one two three'), a name and a number as they are ('CIRRUS 4GR' -> 'Cirrus four Golf Romeo'), and any
    other spelled out ('N512SR' -> 'November five one two Sierra Romeo').
    None when the plan has none to say: nothing filed, or digits alone, a flight number with no airline."""
    named = named_callsign(filed)
    if named:
        return named
    compact = "".join(c for c in (filed or "").upper() if c.isalnum())
    if not any(c.isalpha() for c in compact):
        return None
    return airline_callsign(compact) or spoken_callsign(compact) or None


# A name said as a word, of one to three words, then a number that may have letters. The space tells it from a
# registration, and four letters from an airline's code: "XQZ 77" is spelled out.
NAMED = re.compile(r"([A-Z]{2,}(?: [A-Z]{2,}){0,2}) (?=[A-Z]*\d)([A-Z0-9]{1,6})")


def name_and_number(filed: str | None) -> tuple[str, str] | None:
    """'King Air 4GR' -> ('KING AIR', '4GR'); None for a flight number or a registration."""
    found = NAMED.fullmatch(" ".join((filed or "").upper().split()))
    if not found or len(found.group(1)) < 4:
        return None
    return found.group(1), found.group(2)


def named_callsign(filed: str | None) -> str | None:
    """'CIRRUS 4GR' -> 'Cirrus four Golf Romeo'; None when it is not a name and a number."""
    found = name_and_number(filed)
    return f"{found[0].title()} {' '.join(PHONETIC[c] for c in found[1])}" if found else None


def callsign_forms(written: str) -> set[str]:
    """Every way a callsign may be said: spelled out, by its airline's name, by its own name."""
    return {spoken_callsign(written), airline_callsign(written) or "", named_callsign(written) or ""}


def airline_callsign(filed: str) -> str | None:
    """'BAW123' -> 'Speedbird one two three'; None when it is not a known airline flight number."""
    filed = filed.upper().replace(" ", "")
    name = TELEPHONY.get(filed[:3])
    number = filed[3:]
    if not name or not number or not number[0].isdigit() or not number.isalnum() or len(number) > 4:
        return None
    return f"{name} {' '.join(PHONETIC[c] for c in number)}"
