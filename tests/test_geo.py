"""Check grid bounds against great-circle distance at geographic boundaries."""
import random
import unittest

from tomato.geo import RiderGrid
from tomato.store import distance_km


class GridTests(unittest.TestCase):
    def test_candidates_cover_radius(self):
        rng = random.Random(42)
        for lat, lng in [(12.97, 77.59), (0, 179.99), (0, -179.99), (89.99, 45), (-89.99, -45)]:
            riders = []
            for i in range(300):
                rlat = max(-90, min(90, lat + rng.uniform(-0.1, 0.1)))
                rlng = (lng + rng.uniform(-180 if abs(lat) > 89 else -0.1,
                                          180 if abs(lat) > 89 else 0.1) + 180) % 360 - 180
                riders.append({"id": str(i), "lat": rlat, "lng": rlng})
            expected = {r['id'] for r in riders if distance_km(lat, lng, r['lat'], r['lng']) <= 5}
            candidates = {r['id'] for r in RiderGrid(riders).nearby(lat, lng, 5)}
            self.assertTrue(expected <= candidates, (lat, lng, expected - candidates))


if __name__ == '__main__':
    unittest.main()
