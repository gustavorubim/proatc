"""The shape of what X-Plane tells: the names and kinds of the values every rule reads.

Any value can be missing (an aircraft without it, a sim still loading), and any item of a list can be None: X-Plane
sends null for an empty slot. The type checker holds every reader to that. `raw.get("vs_fpm")` may be None, and so may
each of `raw.get("tcas_lat")`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TypedDict

Slots = Sequence[float | None]  # one value for each layer of cloud or wind, or each aircraft


class SimState(TypedDict, total=False):
    # Where the aircraft is. Nothing is asked of a rule before there is a position: these two are read as they are.
    lat: float
    lon: float
    elevation_m: float | None
    pressure_alt_ft: float | None
    agl_m: float | None
    groundspeed_ms: float | None
    ias_kt: float | None
    heading_mag: float | None
    heading_true: float | None
    vs_fpm: float | None
    on_ground: float | bool | None
    # The radios.
    sim_atis: float | None  # X-Plane's own ATIS: 1 on, 0 off
    com1_khz: float | None
    com2_khz: float | None
    com_selection: float | None
    com1_listen: float | None
    com2_listen: float | None
    com1_volume: float | None
    com2_volume: float | None
    com1_power: float | None
    com2_power: float | None
    bus_volts: Slots | None
    radios_off: Sequence[int]  # radiopower.py
    squawk: float | None
    ident: float | None
    # The aircraft.
    tail_number: str | None
    aircraft_type: str | None
    aircraft_file: str | None
    livery: float | None  # its number among the aircraft's liveries
    callsign: str | None
    fuel_kg: float | None
    fuel_flow_kg_s: float | Slots | None  # one for each engine
    # The sim.
    paused: float | bool | None
    zulu_seconds: float | None
    # The weather at the aircraft.
    wx_source: float | None
    wx_qnh_pas: float | None
    wx_visibility_sm: float | None
    wx_wind_alt_m: Slots | None
    wx_wind_kt: Slots | None
    wx_wind_dir: Slots | None
    wx_cloud_cover: Slots | None
    wx_cloud_base_m: Slots | None
    wx_cloud_type: Slots | None
    wx_dewpoint_c: float | Slots | None
    wx_oat_c: float | None
    wx_sealevel_temp_c: float | None
    wx_rain: float | None
    # The other aircraft in the sim, a slot each. Slot 0 is the user's own.
    tcas_lat: Slots | None
    tcas_lon: Slots | None
    tcas_ele_m: Slots | None
    tcas_heading: Slots | None
    tcas_vs_fpm: Slots | None
    tcas_on_ground: Slots | None
    # Added by Pro ATC.
    real_traffic: Any  # the real aircraft around (realtraffic.py)
    radar_ft: float | None  # the level as radar reads it (ifr.py)
