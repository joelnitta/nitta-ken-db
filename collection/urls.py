from django.urls import path

from . import preferences, views

app_name = "collection"
urlpatterns = [
    path("", views.SpecimenListView.as_view(), name="specimen_list"),
    path("specimens/<int:pk>/", views.SpecimenDetailView.as_view(), name="specimen_detail"),
    path("labels.pdf", views.specimen_labels, name="specimen_labels"),
    path("map/", views.MapView.as_view(), name="map"),
    path("map/points.json", views.map_points, name="map_points"),
    path("dna/", views.DnaListView.as_view(), name="dna_list"),
    path("dna/<int:pk>/", views.DnaDetailView.as_view(), name="dna_detail"),
    path("media-auth/", views.media_auth, name="media_auth"),
    path("preferences/", preferences.preferences, name="preferences"),
    path("language/", preferences.set_language, name="set_language"),
    path("taxa/", views.TaxonListView.as_view(), name="taxon_list"),
    path("taxa/<int:pk>/", views.TaxonDetailView.as_view(), name="taxon_detail"),
]
