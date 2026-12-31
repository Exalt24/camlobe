from django.urls import include, path

from catalog.api.grid import feed_runs_page
from catalog.wholesale.views import urlpatterns as wholesale_urls

urlpatterns = [
    path("api/", include("catalog.api.urls")),
    path("runs/", feed_runs_page, name="feed-runs-page"),
    path("wholesale/", include(wholesale_urls)),
]
