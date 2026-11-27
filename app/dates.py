from datetime import date, datetime, time


def day_start(day: date) -> datetime:
    """Minuit (naïf) du jour : combiné avec `AT TIME ZONE 'Africa/Dakar'` en SQL (XG-15)."""
    return datetime.combine(day, time.min)
