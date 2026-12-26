"""In-memory geographic grid for narrowing dispatch candidates."""
import math
from collections import defaultdict

CELL_DEGREES = 0.05
LAT_CELLS = round(180 / CELL_DEGREES)
LNG_CELLS = round(360 / CELL_DEGREES)
EARTH_KM = 6371


def latitude_cell(lat):
    return max(0, min(LAT_CELLS - 1, math.floor((lat + 90) / CELL_DEGREES)))


def longitude_cell(lng):
    return math.floor(((lng + 180) % 360) / CELL_DEGREES) % LNG_CELLS


class RiderGrid:
    """Index a dispatch cycle's rider positions and return nearby candidates.

    The grid provides a bounding region. The caller checks exact distance.
    Longitude wraps around the date line, and polar searches cover all longitudes.
    """
    def __init__(self, riders):
        self.cells = defaultdict(list)
        for rider in riders:
            self.cells[(latitude_cell(rider["lat"]), longitude_cell(rider["lng"]))].append(rider)

    def nearby(self, lat, lng, radius_km):
        angle = radius_km / EARTH_KM
        lat_span = math.degrees(angle)
        low = latitude_cell(max(-90, lat - lat_span))
        high = latitude_cell(min(90, lat + lat_span))
        if abs(math.radians(lat)) + angle >= math.pi / 2:
            for (lat_cell, _), riders in self.cells.items():
                if low <= lat_cell <= high:
                    yield from riders
            return
        lng_span = math.degrees(math.asin(min(1, math.sin(angle) / math.cos(math.radians(lat)))))
        first = math.floor((lng - lng_span + 180) / CELL_DEGREES)
        last = math.floor((lng + lng_span + 180) / CELL_DEGREES)
        if last - first + 1 >= LNG_CELLS:
            for (lat_cell, _), riders in self.cells.items():
                if low <= lat_cell <= high:
                    yield from riders
            return
        for lat_cell in range(low, high + 1):
            for lng_cell in range(first, last + 1):
                yield from self.cells.get((lat_cell, lng_cell % LNG_CELLS), ())
