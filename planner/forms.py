import datetime

from django import forms

from .services import catalog
from .services.geocode import in_bounds

MAX_STOPS = 12


class PrefsForm(forms.Form):
    """Every trip filter, with limits that keep a plan possible."""

    start_date = forms.DateField()
    depart = forms.TimeField(input_formats=["%H:%M"])
    hours = forms.FloatField(min_value=2, max_value=14)
    pace = forms.IntegerField(min_value=0, max_value=6)
    priority = forms.ChoiceField(choices=[(v, v) for v in ("quick", "balanced", "scenic")])
    detour_km = forms.TypedChoiceField(choices=[(v, v) for v in (5, 15, 30)], coerce=int)
    interests = forms.MultipleChoiceField(choices=[(k, v[0]) for k, v in catalog.INTERESTS.items()], required=False)
    stay = forms.MultipleChoiceField(choices=list(catalog.STAYS.items()), error_messages={
        "required": "Choose at least one kind of place to sleep."})  # fmt: skip
    avoid = forms.MultipleChoiceField(choices=[(v, v) for v in ("highways", "tolls", "ferries")], required=False)
    vehicle = forms.ChoiceField(choices=[("gas", "Gas"), ("ev", "Electric")])
    range_km = forms.IntegerField(min_value=120, max_value=1600)
    units = forms.ChoiceField(choices=[("km", "km"), ("mi", "mi")])

    def clean_start_date(self):
        date = self.cleaned_data["start_date"]
        today = datetime.date.today()
        if not today - datetime.timedelta(days=2) <= date <= today + datetime.timedelta(days=730):
            raise forms.ValidationError("Choose a start date within the next two years.")
        return date

    def as_prefs(self):
        data = dict(self.cleaned_data)
        data["start_date"] = data["start_date"].isoformat()
        data["depart"] = data["depart"].strftime("%H:%M")
        return data

    def first_error(self):
        for name, errors in self.errors.items():
            return errors[0] if name in ("start_date", "stay") else f"Check “{name.replace('_', ' ')}”: {errors[0]}"
        return ""


def clean_text(value):
    """One line without invisible characters. The database refuses some of those."""
    return "".join(c for c in " ".join(str(value or "").split()) if c.isprintable())


def clean_stops(raw):
    """Check the list of places sent by the planner page. Raises ValueError with a readable message."""
    if not isinstance(raw, list) or not all(isinstance(stop, dict) for stop in raw):
        raise ValueError("Add a start and at least one destination.")
    raw = [{**stop, "name": clean_text(stop.get("name"))} for stop in raw]
    raw = [stop for stop in raw if stop["name"]]
    if len(raw) < 2:
        raise ValueError("Add a start and at least one destination.")
    if len(raw) > MAX_STOPS:
        raise ValueError(f"A trip can have up to {MAX_STOPS} places.")
    stops = []
    for index, stop in enumerate(raw):
        clean = {"name": stop["name"][:80], "region": clean_text(stop.get("region"))[:20]}
        try:
            clean["nights"] = 0 if index == 0 else max(0, min(14, int(stop.get("nights") or 0)))
            if stop.get("lat") is not None and stop.get("lon") is not None:
                lat, lon = float(stop["lat"]), float(stop["lon"])
                if not in_bounds(lat, lon):
                    raise ValueError
                clean.update(lat=lat, lon=lon)
        except (TypeError, ValueError, OverflowError):  # the last one is for Infinity
            raise ValueError(f"“{clean['name']}” is not a place Mapwagon can use.") from None
        stops.append(clean)
    return stops
