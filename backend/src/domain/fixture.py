"""Deterministic simulated observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    angle = 88 * (i * 67 % 180) / 179
    dropoff = 19.0 * np.exp(-((angle - 70) / 7.5) ** 2)
    edge = 15.0 * (angle / 88) ** 5
    luminance = 82 - 0.30 * angle - dropoff - edge + rng.normal(0, 0.9)
    if i % 21 == 10:
        luminance -= 6.2
    return {"angle_deg": angle, "luminance_cd_m2": luminance, "sector": i % 4}


def sample_rows():
    rng = np.random.default_rng(554)
    rows = []
    for i in range(180):
        observation_data = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value
                  for key, value in observation_data.items()}
        rows.append({"id": f"dome-splin-{i + 1:03d}", **values})
    return rows
