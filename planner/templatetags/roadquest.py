import datetime
from urllib.parse import quote

from django import template
from django.db.models import Count
from django.utils.html import conditional_escape, format_html
from django.utils.safestring import mark_safe
from django.utils.timezone import now

from ..models import Place, Trip
from ..services import catalog, itinerary

register = template.Library()


@register.filter
def distance(metres, units="km"):
    """Marked up so that the km and miles switch can rewrite it without loading the page again."""
    metres = metres or 0
    value = metres / (1609.344 if units == "mi" else 1000)
    text = f"{value:.1f}" if value < 10 else f"{value:,.0f}"
    return format_html('<data class="distance" value="{}">{} {}</data>', round(metres), text, units)


@register.filter
def told(warning, units="km"):
    """A warning: plain text, or text with distances to fill in."""
    if isinstance(warning, str):
        return warning
    return mark_safe(str(conditional_escape(warning["text"])).format(*(distance(m, units) for m in warning["metres"])))


@register.filter
def hours(seconds):
    count = round(seconds / 3600)
    return f"{count} hour{'' if count == 1 else 's'}"


@register.filter
def rounded(value):
    """Two leading digits are plenty for a number that changes every month."""
    size = 10 ** max(0, len(str(value)) - 2)
    return f"{round(value / size) * size:,}"


@register.filter
def on_foot(item):
    """True for a single sight, not a whole park or lake, that no road quite reaches."""
    return item.get("road_off", 0) > 800 and item["category"] not in itinerary.AREAS


@register.filter
def duration(seconds):
    hours, minutes = divmod(round((seconds or 0) / 60), 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


@register.filter
def time12(value):
    hours, minutes = map(int, value.split(":"))
    return f"{(hours % 12) or 12}:{minutes:02d} {'am' if hours < 12 else 'pm'}"


@register.filter
def day_date(value):
    date = datetime.date.fromisoformat(value)
    return f"{date:%A}, {date:%B} {date.day}"


@register.filter
def category(value):
    return catalog.label(value)


@register.filter
def photo(name, width=330):
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(name)}?width={width}"


@register.filter
def photo_page(name):
    return f"https://commons.wikimedia.org/wiki/File:{quote(name.replace(' ', '_'))}"


@register.filter
def wiki_page(name):
    return f"https://en.wikipedia.org/wiki/{quote(name)}"


@register.filter
def commons_page(name):
    return f"https://commons.wikimedia.org/wiki/Category:{quote(name.replace(' ', '_'))}"


@register.simple_tag
def site_stats():
    week = now() - datetime.timedelta(days=7)
    kinds = dict(Place.objects.order_by().values_list("kind").annotate(Count("id")))
    return {
        "trips": Trip.objects.count(),
        "week": Trip.objects.filter(created_at__gte=week).count(),
        "recent": Trip.objects.defer("route", "plan")[:8],
        "places": [(label, kinds.get(kind, 0)) for kind, label in Place.Kind.choices],
    }


@register.filter
def commas(value):
    return f"{value:,}"


@register.filter
def visit(minutes):
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    half = "½" if rest == 30 else ("¼" if rest == 15 else "")
    return f"{hours}{half} hour{'s' if hours > 1 or half else ''}"


@register.filter
def icon(item):
    return catalog.icon(item)


@register.filter
def phone(value):
    digits = "".join(c for c in value if c.isdigit())
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else value
