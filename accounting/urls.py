from django.urls import path

from . import views

app_name = "accounting"

urlpatterns = [
    path("", views.ledger, name="ledger"),
    path("export/", views.export_csv, name="export"),
    path("new/", views.record_create, name="create"),
    path("<int:pk>/edit/", views.record_edit, name="edit"),
    path("<int:pk>/delete/", views.record_delete, name="delete"),
]
