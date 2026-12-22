from django.contrib import admin
from django.utils.html import format_html

from .models import Place, Trip
from .security import CarefulLoginForm

admin.site.site_header = "RoadQuest admin"
admin.site.site_title = "RoadQuest admin"
admin.site.index_title = "Overview"
admin.site.index_template = "admin/overview.html"
admin.site.login_form = CarefulLoginForm


@admin.register(Trip)
class TripAdmin(admin.ModelAdmin):
    list_display = ["title", "start_date", "days", "kilometres", "created_at", "open_trip"]
    list_filter = ["created_at", "start_date"]
    search_fields = ["title", "slug"]
    date_hierarchy = "created_at"
    fields = ["title", "start_date", "days", "kilometres", "open_trip", "created_at", "updated_at"]
    readonly_fields = ["start_date", "days", "kilometres", "open_trip", "created_at", "updated_at"]

    def get_queryset(self, request):
        return super().get_queryset(request).defer("route", "plan")

    def has_add_permission(self, request):
        return False  # trips are made on the site

    @admin.display(description="Distance", ordering="distance_m")
    def kilometres(self, trip):
        return f"{trip.distance_m / 1000:,.0f} km"

    @admin.display(description="Page")
    def open_trip(self, trip):
        return format_html('<a href="{}">Open trip</a>', trip.get_absolute_url())


@admin.register(Place)
class PlaceAdmin(admin.ModelAdmin):
    list_display = ["name", "kind", "category", "city", "region", "score"]
    list_filter = ["kind", "country", "category"]
    search_fields = ["name", "city"]
    show_full_result_count = False
    list_per_page = 50
