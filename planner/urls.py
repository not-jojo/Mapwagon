from django.urls import path

from . import moving, views

urlpatterns = [
    path("", views.home, name="home"),
    path("plan/", views.planner, name="planner"),
    path("classics/", views.classic_trips, name="classics"),
    path("trips/", views.my_trips, name="trips"),
    path("trips/<str:slug>/", views.trip_detail, name="trip"),
    path("trips/<str:slug>/edit/", views.edit_trip, name="trip_edit"),
    path("trips/<str:slug>/delete/", views.delete_trip, name="trip_delete"),
    path("api/places/", views.search_places, name="api_places"),
    path("api/routes/", views.find_routes, name="api_routes"),
    path("api/trips/", views.create_trip, name="api_trips"),
    path("health/", views.health, name="health"),
    path("moving/", moving.arrive, name="moving"),
]
