from django.urls import path

from . import views

app_name = "collection"
urlpatterns = [
    path("", views.SpecimenListView.as_view(), name="specimen_list"),
]
