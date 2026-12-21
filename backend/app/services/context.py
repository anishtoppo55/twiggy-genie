"""Time- and weather-aware suggestions (Task 20).

The time of day (IST) and the current weather from Open-Meteo give a SOFT ranking signal only: dishes that suit
the moment (dosa at breakfast, vada pav when it rains, salads when it's hot) move up a little. They never add or
remove a dish or restaurant from search results; eligibility is decided before ranking and is unaffected.
Weather lookups are best-effort: any failure or timeout just means no weather signal.
"""

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

import httpx

from app.config import get_settings
from app.models import Dish
from app.policy import IST

log = logging.getLogger(__name__)

# (slot, start hour inclusive, end hour exclusive, label, dish-name keywords). Hours are IST.
TIME_SLOTS = (
    ("breakfast", 6, 11, "Breakfast time", ("idli", "dosa", "upma", "medu vada", "paratha", "khichdi")),
    ("lunch", 11, 16, "Lunch time", ("thali", "biryani", "rice", "dal", "curry", "khichdi")),
    ("evening_snack", 16, 19, "Evening snack time",
     ("pani puri", "bhel", "dabeli", "vada pav", "pav bhaji", "chaat", "kathi roll", "medu vada")),
    ("dinner", 19, 23, "Dinner time", ("biryani", "butter chicken", "dal makhani", "butter masala", "kadai paneer",
                                       "rogan josh", "noodles", "fried rice", "thali")),
)
LATE_NIGHT = ("late_night", "Late-night cravings", ("roll", "biryani", "fried rice", "noodles", "brownie",
                                                     "gulab jamun"))

WEATHER_KEYWORDS = {
    "rain": ("vada pav", "pav bhaji", "medu vada", "manchurian", "noodles", "chilli paneer", "khichdi"),
    "hot": ("salad", "custard", "rasmalai", "lemon rice", "sprouts chaat", "bhel"),
    "cold": ("rogan josh", "dal makhani", "butter chicken", "khichdi", "chettinad", "gulab jamun"),
}
WEATHER_LABELS = {"rain": "Rainy weather", "hot": "Hot weather", "cold": "Cold weather"}
# WMO weather codes for drizzle, rain, freezing rain, showers and thunderstorms.
RAIN_CODES = frozenset([*range(51, 68), *range(80, 83), *range(95, 100)])
HOT_C = 32.0
COLD_C = 18.0
RAIN_MM = 0.2

WEATHER_TTL_SECONDS = 1800
WEATHER_FAILURE_TTL_SECONDS = 300


@lru_cache(maxsize=32)
def _keyword_re(words: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b")


@dataclass(frozen=True)
class Weather:
    condition: str  # rain | hot | cold | mild
    temperature_c: float
    precipitation_mm: float
    weather_code: int

    def view(self) -> dict:
        return {"condition": self.condition, "temperature_c": self.temperature_c,
                "precipitation_mm": self.precipitation_mm, "source": "open-meteo"}


def classify_weather(temperature_c: float, precipitation_mm: float, weather_code: int) -> str:
    if weather_code in RAIN_CODES or precipitation_mm >= RAIN_MM:
        return "rain"
    if temperature_c >= HOT_C:
        return "hot"
    if temperature_c <= COLD_C:
        return "cold"
    return "mild"


@dataclass(frozen=True)
class SuggestionContext:
    local_time: str  # HH:MM IST
    time_of_day: str
    time_label: str
    time_keywords: tuple[str, ...]
    weather: Weather | None = None

    def _weather_keywords(self) -> tuple[str, ...]:
        return WEATHER_KEYWORDS.get(self.weather.condition, ()) if self.weather else ()

    def dish_score(self, dish: Dish) -> int:
        """0-2: one point each for suiting the time of day and the weather."""
        name = dish.name.lower()
        score = 1 if _keyword_re(self.time_keywords).search(name) else 0
        weather_words = self._weather_keywords()
        if weather_words and _keyword_re(weather_words).search(name):
            score += 1
        return score

    def hints(self) -> list[str]:
        out = [f"{self.time_label} ({self.local_time} IST): dishes like {', '.join(self.time_keywords[:4])} "
               "are ranked a little higher."]
        if self.weather and self.weather.condition in WEATHER_LABELS:
            out.append(f"{WEATHER_LABELS[self.weather.condition]} nearby ({self.weather.temperature_c:g}°C): "
                       f"dishes like {', '.join(self._weather_keywords()[:4])} are ranked a little higher.")
        return out

    def view(self) -> dict:
        return {"local_time_ist": self.local_time, "time_of_day": self.time_of_day,
                "weather": self.weather.view() if self.weather else None, "hints": self.hints()}


def time_context(now: datetime, weather: Weather | None = None) -> SuggestionContext:
    local = now.astimezone(IST)
    slot, label, words = LATE_NIGHT
    for name, start, end, lbl, kw in TIME_SLOTS:
        if start <= local.hour < end:
            slot, label, words = name, lbl, kw
            break
    return SuggestionContext(local_time=local.strftime("%H:%M"), time_of_day=slot, time_label=label,
                             time_keywords=words, weather=weather)


_cache: dict[tuple[float, float], tuple[float, Weather | None]] = {}
_cache_lock = threading.Lock()


def fetch_weather(lat: float, lng: float) -> Weather | None:
    """Current weather near (lat, lng) from Open-Meteo, cached per ~11 km cell. None on any failure.

    Coordinates are rounded to one decimal place before they leave the server.
    """
    key = (round(lat, 1), round(lng, 1))
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    settings = get_settings()
    weather: Weather | None = None
    try:
        resp = httpx.get(settings.open_meteo_url, timeout=settings.weather_timeout_seconds, params={
            "latitude": key[0], "longitude": key[1], "current": "temperature_2m,precipitation,weather_code"})
        resp.raise_for_status()
        cur = resp.json()["current"]
        temp, rain, code = float(cur["temperature_2m"]), float(cur["precipitation"]), int(cur["weather_code"])
        weather = Weather(classify_weather(temp, rain, code), temp, rain, code)
    except Exception as exc:  # network, HTTP status, or unexpected payload: no weather signal
        log.warning("Open-Meteo lookup failed for %s: %s", key, exc)
    ttl = WEATHER_TTL_SECONDS if weather else WEATHER_FAILURE_TTL_SECONDS
    with _cache_lock:
        _cache[key] = (now + ttl, weather)
    return weather


def suggestion_context(now: datetime, lat: float, lng: float) -> SuggestionContext | None:
    """Context for ranking, or None when time/weather suggestions are switched off."""
    settings = get_settings()
    if not settings.suggestions_enabled:
        return None
    weather = fetch_weather(lat, lng) if settings.weather_enabled else None
    return time_context(now, weather)
